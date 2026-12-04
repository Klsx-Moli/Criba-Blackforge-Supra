"""Generate ideas uses the CRIBA operators; Invent uses the model-controlled flow."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from criba.ui import actions
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def test_generate_button_runs_real_operators_without_dispatching_invent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    shadow_path = str(Path(__file__).resolve().parents[2] / "shadow_ui")
    monkeypatch.syspath_prepend(shadow_path)
    ShadowWindow = import_module("shadow_window").ShadowWindow
    app = QApplication.instance() or QApplication([])
    calls: list[str] = []
    monkeypatch.setattr(actions, "on_inventar", lambda win: calls.append(win.problem))

    # Real deterministic generation, but never access a configured provider.
    def disable_semantic(packet: dict[str, Any]) -> None:
        packet["semantic_generation"]["status"] = "disabled"

    monkeypatch.setattr(actions, "_enhance_packet_async", disable_semantic)
    win = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    loop = QEventLoop()
    timer = QTimer()
    timer.timeout.connect(lambda: loop.quit() if win.packet is not None else None)
    try:
        win.show()
        app.processEvents()
        problem = "Reducir el desperdicio de agua en un huerto pequeño"
        win.header.problem_input.setText(problem)
        win.header.problem_input.returnPressed.emit()
        assert win.problem == problem
        assert win.topcards.interpreter_selector.currentData() is None
        assert win.topcards.btn_gen.isEnabled()
        QTest.mouseClick(win.topcards.btn_gen, Qt.MouseButton.LeftButton)
        assert not calls, "Generate ideas dispatched the Invent route"
        timer.start(20)
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        assert win.packet is not None and win.packet["innovation"]["ideas"]
        assert win.invent_sheet is None
        assert win.topcards.btn_inv.isEnabled()
        QTest.mouseClick(win.topcards.btn_inv, Qt.MouseButton.LeftButton)
        assert calls == [problem]
    finally:
        timer.stop()
        win.close()
        app.processEvents()
