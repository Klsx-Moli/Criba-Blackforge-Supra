"""Evidence DB must preserve unsupported and partially migrated archives."""
from contextlib import closing
import sqlite3

import pytest
from criba.intelligence.storage import DB_VERSION, IntelligenceStore
from criba.intelligence.storage import store as module


def test_future_evidence_database_is_untouched(tmp_path):
    db = tmp_path / 'future.sqlite3'
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(f'PRAGMA user_version={DB_VERSION + 1}')
        conn.execute('CREATE TABLE legacy_marker(value TEXT)')
        conn.commit()
    before = db.read_bytes()
    with pytest.raises(RuntimeError, match='schema'):
        opened = IntelligenceStore(db)
        opened.close()
    assert db.read_bytes() == before


def test_evidence_migration_rolls_back_all_ddl(tmp_path, monkeypatch):
    db = tmp_path / 'legacy.sqlite3'
    with closing(sqlite3.connect(db)) as conn:
        conn.execute('CREATE TABLE legacy_marker(value TEXT)')
        conn.execute("INSERT INTO legacy_marker VALUES ('keep')")
        conn.commit()
    original = module._SCHEMA
    monkeypatch.setattr(module, '_SCHEMA', original + '\nCREATE TABLE legacy_marker (conflict TEXT);\n')
    with pytest.raises(sqlite3.DatabaseError):
        IntelligenceStore(db)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 0
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('legacy_marker',)]
        assert conn.execute('SELECT value FROM legacy_marker').fetchone() == ('keep',)
    monkeypatch.setattr(module, '_SCHEMA', original)
    store = IntelligenceStore(db)
    try:
        assert store.migrate() == DB_VERSION
        assert store._conn.execute('SELECT value FROM legacy_marker').fetchone()[0] == 'keep'
    finally:
        store.close()


@pytest.mark.parametrize('method,key,payload', [
    ('save_claim', 'claim_id', {'text': 'claim'}),
    ('save_signal', 'signal_id', {'kind': 'burst'}),
    ('save_hypothesis', 'hypothesis_id', {'statement': 'hypothesis'}),
    ('save_gap', 'gap_id', {'statement': 'gap'}),
    ('save_entity', 'entity_id', {'label': 'entity'}),
])
@pytest.mark.parametrize('bad_id', [None, '', '  '])
def test_archive_identity_cannot_be_null_or_empty(tmp_path, method, key, payload, bad_id):
    store = IntelligenceStore(tmp_path / 'evidence.sqlite3')
    try:
        with pytest.raises(ValueError, match='identity'):
            getattr(store, method)({**payload, key: bad_id})
    finally:
        store.close()


def test_unknown_column_cannot_enter_generated_sql(tmp_path):
    store = IntelligenceStore(tmp_path / 'evidence.sqlite3')
    try:
        with pytest.raises(ValueError, match='fields'):
            store.save_signal({'signal_id': 's', 'kind': 'burst', 'unknown_column': 'x'})
        assert store._conn.execute('SELECT count(*) FROM intel_signals').fetchone()[0] == 0
        store.save_signal({'signal_id': 's', 'kind': 'burst', 'topic': 'valid'})
        assert store._conn.execute('SELECT topic FROM intel_signals').fetchone()[0] == 'valid'
    finally:
        store.close()
