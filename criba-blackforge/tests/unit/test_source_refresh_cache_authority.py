"""Cached search responses are not newer document observations."""
from __future__ import annotations

import sqlite3

import pytest
from criba.intelligence.contracts import EvidenceDocument, ProvenanceRecord, SourceQueryResult
from criba.intelligence.refresh import format_report, refresh_sources
from criba.intelligence.sources import default_context
from criba.intelligence.sources.protocol import IntelligenceSource
from criba.intelligence.storage.store import IntelligenceStore


class _WarehouseSource(IntelligenceSource):
    SOURCE_ID = "fixture_warehouse"
    RATE_LIMIT_S = 0

    def __init__(self, store, revised_title):
        super().__init__(default_context(cache=store))
        self.revised_title = revised_title
        self.acquisitions = []

    def _search(self, query, limit, **params):
        self.acquisitions.append(query)
        first = query == "ramp planning"
        title = "Warehouse ramp checklist" if first else self.revised_title
        date = "2026-10-01T10:00:00Z" if first else "2026-10-01T12:00:00Z"
        return SourceQueryResult(
            source_id=self.SOURCE_ID, query_text=query, ok=True,
            documents=[EvidenceDocument(
                doc_id="warehouse-checklist", source_id=self.SOURCE_ID, title=title,
                url="https://example.test/warehouse-checklist",
                provenance=ProvenanceRecord(source_id=self.SOURCE_ID, retrieved_at=date),
            )],
        )


def _snapshot(path):
    with sqlite3.connect(path) as observer:
        return observer.execute(
            "SELECT title, provenance, content_hash FROM intel_documents"
            " WHERE doc_id = 'warehouse-checklist'"
        ).fetchone()


@pytest.mark.parametrize(
    "title,conflicts",
    [("Warehouse ramp checklist v2", 1), ("Warehouse ramp checklist", 0)],
    ids=("different-content", "same-content-older-provenance"),
)
def test_cache_replay_does_not_replace_persisted_evidence(tmp_path, title, conflicts):
    path = tmp_path / "intelligence.sqlite3"
    store = IntelligenceStore(path)
    try:
        source = _WarehouseSource(store, title)
        refresh_sources(["ramp planning"], store=store, sources=[source])
        refresh_sources(["ramp design"], store=store, sources=[source])
        assert source.acquisitions == ["ramp planning", "ramp design"]
        latest = _snapshot(path)
        assert latest[0] == title and "T12:00:00Z" in latest[1]
    finally:
        store.close()

    reopened = IntelligenceStore(path)
    try:
        source = _WarehouseSource(reopened, title)
        report = refresh_sources(["ramp planning"], store=reopened, sources=[source])
        assert source.acquisitions == []
        assert report["totals"]["cached_queries"] == 1
        assert report["network_acquisition"] is False
        assert _snapshot(path) == latest
        assert report["totals"]["cache_conflicts"] == conflicts
        assert report["totals"]["duplicados"] == 1 - conflicts
        assert report["totals"]["modificados"] == 0
        assert ("Versiones de caché no aplicadas: 1" in format_report(report)) is bool(conflicts)
    finally:
        reopened.close()


def test_cache_recovers_missing_document_without_suppressing_later_observation(tmp_path):
    store = IntelligenceStore(tmp_path / "intelligence.sqlite3")
    try:
        title = "Warehouse ramp checklist"
        source = _WarehouseSource(store, title)
        # A previous successful fetch was cached, but never reached document storage.
        source.search("ramp planning", limit=5)
        report = refresh_sources(["ramp planning", "ramp design"], store=store, sources=[source])
        assert source.acquisitions == ["ramp planning", "ramp design"]
        assert report["totals"]["cached_queries"] == 1
        assert report["totals"]["nuevos"] == 1
        assert report["totals"]["duplicados"] == 1
        assert report["totals"]["cache_conflicts"] == 0
        persisted = store.get_document("warehouse-checklist")
        assert persisted["title"] == title
        assert persisted["provenance"]["retrieved_at"] == "2026-10-01T12:00:00Z"
    finally:
        store.close()


def test_restore_reserves_sqlite_writer_before_evidence_lookup(tmp_path, monkeypatch):
    path = tmp_path / "intelligence.sqlite3"
    store = IntelligenceStore(path)
    competitor = sqlite3.connect(path, timeout=0)
    original = store.find_document_identity
    observed = []

    def competing_writer(*args, **kwargs):
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                competitor.execute("BEGIN IMMEDIATE")
        finally:
            competitor.rollback()
        observed.append(True)
        return original(*args, **kwargs)

    try:
        monkeypatch.setattr(store, "find_document_identity", competing_writer)
        status = store.save_cached_document(
            {"doc_id": "stable", "source_id": "fixture_warehouse",
             "title": "Warehouse ramp checklist", "content_hash": "synthetic"},
            fallback_id="fallback",
        )
        assert observed and status == "nuevos"
        assert store.get_document("stable")["title"] == "Warehouse ramp checklist"
    finally:
        competitor.close()
        store.close()


def test_shadow_refresh_button_displays_ignored_cached_versions(tmp_path, monkeypatch):
    from pathlib import Path
    from time import monotonic

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    pytest.importorskip("PySide6.QtWidgets")
    from criba.intelligence import refresh
    from criba.intelligence.sources.transport import Transport
    from criba.ui.i18n import lang, t
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    title = "Warehouse ramp checklist v2"
    assert app is not None

    def no_network(*args, **kwargs):
        pytest.fail("The fixture must never use live transport")

    monkeypatch.setattr(Transport, "get", no_network)
    monkeypatch.setattr(
        refresh, "_build_profile",
        lambda _profile, **kwargs: [_WarehouseSource(kwargs["cache"], title)],
    )
    window = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    try:
        button = window.topcards.btn_act
        window.show()
        for query in ("ramp planning", "ramp design", "ramp planning"):
            window.problem = query
            assert button.isEnabled()
            button.click()
            assert not button.isEnabled()
            deadline = monotonic() + 5.0
            while not button.isEnabled() and monotonic() < deadline:
                QTest.qWait(15)
            assert button.isEnabled()
            assert window.sources_report["queries"] == [query]
        assert window.sources_report["totals"]["cache_conflicts"] == 1
        panel = window.topcards.sources_progress
        expected = ("1 cached versions not applied" if lang() == "en"
                    else "1 versiones de caché no aplicadas")
        assert expected in panel.counter.text()
        assert panel.label.text() == t("sources.cached")
        assert _snapshot(tmp_path / "intelligence.sqlite3")[0] == title
    finally:
        window.close()
        app.processEvents()
