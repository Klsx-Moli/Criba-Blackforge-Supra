"""Rendering a fallback landscape must not reseed application randomness."""
from __future__ import annotations

import random
from pathlib import Path

import pytest


def test_missing_landscape_asset_renders_without_changing_random_state(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    import shadow_window

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(shadow_window, "ASSETS_DIR", tmp_path)
    assert not (tmp_path / "sidebar_landscape.png").exists()
    previous = random.getstate()
    try:
        # Simulate different parts of the process consuming randomness between
        # two renderings. Both renderings must be repeatable and side-effect free.
        random.seed(23)
        before_first = random.getstate()
        first = shadow_window._landscape_pixmap(263, 140).toImage()
        after_first = random.getstate()
        random.seed(47)
        before_second = random.getstate()
        second = shadow_window._landscape_pixmap(263, 140).toImage()
        after_second = random.getstate()
        assert not first.isNull() and first.size() == second.size()
        assert first == second
        assert before_first == after_first
        assert before_second == after_second
    finally:
        random.setstate(previous)
        app.processEvents()
