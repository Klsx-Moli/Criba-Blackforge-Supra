"""Interpreter selector starts in a neutral selection without choosing a model."""
from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "shadow_ui"))

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_interpreter_selector_starts_without_model(qapp) -> None:
    from criba.interprete.seleccion import BACKEND_LOCAL
    from shadow_window import ShadowWindow

    win = ShadowWindow()
    selector = win.topcards.interpreter_selector
    # No una cuota gratuita caducada ni un modelo remoto por defecto.
    assert selector.currentIndex() == 0
    assert selector.currentData() is None
    assert selector.itemText(0) == "Sin modelo seleccionado"
    assert [selector.itemData(i) for i in range(1, 7)] == [
        "source:hermes-free", "source:hermes", "source:opencode",
        "source:opencode-free", "source:openrouter", "source:ollama"
    ]
    local_index = next(
        i for i in range(selector.count()) if selector.itemData(i) == BACKEND_LOCAL
    )
    assert "GGUF" in selector.itemText(local_index)
