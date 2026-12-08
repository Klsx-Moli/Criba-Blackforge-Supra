"""Test Shadow _ScoreSink handles None (absent score) correctly.

This test reproduces the bug where _ScoreSink.set_score(None) crashes with TypeError
because it tries to call float(None).
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from criba.ui.i18n import t as _t
from PySide6.QtWidgets import QLabel

from shadow_ui.shadow_context import _ScoreSink, _set_score_display


def test_score_sink_accepts_none_without_crash(qapp) -> None:
    """_ScoreSink.set_score(None) must not crash - absence is not a measurement."""
    label = QLabel()
    # Use the same callback pattern as the actual code (_set_score_display)
    sink = _ScoreSink(on_score=lambda v: _set_score_display(label, v))

    # This should not raise TypeError
    sink.set_score(None)

    # The label should show the localized "No evaluado" text
    assert label.text() == _t("shadow.no_evaluado")
    # Internal score should be None (absent)
    assert sink.score is None


def test_score_sink_accepts_zero_as_measurement(qapp) -> None:
    """_ScoreSink.set_score(0.0) must work - zero is a valid measurement."""
    label = QLabel()
    sink = _ScoreSink(on_score=lambda v: _set_score_display(label, v))

    sink.set_score(0.0)
    # Should show "0.0" (measured zero, not absence)
    assert label.text() == "0.0"
    assert sink.score == 0.0


def test_score_sink_accepts_valid_score(qapp) -> None:
    """_ScoreSink.set_score(0.5) must work normally."""
    label = QLabel()
    sink = _ScoreSink(on_score=lambda v: _set_score_display(label, v))

    sink.set_score(0.5)
    assert label.text() == "0.5"
    assert sink.score == 0.5
