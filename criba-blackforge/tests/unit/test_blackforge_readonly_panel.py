"""Defensive UI-only checks; no backend request, execution or real target."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6", reason="Qt is required for the BLACKFORGE panel")

from criba.ui import blackforge_window as panel
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.setattr(panel.BlackforgeWindow, "_refresh_model_panel", lambda self: None)
    monkeypatch.setattr(
        panel,
        "bf_records",
        lambda: [{"title": "Entrada local", "selection_weight": 1}],
    )
    widget = panel.BlackforgeWindow(database=tmp_path / "temp.sqlite")
    widget.show()
    app.processEvents()
    yield widget
    widget.close()


@pytest.mark.parametrize("value", [None, "", "sin_clasificar", False])
def test_unknown_risk_is_not_called_low_or_medium(value):
    assert panel._risk_text(value) == "No evaluado"


@pytest.mark.parametrize("value", [None, "", False, float("nan"), float("inf")])
def test_absent_or_invalid_catalog_index_is_not_a_score(value):
    assert panel._novelty_text(value) == "Sin dato"
    assert panel._novelty_text(0) != "Sin dato"


def test_catalogue_and_verification_claim_only_what_the_panel_knows(window):
    assert window.ideas_title_label.text() == "CATÁLOGO · VISTA PREVIA"
    model = window.ideas_model
    assert model.index(0, 3).data() == "No evaluado"
    assert model.index(0, 4).data() == "Sin dato"
    assert window.ideas_table.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert "no acredita autorización ni ejecución" in window.verification_notice.text()
    statuses = {w.text() for w in window.verification_panel.findChildren(QLabel)}
    assert "Sin comprobar" in statuses
    assert statuses.isdisjoint({"Activo", "Registrados", "Completa", "Disponibles"})


def test_read_only_navigation_has_an_actual_focus_target(window):
    assert not window.nav_buttons["workbench"].isEnabled()
    window._select_navigation("verify")
    assert window.verification_notice.hasFocus()
    window._select_navigation("home")
    assert window.ideas_table.hasFocus()


def test_catalog_failure_is_visible_without_an_affirmative_status(window):
    window.snapshot = {"records": 0, "families": 0, "top": []}
    window._catalog_unavailable = True
    window._populate_catalog_rows()
    assert window.status_subtitle.text() == "Catálogo local no disponible"
    assert window.ideas_model.rowCount() == 0
    assert "No se pudo leer" in window.idea_detail_label.text()
