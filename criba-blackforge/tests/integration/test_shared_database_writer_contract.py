"""B3 - Shadow and BLACKFORGE are separate processes sharing one SQLite file.

Every writer path is a read-modify-write (`BEGIN IMMEDIATE` + SELECT + UPDATE).
Two real OS processes append evidence to the same session.  The first SELECT of
each child meets at a file rendezvous: under a correct writer lock the second
child is still blocked in ``BEGIN IMMEDIATE`` when the first one looks for it,
so the first proceeds after a bounded wait.  With a deferred transaction both
children read the same evidence and the later UPDATE erases the earlier append
(lost update) or fails with SQLITE_BUSY_SNAPSHOT - neither happens by accident
in a single process.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

pytest.importorskip("PySide6.QtWidgets", reason="Qt stack not installed")


def _seed_session(database: Path) -> None:
    sys.path.insert(0, str(SRC))
    from criba.storage import Storage

    store = Storage(database)
    con = store.connect()
    try:
        with con:
            con.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "shared", "2026-12-09T00:00:00+00:00", "h", "consulta compartida",
                    "c", "ACTIVATED", "{}", "{}", "[]",
                ),
            )
    finally:
        con.close()


_WRITER = r"""
import sys, time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from criba.storage import Storage

import criba.storage
print("storage", criba.storage.__file__)

database = Path(sys.argv[2])
role, other, gate_dir = sys.argv[3], sys.argv[4], Path(sys.argv[5])
count = int(sys.argv[6])

store = Storage(database)
real_connect = store.connect
state = {"armed": False, "done": False}


class Cursor:
    def __init__(self, inner):
        self.inner = inner

    def fetchone(self):
        row = self.inner.fetchone()
        if state["armed"] and not state["done"]:
            state["done"] = True
            (gate_dir / role).write_text("read", encoding="ascii")
            deadline = time.monotonic() + 2.0
            while not (gate_dir / other).exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        return row

    def __getattr__(self, name):
        return getattr(self.inner, name)


class Connection:
    def __init__(self, inner):
        self.inner = inner

    def execute(self, sql, *args):
        cursor = self.inner.execute(sql, *args)
        if " ".join(sql.upper().split()).startswith("SELECT EVIDENCE_JSON"):
            state["armed"] = True
            return Cursor(cursor)
        return cursor

    def __getattr__(self, name):
        return getattr(self.inner, name)


store.connect = lambda: Connection(real_connect())
for index in range(count):
    store.record_event(
        "shared",
        "mitigation_proposed",
        {"role": role, "index": index},
        note=f"{role}-{index}",
    )
print("done", role)
"""


def test_two_processes_appending_evidence_never_lose_an_update(tmp_path):
    database = tmp_path / "shared.sqlite3"
    gate = tmp_path / "gate"
    gate.mkdir()
    _seed_session(database)

    environment = {**os.environ, "PYTHONPATH": str(SRC)}
    roles = [("shadow", "blackforge"), ("blackforge", "shadow")]
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", _WRITER, str(SRC), str(database), role, other,
             str(gate), "25"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=environment,
        )
        for role, other in roles
    ]
    outputs = [process.communicate(timeout=180) for process in processes]
    for process, (stdout, stderr) in zip(processes, outputs, strict=True):
        assert process.returncode == 0, stderr
        assert "done" in stdout
        # The machine has an editable install pointing at another worktree;
        # the child must prove it imported THIS source tree.
        reported = Path(stdout.split("storage ", 1)[1].splitlines()[0])
        assert reported.resolve().is_relative_to(SRC.resolve()), reported
    # Without both markers the rendezvous never ran and the test would be
    # decorative: it must observe the real interleaving it claims to control.
    assert (gate / "shadow").exists() and (gate / "blackforge").exists()

    from criba.storage import Storage

    events = Storage(database).get("shared")["evidence"]
    notes = [event["note"] for event in events]
    assert len(events) == 50, f"lost update: only {len(events)} of 50 appends survived"
    assert len(set(notes)) == 50
    assert sum(note.startswith("shadow-") for note in notes) == 25
    assert sum(note.startswith("blackforge-") for note in notes) == 25

    con = Storage(database).connect()
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()


def test_storage_refuses_a_database_whose_schema_is_newer(tmp_path):
    database = tmp_path / "future.sqlite3"
    _seed_session(database)
    import sqlite3

    con = sqlite3.connect(database)
    try:
        con.execute("PRAGMA user_version = 999")
        con.commit()
    finally:
        con.close()
    from criba.storage import Storage

    with pytest.raises(RuntimeError, match="versi"):
        Storage(database)
