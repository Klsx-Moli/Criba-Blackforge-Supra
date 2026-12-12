"""Presentation-only exercises; no server or model work."""
from pathlib import Path
import sys

from PySide6.QtCore import Qt

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shadow_ui"))

from criba.ui import actions, i18n
from shadow_window import ShadowWindow


def _window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "_refresh_interpreter_selector", lambda *_: None)
    win = ShadowWindow(database=str(tmp_path / "shadow.sqlite"))
    qtbot.addWidget(win)
    win.show()
    return win


def test_artifact_tabs_are_revealed_then_fold_without_removing_ranking(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, monkeypatch)
    panel = win.candidates
    tabs = panel.output_tabs
    assert [tabs.isTabVisible(i) for i in range(4)] == [True, False, False, False]
    for output in (panel.raw_output, panel.dossier_output, panel.supra_output):
        output.setPlainText("Artefacto sintético")
        panel.show_output_tab(output)
        assert tabs.isTabVisible(tabs.indexOf(output))
        assert tabs.currentWidget() is output
        assert output.isVisibleTo(win)
        assert panel.details_expanded
        assert all(tabs.isTabVisible(i) for i in range(4))
        qtbot.mouseClick(panel.mas_expandir_btn, Qt.MouseButton.LeftButton)
        assert tabs.currentWidget() is panel.interpretation_output
        assert not panel.details_expanded
        assert [tabs.isTabVisible(i) for i in range(4)] == [True, False, False, False]
        assert panel.tabs.isVisibleTo(win)
        assert panel.view.isVisibleTo(win)
        assert panel.tabs.geometry().bottom() < panel.view.geometry().top()


def test_batch_get_callback_reveals_its_tab_without_server(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, monkeypatch)
    token = object()
    sheet = {"dossier_batch_id": "batch-test", "run_id": "run-test", "query": "Pan"}
    win.problem = "Pan"
    win.invent_sheet = sheet
    win._supra_batch_recovery_token = token
    actions._on_supra_batch_get_done(
        win, {"batch_id": "batch-test", "status": "UNKNOWN"},
        token=token, sheet=sheet, batch_id="batch-test", run_id="run-test",
        problem="Pan", query="Pan",
    )
    panel = win.candidates
    assert panel.output_tabs.currentWidget() is panel.supra_output
    assert panel.output_tabs.isTabVisible(panel.output_tabs.indexOf(panel.supra_output))
    assert "UNKNOWN" in panel.supra_output.toPlainText()


def test_ranking_filter_keyboard_and_ver_todas_survive_collapsed_details(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, monkeypatch)
    panel = win.candidates
    panel.model.set_rows([
        {"titulo": "A", "estado": "candidata"},
        {"titulo": "B", "estado": "eval"},
        {"titulo": "C", "estado": "exploracion"},
        {"titulo": "D", "estado": "exploracion"},
    ])
    assert not panel.details_expanded
    panel.tabs.setFocus()
    for expected_index, expected_count in [(1, 3), (2, 1), (3, 2)]:
        qtbot.keyClick(panel.tabs, Qt.Key.Key_Right)
        assert panel.tabs.currentIndex() == expected_index
        assert panel.proxy.rowCount() == expected_count
    qtbot.mouseClick(panel.ver_todas, Qt.MouseButton.LeftButton)
    assert panel.tabs.currentIndex() == 0
    assert panel.proxy.rowCount() == 4


def test_changing_language_keeps_expand_state_and_current_result(qtbot, tmp_path, monkeypatch):
    win = _window(qtbot, tmp_path, monkeypatch)
    panel = win.candidates
    previous = i18n.lang()
    try:
        i18n.set_lang("es")
        panel.show_output_tab(panel.dossier_output)
        assert panel.mas_expandir_btn.text() == "Menos ▲"
        i18n.set_lang("en")
        assert panel.mas_expandir_btn.text() == "Less ▲"
        assert panel.output_tabs.tabText(1) == "Raw output"
        assert panel.raw_output.accessibleName() == "Raw output"
        assert panel.output_tabs.currentWidget() is panel.dossier_output
        assert panel.output_tabs.isTabVisible(2)
        qtbot.mouseClick(panel.mas_expandir_btn, Qt.MouseButton.LeftButton)
        assert panel.mas_expandir_btn.text() == "More ▼"
    finally:
        i18n.set_lang(previous)
