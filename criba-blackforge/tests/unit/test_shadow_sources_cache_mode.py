"""Real Shadow widget → worker → configured sources → SQLite, with zero egress."""
from __future__ import annotations

from pathlib import Path
from time import monotonic

import pytest
from criba.intelligence.contracts import EvidenceDocument, ProvenanceRecord
from criba.intelligence.storage.store import IntelligenceStore

PROBLEM = "Reducir esperas al preparar pedidos"
SOURCES = ("crossref", "github", "wikipedia", "google_patents")


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.delenv("CRIBA_IIE_EXTRA_SOURCES", raising=False)
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    win = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    win.problem = PROBLEM
    win.show()
    try:
        yield win
    finally:
        win.close()
        app.processEvents()


def _seed(path, *, missing):
    store = IntelligenceStore(path)
    try:
        for index, source in enumerate(SOURCES):
            if source == missing:
                continue
            doc = EvidenceDocument(
                doc_id=f"warehouse-guide-{index}", source_id=source, kind="paper",
                title="Guía de preparación de pedidos",
                abstract="Eliminar esperas al agrupar referencias.",
                url=f"https://example.test/guide/{index}",
                provenance=ProvenanceRecord(
                    source_id=source, retrieved_at="2026-10-01T10:00:00Z",
                ),
            )
            # Same lookup used by the real source adapters, independent of report output.
            store.cache_set(f"src:{source}:q:{PROBLEM}:n:5:[]", [doc.to_dict()], 120)
    finally:
        store.close()


