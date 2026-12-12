"""B2 - what BLACKFORGE archives is what Shadow can read back.

BLACKFORGE runs in its own process and persists a headless packet through
``Storage.save_blackforge_history``.  Shadow then lists that session, reloads it
and verifies its identity before offering it as history.  The test keeps the
two sides in separate processes so it exercises the real shared database
contract instead of an in-memory shortcut.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

pytest.importorskip("PySide6.QtWidgets")
pytestmark = pytest.mark.integration

_WRITER = r"""
import sys
sys.path.insert(0, sys.argv[1])
from criba.blackforge_pipeline import run_headless
from criba.storage import Storage

database, session_id = sys.argv[2], sys.argv[3]
store = Storage(database)
packet = run_headless(query="Revisar la superficie de una API propia", session_id=session_id)
store.save_blackforge_session(
    session_id, packet["query"], packet,
    {"profile": "hybrid", "seed": 1},
)
print(packet["status"], len(packet["ideas"]))
"""


def test_blackforge_session_written_by_its_process_is_readable_by_shadow(tmp_path):
    database = tmp_path / "shared.sqlite3"
    session_id = "bf-return-20261209"
    process = subprocess.run(
        [sys.executable, "-c", _WRITER, str(SRC), str(database), session_id],
        capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    assert process.returncode == 0, process.stderr
    assert process.stdout.startswith("OK")

    sys.path.insert(0, str(SRC))
    from criba.storage import Storage
    from criba.ui.dialogs import is_blackforge_history, verify_blackforge_history

    shadow_store = Storage(database)
    listed = shadow_store.list_sessions(50)
    row = next((item for item in listed if item["id"] == session_id), None)
    assert row is not None, "Shadow history does not list the BLACKFORGE session"

    session = shadow_store.get(session_id)
    assert is_blackforge_history(session["packet"])
    verify_blackforge_history(session)  # raises if identity/query/status diverge
    ideas = session["packet"]["ideas"]
    assert ideas and all(isinstance(idea, dict) for idea in ideas)
    assert session["status"] == "OK"


def test_tampered_blackforge_session_is_rejected_by_shadow_history(tmp_path):
    database = tmp_path / "tampered.sqlite3"
    session_id = "bf-tampered"
    process = subprocess.run(
        [sys.executable, "-c", _WRITER, str(SRC), str(database), session_id],
        capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    assert process.returncode == 0, process.stderr

    import sqlite3

    con = sqlite3.connect(database)
    try:
        with con:
            con.execute(
                "UPDATE sessions SET status='COMPLETED' WHERE id=?", (session_id,),
            )
    finally:
        con.close()

    sys.path.insert(0, str(SRC))
    from criba.storage import Storage
    from criba.ui.dialogs import verify_blackforge_history

    with pytest.raises(ValueError, match="Estado"):
        verify_blackforge_history(Storage(database).get(session_id))
