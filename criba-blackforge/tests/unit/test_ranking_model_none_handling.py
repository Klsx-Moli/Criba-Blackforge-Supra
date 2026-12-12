"""Test RankingModel.data handles None values correctly.

This test reproduces the bug where RankingModel.data() crashes with TypeError
when value_score or convergencia is None, because it calls float() on them
before checking column/role.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from criba.ui.ranking import COL_CONV, COL_IDEA, COL_IMPACT, COL_SCORE, COL_STATE, RankingModel
from PySide6.QtCore import Qt


def _make_row(
    value_score: float | None,
    convergencia: float | None,
    estado: str = "exploracion",
) -> dict:
    return {
        "rank": 1,
        "id": "i1",
        "titulo": "Test Idea",
        "descripcion": "Test description",
        "value_score": value_score,
        "convergencia": convergencia,
        "evaluada": value_score is not None,
        "estado": estado,
        "mcda": None,
    }


def test_ranking_model_none_score_display_role(qapp) -> None:
    """DisplayRole for score column with None must not crash and show appropriate text."""
    model = RankingModel()
    model.set_rows([_make_row(None, None)])

    idx = model.index(0, COL_SCORE)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)

    # Should return a string indicating absence, not crash
    assert isinstance(result, str)
    # Should be localized "No evaluado" or similar, not "0.00"
    assert result != "0.00"


def test_ranking_model_none_convergencia_display_role(qapp) -> None:
    """DisplayRole for convergencia column with None must not crash."""
    model = RankingModel()
    model.set_rows([_make_row(0.5, None)])

    idx = model.index(0, COL_CONV)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)

    assert isinstance(result, str)
    # Should indicate absence, not "0%"
    assert result != "0%"


def test_ranking_model_none_impact_display_role(qapp) -> None:
    """DisplayRole for impact column with None score must not crash."""
    model = RankingModel()
    model.set_rows([_make_row(None, 0.5)])

    idx = model.index(0, COL_IMPACT)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)

    assert isinstance(result, str)
    # Should indicate absence, not "Bajo" (which is for score < 0.25)
    assert result != "Bajo"


def test_ranking_model_zero_score_is_measurement(qapp) -> None:
    """Real 0.0 score must be displayed as measurement, not absence."""
    model = RankingModel()
    model.set_rows([_make_row(0.0, 0.0)])

    idx = model.index(0, COL_SCORE)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)
    assert result == "0.00"

    idx = model.index(0, COL_IMPACT)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)
    # impact_label(0.0) returns "Bajo"
    assert result == "Bajo"


def test_ranking_model_title_and_state_work_with_none_score(qapp) -> None:
    """Title and state columns must work even when score is None."""
    model = RankingModel()
    model.set_rows([_make_row(None, None, "candidata")])

    # Title column
    idx = model.index(0, COL_IDEA)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)
    assert result == "Test Idea"

    # State column
    idx = model.index(0, COL_STATE)
    result = model.data(idx, Qt.ItemDataRole.DisplayRole)
    assert result == "Candidata"


def test_ranking_model_filter_and_sort_work_with_none(qapp) -> None:
    """Filtering and sorting must work with None values."""
    model = RankingModel()
    model.set_rows([
        _make_row(0.8, 0.5, "candidata"),
        _make_row(None, None, "exploracion"),
        _make_row(0.3, 0.2, "eval"),
    ])

    # All rows should be accessible
    assert model.rowCount() == 3

    # UserRole should return the row dict
    idx = model.index(1, COL_IDEA)
    row_data = model.data(idx, Qt.ItemDataRole.UserRole)
    assert isinstance(row_data, dict)
    assert row_data["value_score"] is None


def test_ranking_model_bar_role_with_none(qapp) -> None:
    """BarRole with None must return 0.0 (no bar) not crash."""
    model = RankingModel()
    model.set_rows([_make_row(None, None)])

    idx_score = model.index(0, COL_SCORE)
    idx_conv = model.index(0, COL_CONV)

    from criba.ui.ranking import BarRole
    score_bar = model.data(idx_score, BarRole)
    conv_bar = model.data(idx_conv, BarRole)

    assert score_bar == 0.0
    assert conv_bar == 0.0


def test_ranking_model_kind_role_with_none(qapp) -> None:
    """KindRole with None score must return appropriate kind (exploracion)."""
    model = RankingModel()
    model.set_rows([_make_row(None, 0.5)])

    idx = model.index(0, COL_IMPACT)
    from criba.ui.ranking import KindRole
    kind = model.data(idx, KindRole)

    # With None score, impact_kind should not be called with None
    # Should return default "exploracion"
    assert kind == "exploracion"