@pytest.mark.parametrize("missing", [None, "wikipedia"], ids=["hit", "miss"])
def test_cache_only_button_does_not_send_objective_when_cache_is_incomplete(
    tmp_path, monkeypatch, window, missing,
):
    from criba.intelligence.sources.transport import Transport
    from PySide6.QtTest import QTest

    attempts = []

    def forbidden(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Cache-only mode reached HTTP")

    # A missing cache entry would call THIS spy if offline wiring were severed.
    monkeypatch.setattr(Transport, "_real_sender", forbidden)
    path = tmp_path / "intelligence.sqlite3"
    _seed(path, missing=missing)
    toggle = window.topcards.sources_cache_only
    assert not toggle.isChecked()
    toggle.click()
    assert toggle.isChecked()
    button = window.topcards.btn_act
    button.click()
    assert not toggle.isEnabled()
    deadline = monotonic() + 6
    while not button.isEnabled() and monotonic() < deadline:
        QTest.qWait(15)
    assert button.isEnabled() and toggle.isEnabled() and toggle.isChecked()
    assert attempts == []
    report = window.sources_report
    assert report["offline"] is True and report["network_acquisition"] is False
    assert report["state"] == ("partial" if missing else "success")
    total = len(SOURCES) - int(missing is not None)
    assert report["totals"]["cached_queries"] == total
    assert report["totals"]["nuevos"] == total
    assert report["totals"]["http_requests"] == 0
    assert sum(row["offline_blocked"] for row in report["per_source"]) == int(missing is not None)
    assert window.sources_updated_at is None

    reader = IntelligenceStore(path)
    try:
        assert reader.get_latest_refresh_report()["run_id"] == report["run_id"]
        persisted = reader.search_documents("pedidos")
        assert {row["source_id"] for row in persisted} == set(SOURCES) - {missing}
        assert all(
            row["provenance"]["retrieved_at"] == "2026-10-01T10:00:00Z"
            for row in persisted
        )
    finally:
        reader.close()


def test_source_error_unlocks_cache_toggle_without_changing_user_choice(monkeypatch, window):
    from criba.ui import actions
    from PySide6.QtTest import QTest

    def missing():
        raise RuntimeError("fixture storage unavailable")

    monkeypatch.setattr(actions, "_refresh_store", missing)
    toggle = window.topcards.sources_cache_only
    toggle.click()
    button = window.topcards.btn_act
    button.click()
    assert not toggle.isEnabled()
    deadline = monotonic() + 6
    while not button.isEnabled() and monotonic() < deadline:
        QTest.qWait(15)
    assert toggle.isEnabled() and toggle.isChecked() and button.isEnabled()
    assert "fixture storage unavailable" in window.errorBannerText.text()
    assert window.sources_updated_at is None


def test_unchecked_option_keeps_online_intent_without_contacting_sources(monkeypatch, window):
    from criba.intelligence import refresh
    from PySide6.QtTest import QTest

    calls = []

    def spy(queries, *, offline, profile, **_kwargs):
        calls.append((queries, offline, profile))
        return {"state": "error", "per_source": [], "totals": {
            "documentos": 0, "nuevos": 0, "duplicados": 0, "errores": 1,
        }}

    monkeypatch.setattr(refresh, "refresh_sources", spy)
    button = window.topcards.btn_act
    button.click()
    deadline = monotonic() + 6
    while not button.isEnabled() and monotonic() < deadline:
        QTest.qWait(15)
    assert button.isEnabled()
    assert calls == [([PROBLEM], False, "general")]


def test_packaged_probe_logic_in_fresh_unfrozen_process(tmp_path, monkeypatch):
    """Exercise the probe and outer SQL verifier, not claim Windows packaging."""
    import json
    import os
    import sqlite3
    import subprocess
    import sys

    pytest.importorskip("PySide6.QtWidgets")
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    from verify_shadow_bundle_journey import _assert_source_fixture, _seed_source_fixture

    home = tmp_path / "criba-shadow-release-source-test" / "isolated-state"
    _seed_source_fixture(home)
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "CRIBASHADOW_HOME": str(home),
        "CRIBA_MODEL_CONFIG": str(home / "models.json"),
        "PYTHONPATH": os.pathsep.join(map(str, [root / "src", root / "shadow_ui"])),
        # The probe refuses profiles outside the system temp.  This harness owns
        # its temp directory (pytest may run with a custom basetemp), so the
        # child's temp is declared instead of assuming pytest's default.
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
    }
    env.pop("CRIBA_IIE_EXTRA_SOURCES", None)
    code = """
import os
from pathlib import Path
from PySide6.QtWidgets import QApplication
from shadow_bundle_probe import start_bundle_probe
from shadow_window import ShadowWindow
home = Path(os.environ["CRIBASHADOW_HOME"])
app = QApplication([])
window = ShadowWindow(database=str(home / "shadow.sqlite3"))
window.show()
start_bundle_probe(app, window, home, "sources")
raise SystemExit(app.exec())
"""
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=home, env=env, text=True,
        capture_output=True, timeout=30, check=False,
    )
    receipt_path = home / "bundle-verification" / "sources-report.json"
    failure = receipt_path.read_text(encoding="utf-8") if receipt_path.is_file() else ""
    assert proc.returncode == 0, (proc.stderr[-1500:], failure)
    receipt = {**json.loads(failure), "actual_exit_code": proc.returncode}
    _assert_source_fixture(home, receipt)

    with pytest.raises(RuntimeError, match="actual UI result"):
        _assert_source_fixture(home, {**receipt, "transport_attempts": False})
    db = sqlite3.connect(home / "intelligence.sqlite3")
    try:
        # A plausible receipt alone must not survive missing durable rows.
        with db:
            db.execute("DELETE FROM intel_documents WHERE source_id='crossref'")
    finally:
        db.close()
    with pytest.raises(RuntimeError, match="expected evidence"):
        _assert_source_fixture(home, receipt)


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_cache_toggle_and_refresh_are_inside_shadow_viewport(window, size):
    from PySide6.QtWidgets import QApplication

    window.resize(*size)
    QApplication.processEvents()
    assert (window.width(), window.height()) == size
    for control in (window.topcards.sources_cache_only, window.topcards.btn_act):
        assert control.isVisibleTo(window)
        assert window.topcards.rect().contains(
            control.mapTo(window.topcards, control.rect().center())
        )
        assert window.rect().contains(control.mapTo(window, control.rect().center()))


def test_source_probe_refuses_profile_outside_system_temp(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    import shadow_bundle_probe

    home = tmp_path / "outside" / "criba-shadow-release-not-temporary" / "isolated-state"
    monkeypatch.setenv("CRIBASHADOW_HOME", str(home))
    system_temp = str(tmp_path / "system")
    monkeypatch.setattr(shadow_bundle_probe.tempfile, "gettempdir", lambda: system_temp)
    with pytest.raises(RuntimeError, match="system-temp"):
        shadow_bundle_probe.start_bundle_probe(None, None, home, "sources")
