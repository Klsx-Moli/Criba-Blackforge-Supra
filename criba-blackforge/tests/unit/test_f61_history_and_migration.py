"""Read-only historic BLACKFORGE reports and atomic schema initialization."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from criba.storage import SCHEMA_VERSION, Storage


def test_future_database_is_not_modified(tmp_path):
    db = tmp_path / 'future.sqlite3'
    with closing(sqlite3.connect(db)) as con:
        con.execute(f'PRAGMA user_version={SCHEMA_VERSION + 1}')
        con.execute('CREATE TABLE future(value TEXT)')
        con.commit()
    before = db.read_bytes()
    with pytest.raises(RuntimeError, match='más nueva'):
        Storage(db)
    assert db.read_bytes() == before
    with closing(sqlite3.connect(db)) as con:
        assert con.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'


def test_schema_failure_does_not_leave_partial_tables(tmp_path, monkeypatch):
    db = tmp_path / 'legacy.sqlite3'
    real_connect = sqlite3.connect
    with closing(real_connect(db)) as con:
        con.execute('CREATE TABLE legacy_marker(value TEXT)')
        con.execute("INSERT INTO legacy_marker VALUES ('keep')")
        con.commit()

    def connect(*args, **kwargs):
        con = real_connect(*args, **kwargs)
        con.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                           if action == sqlite3.SQLITE_CREATE_TABLE and name == 'chain_outputs'
                           else sqlite3.SQLITE_OK)
        return con

    monkeypatch.setattr(sqlite3, 'connect', connect)
    with pytest.raises(sqlite3.DatabaseError):
        Storage(db)
    with closing(real_connect(db)) as con:
        assert con.execute('PRAGMA user_version').fetchone()[0] == 0
        assert con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('legacy_marker',)]
        assert con.execute('SELECT value FROM legacy_marker').fetchone() == ('keep',)
    monkeypatch.setattr(sqlite3, 'connect', real_connect)
    store = Storage(db)
    with closing(store.connect()) as con:
        assert con.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert con.execute('SELECT value FROM legacy_marker').fetchone()[0] == 'keep'


@pytest.mark.parametrize('kind', ['headless', 'legacy'])
def test_blackforge_history_never_launches_or_replaces_active_problem(tmp_path, monkeypatch, kind):
    from PySide6.QtWidgets import QApplication
    from criba.ui import actions, dialogs
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    window = ShadowWindow(database=tmp_path / 'history.sqlite3')
    packet = {'activation_id': 'archived', 'timestamp': '2026-01-01',
              'ideas': [{'title': 'Historic marker', 'description': 'Recorded proposal'}]}
    if kind == 'headless':
        packet.update(schema='blackforge_headless_packet', schema_version='2.1.0',
                      session_id='archived', query='historical problem', status='OK')
        window.store.save_blackforge_session('archived', 'historical problem', packet, {})
    else:
        packet.update(selected_current={'id': 'blackforge'}, original_query='historical problem')
        window.store.save('historical problem', packet, {})
    before = window.store.get('archived')
    seen = []
    window.problem = 'active problem'
    monkeypatch.setattr(dialogs, 'show_history', lambda _window: {'packet': before['packet']})
    monkeypatch.setattr(dialogs, 'show_blackforge_history', lambda _window, data: seen.append(data), raising=False)
    monkeypatch.setattr(window, 'show_blackforge_page', lambda **_: pytest.fail('must not launch historical report as a new session'))
    try:
        actions.on_historial(window)
        assert seen == [packet]
        assert window.problem == 'active problem'
        assert window.store.get('archived') == before
    finally:
        window.close()
        app.processEvents()


def test_future_schema_is_rejected_on_reused_store(tmp_path):
    db = tmp_path / 'future-replaced.sqlite3'
    store = Storage(db)
    with closing(sqlite3.connect(db)) as con:
        con.execute(f'PRAGMA user_version={SCHEMA_VERSION + 1}')
        con.commit()
    with pytest.raises(RuntimeError, match='más nueva'):
        store.connect()


@pytest.mark.parametrize('field,value', [
    ('session_id', 'other'), ('query', 'other'), ('status', 'other'),
    ('ideas', {}), ('ideas', [None]), ('schema', 'not-blackforge'),
])
def test_headless_history_rejects_contradictory_packet(tmp_path, field, value):
    from criba.ui.dialogs import verify_blackforge_history

    packet = {'schema': 'blackforge_headless_packet', 'schema_version': '2.1.0',
              'session_id': 'archived', 'query': 'problem', 'status': 'OK',
              'timestamp': '2026-01-01', 'ideas': [{'title': 'Historic marker'}]}
    store = Storage(tmp_path / 'history.sqlite3')
    store.save_blackforge_session('archived', 'problem', packet, {})
    row = store.get('archived')
    verify_blackforge_history(row)
    row['packet'][field] = value
    with pytest.raises(ValueError):
        verify_blackforge_history(row)


def test_real_history_dialog_displays_archived_report_read_only(tmp_path):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QPushButton, QTextEdit
    from criba.ui import actions
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    window = ShadowWindow(database=tmp_path / 'history.sqlite3')
    packet = {'schema': 'blackforge_headless_packet', 'schema_version': '2.1.0',
              'session_id': 'archived', 'query': 'historical problem', 'status': 'OK',
              'timestamp': '2026-01-01', 'ideas': [{'title': 'Historic marker'}]}
    window.store.save_blackforge_session('archived', packet['query'], packet, {})
    window.problem = 'active problem'
    observations = []
    timer = QTimer()
    timer.setInterval(50)

    def interact():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QDialog):
            return
        if dialog.windowTitle() == 'Historial de ideas':
            entries = dialog.findChild(QListWidget)
            if entries is not None:
                entries.setCurrentRow(0)
                next(b for b in dialog.findChildren(QPushButton)
                     if b.text() == 'Cargar como idea activa').click()
        elif dialog.windowTitle() == 'BLACKFORGE · Informe histórico':
            report = dialog.findChild(QTextEdit)
            observations.append((report.isReadOnly(), report.toPlainText()))
            dialog.accept()

    timer.timeout.connect(interact)
    timer.start()
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(lambda: QApplication.activeModalWidget().reject()
                             if QApplication.activeModalWidget() else None)
    watchdog.start(3000)
    try:
        actions.on_historial(window)
        assert len(observations) == 1
        assert observations[0][0]
        import json
        assert json.loads(observations[0][1]) == packet
        assert window.problem == 'active problem'
        assert len(window.store.list_sessions()) == 1
    finally:
        watchdog.stop()
        timer.stop()
        window.close()
        app.processEvents()
