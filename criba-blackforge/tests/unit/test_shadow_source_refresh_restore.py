"""Restored source history is visible, without pretending a new refresh."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from criba.intelligence.storage.store import IntelligenceStore


@pytest.fixture
def open_window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    pytest.importorskip("PySide6.QtWidgets")
    from criba.intelligence.sources.transport import Transport
    from PySide6.QtWidgets import QApplication

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    def no_network(*args, **kwargs):
        pytest.fail("Reading history must never use live transport")

    monkeypatch.setattr(Transport, "get", no_network)
    app = QApplication.instance() or QApplication([])
    windows = []

    def make():
        win = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
        windows.append(win)
        return win

    yield make
    for win in windows:
        win.close()
    app.processEvents()


def _save_report(directory, age, state="success", network=True, **extra):
    stamp = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=age)
    store = IntelligenceStore(directory / "intelligence.sqlite3")
    try:
        payload = {
            "run_id": "875787c63b144e55aae12abb50b86d01",
            "state": state,
            "network_acquisition": network,
            "offline": False,
            "report_persisted": True,
            "persisted": True,
            "totals": {"network_queries": 1 if network is True else 0,
                       "cached_queries": 0 if network is True else 1,
                       "errores": 0 if state == "success" else 1},
            "generated_at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            **extra,
        }
        store.save_refresh_report(payload)
    finally:
        store.close()
    return stamp


@pytest.mark.parametrize("age,label,stale", [(2, "Hace 2 min", False), (125, "Hace 2 h", True)])
def test_new_window_restores_persisted_timestamp_without_live_refresh(
    tmp_path, open_window, age, label, stale,
):
    stamp = _save_report(tmp_path, age=age)
    win = open_window()
    assert win.sources_updated_at == stamp
    assert win.footer.sources_block._sub_label.text() == label
    assert win.topcards.stale_warn.isVisibleTo(win.topcards) is stale
    assert win.topcards.btn_act.isEnabled()
    assert not win._live_workers
    assert not win.notifications
    assert win.errorBanner.isHidden()
    store = IntelligenceStore(tmp_path / "intelligence.sqlite3")
    try:
        assert store._conn.execute(
            "SELECT count(*) FROM intel_cache WHERE cache_key LIKE 'refresh:%'"
        ).fetchone()[0] == 1
    finally:
        store.close()


@pytest.mark.parametrize(
    "state,network,label_key",
    [
        ("error", True, "sources.error"),
        ("partial", True, "sources.partial"),
        ("cancelled", True, "sources.cancelled"),
        ("success", False, "sources.cached"),
    ],
)
def test_non_fresh_report_never_looks_fresh(tmp_path, open_window, state, network, label_key):
    from criba.ui.i18n import t

    _save_report(tmp_path, age=2, state=state, network=network)
    win = open_window()
    assert win.footer.sources_block._sub_label.text() == t(label_key)
    assert win.sources_updated_at is None
    assert win.topcards.stale_warn.isVisibleTo(win.topcards)
    assert win.errorBanner.isHidden()


@pytest.mark.parametrize(
    "overrides",
    [
        {"network": "true"}, {"network": 1},
        {"generated_at": []}, {"generated_at": "2026-10-01"},
        {"age": -20}, {"persisted": False}, {"report_persisted": False},
        {"offline": True},
        {"totals": {"network_queries": True, "cached_queries": 0, "errores": 0}},
        {"totals": {"network_queries": 1, "cached_queries": 0, "errores": 1}},
        {"totals": {"network_queries": 0, "cached_queries": 0, "errores": 0}},
        {"state": ["success"]},
    ],
)
def test_untrusted_or_contradictory_history_is_not_promoted(tmp_path, open_window, overrides):
    _save_report(tmp_path, **{"age": 2, **overrides})
    win = open_window()
    assert win.sources_updated_at is None
    assert win.footer.sources_block._sub_label.text() == "Sin actualizar"


def test_cold_start_does_not_create_intelligence_store(tmp_path, open_window):
    win = open_window()
    assert win.sources_updated_at is None
    assert not (tmp_path / "intelligence.sqlite3").exists()


def test_latest_inaccessible_report_does_not_promote_older_success(tmp_path, open_window):
    _save_report(tmp_path, age=2)
    _save_report(
        tmp_path, age=1, run_id="a" * 32,
        state="error", excessive="x" * 263000,
    )
    win = open_window()
    assert win.sources_updated_at is None
    assert win.sources_report is None


def test_row_identity_must_match_its_report(tmp_path, open_window):
    _save_report(tmp_path, age=2)
    store = IntelligenceStore(tmp_path / "intelligence.sqlite3")
    try:
        with store._conn:
            store._conn.execute(
                "UPDATE intel_cache SET cache_key = ? WHERE cache_key LIKE 'refresh:%'",
                ("refresh:" + "a" * 32,),
            )
    finally:
        store.close()
    assert open_window().sources_updated_at is None


@pytest.mark.parametrize("kind", ["damaged-file", "nested-payload"])
def test_unreadable_history_does_not_break_startup(tmp_path, open_window, kind):
    path = tmp_path / "intelligence.sqlite3"
    if kind == "damaged-file":
        path.write_bytes(b"not a database")
    else:
        _save_report(tmp_path, age=2)
        store = IntelligenceStore(path)
        try:
            with store._conn:
                store._conn.execute(
                    "UPDATE intel_cache SET payload = ? WHERE cache_key LIKE 'refresh:%'",
                    ('{"bad":' + "[" * 5000 + "0" + "]" * 5000 + "}",),
                )
        finally:
            store.close()
    win = open_window()
    assert win.sources_updated_at is None
    assert win.topcards.btn_act.isEnabled()


def test_future_store_schema_is_not_interpreted_as_current(tmp_path, open_window):
    import sqlite3

    _save_report(tmp_path, age=2)
    path = tmp_path / "intelligence.sqlite3"
    observer = sqlite3.connect(path)
    try:
        observer.execute("PRAGMA user_version=999")
        assert open_window().sources_updated_at is None
        assert observer.execute("PRAGMA user_version").fetchone()[0] == 999
    finally:
        observer.close()


def test_duplicate_report_fields_cannot_promote_freshness(tmp_path, open_window):
    _save_report(tmp_path, age=2)
    store = IntelligenceStore(tmp_path / "intelligence.sqlite3")
    try:
        with store._conn:
            store._conn.execute(
                "UPDATE intel_cache SET payload = ? || substr(payload, 2)"
                " WHERE cache_key LIKE 'refresh:%'",
                ('{"network_acquisition": false,',),
            )
    finally:
        store.close()
    assert open_window().sources_updated_at is None
