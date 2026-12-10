"""Native Qt geometry gate on real ShadowWindow; no remote provider or EXE."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "shadow_ui"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from criba.dossier_workflow import SCHEMA  # noqa: E402
from criba.ui import actions  # noqa: E402
from shadow_window import ShadowWindow  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("resolution", [(1366, 768), (1920, 1080)])
@pytest.mark.parametrize("mode", ["vertical", "restore"])
def test_accepted_result_reveals_real_shadow_viewports(
    qapp, qtbot, tmp_path, monkeypatch, resolution, mode
):
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    # Catalog discovery is unrelated to geometry and must not use a provider.
    monkeypatch.setattr(actions, "_refresh_interpreter_selector", lambda *_args: None)
    win = ShadowWindow(database=str(tmp_path / "viewport.sqlite3"))
    try:
        win.resize(*resolution)
        win.show()
        for _ in range(3):
            qapp.processEvents()
        win.candidates_scroll.verticalScrollBar().setValue(0)
        win.right_panel_scroll.verticalScrollBar().setValue(0)
        project_id = "astram2a1b2c3d4e5"
        report = {
            "workflow_schema": SCHEMA,
            "project_id": project_id,
            "endpoint": "http://fixture.invalid",
            "local_dossier_status": "LOCAL_DOSSIER_MISSING",
            "dossier": None,
            "read": {
                "status": "blocked", "stage": "BLOCKED",
                "workflow_status": "BLOCKED", "completion_status": "BLOCKED",
                "verification_status": "FAIL", "scientific_status": "NOT_VALIDATED",
                "secure_sandbox_status": "NOT_RUN",
                "criba_planning_receipt_status": "PRESERVED_NOT_EXECUTED",
                "criba_mechanism_execution_status": "NOT_EXECUTED",
                "status_source": "PERSISTED_STATE",
                "persisted_artifact_status": "VERIFIED_FROM_ARTIFACT",
                "persisted_artifact_error_kind": None,
                "receipt": {"receipt_scope": "PLANNED_DISCRIMINANT_PROTOCOL_ONLY"},
            },
        }
        if mode == "vertical":
            actions._on_supra_vertical_done(win, report)
            assert win.refs["ideaTitle"].text() == f"SUPRA {project_id}"
        else:
            actions._on_supra_restore_done(win, report)
            assert win.refs["ideaTitle"].text() == f"SUPRA recuperado · {project_id}"
        # Geometry can settle across multiple event turns. Wait for the
        # promised result, not a fixed number of processEvents calls or sleep.
        def both_results_are_readable():
            for scroll, label in (
                (win.candidates_scroll, win.refs["ideaTitle"]),
                (win.right_panel_scroll, win.right_panel.supra_result_status),
            ):
                viewport = scroll.viewport()
                point = label.mapTo(viewport, label.rect().center())
                assert label.isVisibleTo(win), (mode, resolution, label.text())
                assert viewport.rect().contains(point), (
                    mode, resolution, point, viewport.rect(), scroll.verticalScrollBar().value()
                )

        qtbot.waitUntil(both_results_are_readable, timeout=1000)
        tabs = win.candidates.output_tabs
        output = win.candidates.supra_output
        assert tabs.isTabVisible(tabs.indexOf(output))
        assert tabs.currentWidget() is output
        assert output.isVisibleTo(win)
        assert project_id in output.toPlainText()
    finally:
        win.close()
        qapp.processEvents()


def test_compact_125_percent_preserves_result_space_and_scrollable_controls(
    qapp, tmp_path, monkeypatch
):
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QGuiApplication

    class Screen:
        def availableGeometry(self):
            return QRect(0, 0, 1093, 614)

    monkeypatch.setattr(QGuiApplication, "primaryScreen", lambda: Screen())
    # QApplication remains offscreen; this explicitly exercises the product's
    # compact desktop branch with logical pixels and no real desktop dependency.
    monkeypatch.setenv("QT_QPA_PLATFORM", "compact-fixture")
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    win = ShadowWindow(database=str(tmp_path / "compact.sqlite3"))
    try:
        win.show()
        qapp.processEvents()
        assert win.topcards_scroll.widget() is win.topcards
        assert win.candidates_scroll.viewport().height() >= 195
        assert win.topcards_scroll.verticalScrollBar().maximum() > 0
        combo = win.interpreter_selector
        combo.setFocus()
        win.topcards_scroll.ensureWidgetVisible(combo)
        qapp.processEvents()
        point = combo.mapTo(win.topcards_scroll.viewport(), combo.rect().center())
        assert win.topcards_scroll.viewport().rect().contains(point)
    finally:
        win.close()
