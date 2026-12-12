"""Profile isolation and desktop hand-off, no inference or external network."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from criba import inventar, lottery, model_config, rescate, storage, supra_dossier
from criba.intelligence import off_policy, outcome_store, refresh


@pytest.mark.parametrize('which', ['models', 'ledger', 'outcomes', 'policy', 'lottery', 'rescue', 'dossiers', 'evidence', 'sessions'])
def test_explicit_shadow_home_is_profile_boundary(tmp_path, monkeypatch, which):
    root = tmp_path / 'copia ñ con espacios'
    unrelated = tmp_path / 'perfil habitual'
    monkeypatch.setenv('CRIBASHADOW_HOME', str(root))
    monkeypatch.setenv('LOCALAPPDATA', str(unrelated))
    monkeypatch.delenv('CRIBA_MODEL_CONFIG', raising=False)
    if which == 'evidence':
        evidence = refresh.default_store()
        assert evidence is not None
        try:
            path = evidence.path
        finally:
            evidence.close()
    else:
        path = {
            'models': model_config.model_config_path,
            'ledger': inventar._ledger_dir,
            'outcomes': outcome_store._default_store_path,
            'policy': off_policy._default_log_path,
            'lottery': lottery.default_output_dir,
            'rescue': rescate._default_rescate_path,
            'dossiers': supra_dossier._dossiers_dir,
            'sessions': lambda: storage.Storage().path,
        }[which]()
    assert path.is_relative_to(root)
    assert not unrelated.exists()


def test_relative_profile_resolved_for_launcher(tmp_path, monkeypatch):
    import criba_shadow_main as launcher

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('CRIBASHADOW_HOME', 'profile with spaces')
    assert launcher.data_root() == tmp_path / 'profile with spaces'


def test_existing_defaults_and_explicit_model_override_preserved(tmp_path, monkeypatch):
    monkeypatch.delenv('CRIBASHADOW_HOME', raising=False)
    monkeypatch.delenv('CRIBA_MODEL_CONFIG', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    assert model_config.model_config_path() == tmp_path / 'CRIBA-Blackforge' / 'models.json'
    monkeypatch.setenv('CRIBASHADOW_HOME', str(tmp_path / 'copy'))
    explicit = tmp_path / 'explicit.json'
    monkeypatch.setenv('CRIBA_MODEL_CONFIG', str(explicit))
    assert model_config.model_config_path() == explicit


def test_blackforge_entry_preserves_explicit_database_and_query(tmp_path, monkeypatch):
    from criba import blackforge_gui

    called = []
    monkeypatch.setattr(blackforge_gui, 'run', lambda **kwargs: called.append(kwargs) or 0)
    db = tmp_path / 'datos ñ.sqlite3'
    query = '--prefijo literal con espacios y "comillas"'
    assert blackforge_gui.main([f'--database={db}', f'--query={query}']) == 0
    assert called == [{'database': str(db), 'query': query}]


def test_shadow_child_uses_same_database_in_real_process(tmp_path, monkeypatch):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from criba.ui import app_bridge
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    db = tmp_path / 'sesiones ñ.sqlite3'
    receipt = tmp_path / 'child.txt'
    # Exercise the QProcess argv and real entry point, including fresh SQLite
    # readback. The child's GUI loop is replaced only to keep the test bounded.
    child = '''import sys
from pathlib import Path
from criba import blackforge_gui
from criba.storage import Storage

def run(database=None, query=""):
    assert Storage(database).path == Path(sys.argv[1])
    assert query == "--literal"
    Path(sys.argv[2]).write_text(Storage(database).get("fixture")['query'], encoding='utf-8')
    return 0
blackforge_gui.run = run
raise SystemExit(blackforge_gui.main(sys.argv[3:]))
'''
    launch = app_bridge.BlackforgeLaunchSpec(sys.executable, ('-c', child, str(db), str(receipt)))
    monkeypatch.setattr(app_bridge, 'resolve_blackforge_launch', lambda: launch)
    monkeypatch.setenv('CRIBASHADOW_HOME', str(tmp_path / 'other-profile'))
    window = ShadowWindow(database=db)
    try:
        window.store.save('literal query', {'activation_id': 'fixture', 'timestamp': '2026-01-01', 'selected_current': {'id': 'example'}}, {})
        window.problem = '--literal'
        window.show_blackforge_page()
        child_process = window._ctx._bf_process
        assert child_process is not None
        assert child_process.waitForFinished(10000)
        assert child_process.exitCode() == 0, bytes(child_process.readAllStandardError()).decode(errors='replace')
        assert receipt.read_text(encoding='utf-8') == 'literal query'
    finally:
        window.close()
        app.processEvents()
