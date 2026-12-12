"""F60 rollback backup invariants; no live profile, no network."""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup_sqlite.py"
spec = importlib.util.spec_from_file_location("f60_backup_under_test", SCRIPT)
assert spec is not None and spec.loader is not None
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def make_db(path: Path, value: str = "source") -> None:
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE records (value TEXT NOT NULL)")
        con.execute("INSERT INTO records VALUES (?)", (value,))


def rows(path: Path) -> list[tuple[str]]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        return con.execute("SELECT value FROM records").fetchall()


@pytest.mark.parametrize("name", ["ordinary.db", "with space.db", "áé.db", "source#suffix.db", "percent%20.db", "source?query.db"])
def test_source_identity_and_receipt(tmp_path, name):
    if os.name == "nt" and "?" in name:
        pytest.skip("Windows does not permit '?' in filenames")
    src, dst = tmp_path / name, tmp_path / "backup.db"
    make_db(src)
    if "#" in name or "?" in name or "%20" in name:
        decoy = tmp_path / name.split("#")[0].split("?")[0].replace("%20", " ")
        make_db(decoy, "wrong database")
    before = src.read_bytes()
    result = backup.backup_sqlite(str(src), str(dst))
    assert rows(dst) == [("source",)]
    assert result == {"destino": str(dst), "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
                      "integrity": "ok", "size": dst.stat().st_size}
    assert src.read_bytes() == before


def test_destination_created_after_precheck_is_not_overwritten(tmp_path, monkeypatch):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    connect = sqlite3.connect
    raced = False
    original_bytes = b""

    def interleaved(*args, **kwargs):
        nonlocal raced, original_bytes
        if not raced:
            raced = True
            with closing(connect(dst)) as con, con:
                con.execute("CREATE TABLE records (value TEXT)")
                con.execute("INSERT INTO records VALUES ('other writer')")
            original_bytes = dst.read_bytes()
        return connect(*args, **kwargs)

    monkeypatch.setattr(backup.sqlite3, "connect", interleaved)
    with pytest.raises(FileExistsError):
        backup.backup_sqlite(str(src), str(dst))
    assert raced and dst.read_bytes() == original_bytes
    assert rows(dst) == [("other writer",)]
    assert set(tmp_path.iterdir()) == {src, dst}


def test_existing_destination_and_same_file_unchanged(tmp_path):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    make_db(dst, "existing")
    before = dst.read_bytes(), src.read_bytes()
    for target in (dst, src):
        with pytest.raises(FileExistsError):
            backup.backup_sqlite(str(src), str(target))
    assert before == (dst.read_bytes(), src.read_bytes())


def test_dangling_symlink_destination_not_followed(tmp_path):
    src, dst, target = (tmp_path / n for n in ("source.db", "backup.db", "absent.db"))
    make_db(src)
    try:
        dst.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    with pytest.raises(FileExistsError):
        backup.backup_sqlite(str(src), str(dst))
    assert dst.is_symlink() and not target.exists()


def test_corrupt_logical_database_fails_cli_without_publication(tmp_path):
    src, dst = tmp_path / "bad.db", tmp_path / "backup.db"
    with closing(sqlite3.connect(src)) as con, con:
        con.execute("CREATE TABLE records(value INTEGER CHECK(value > 0))")
        con.execute("PRAGMA ignore_check_constraints=ON")
        con.execute("INSERT INTO records VALUES (-1)")
    with closing(sqlite3.connect(src)) as con, con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
    result = subprocess.run([sys.executable, str(SCRIPT), str(src), str(dst)], capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "ERROR:" in result.stderr
    assert not dst.exists()
    assert set(tmp_path.iterdir()) == {src}


def test_invalid_source_leaves_no_backup_and_retry_works(tmp_path):
    src, dst = tmp_path / "bad.db", tmp_path / "backup.db"
    src.write_bytes(b"not a SQLite database" * 500)
    with pytest.raises(sqlite3.DatabaseError):
        backup.backup_sqlite(str(src), str(dst))
    assert set(tmp_path.iterdir()) == {src}
    src.unlink()
    make_db(src)
    assert backup.backup_sqlite(str(src), str(dst))["integrity"] == "ok"
    assert rows(dst) == [("source",)]


def test_hash_failure_never_publishes_unverified_backup(tmp_path, monkeypatch):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    def fail(_path):
        raise OSError("simulated hash read failure")
    monkeypatch.setattr(backup, "sha256_file", fail)
    with pytest.raises(OSError, match="hash read failure"):
        backup.backup_sqlite(str(src), str(dst))
    assert set(tmp_path.iterdir()) == {src}


def test_committed_wal_is_backed_up_and_uncommitted_is_not(tmp_path):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    con = sqlite3.connect(src)
    try:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("INSERT INTO records VALUES ('committed wal')")
        con.commit()
        con.execute("INSERT INTO records VALUES ('uncommitted')")
        assert (tmp_path / "source.db-wal").stat().st_size > 0
        result = backup.backup_sqlite(str(src), str(dst))
        assert rows(dst) == [("source",), ("committed wal",)]
        assert result["sha256"] == hashlib.sha256(dst.read_bytes()).hexdigest()
        assert not (tmp_path / "backup.db-wal").exists()
    finally:
        con.rollback()
        con.close()


def test_concurrent_processes_only_one_success(tmp_path):
    a, b, dst = (tmp_path / n for n in ("a.db", "b.db", "backup.db"))
    make_db(a, "a")
    make_db(b, "b")
    procs = [subprocess.Popen([sys.executable, str(SCRIPT), str(src), str(dst)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for src in (a, b)]
    try:
        results = [p.communicate(timeout=15) for p in procs]
        assert sorted(p.returncode for p in procs) == [0, 1]
        winner = next(i for i, p in enumerate(procs) if p.returncode == 0)
        assert rows(dst) == [("ab"[winner],)]
        assert hashlib.sha256(dst.read_bytes()).hexdigest() in results[winner][0]
        assert set(tmp_path.iterdir()) == {a, b, dst}
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()


def test_unsupported_atomic_publication_fails_closed(tmp_path, monkeypatch):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    def fail(*_args, **_kwargs):
        raise OSError("hard links unavailable")
    monkeypatch.setattr(backup.os, "rename" if os.name == "nt" else "link", fail)
    with pytest.raises(OSError, match="hard links unavailable"):
        backup.backup_sqlite(str(src), str(dst))
    assert set(tmp_path.iterdir()) == {src}


def test_fsync_failure_fails_closed(tmp_path, monkeypatch):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src)
    def fail(_fd):
        raise OSError("flush failure")
    monkeypatch.setattr(backup.os, "fsync", fail)
    with pytest.raises(OSError, match="flush failure"):
        backup.backup_sqlite(str(src), str(dst))
    assert set(tmp_path.iterdir()) == {src}


def test_missing_source_does_not_create_database(tmp_path):
    src, dst = tmp_path / "absent.db", tmp_path / "backup.db"
    with pytest.raises(FileNotFoundError):
        backup.backup_sqlite(str(src), str(dst))
    assert not list(tmp_path.iterdir())


def test_fresh_process_reopens_backup_without_source(tmp_path):
    src, dst = tmp_path / "source.db", tmp_path / "backup.db"
    make_db(src, "recovered")
    run = subprocess.run([sys.executable, str(SCRIPT), str(src), str(dst)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr
    src.unlink()
    run = subprocess.run([sys.executable, "-c", "import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('SELECT value FROM records').fetchone()[0])", str(dst)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0 and run.stdout.strip() == "recovered"
