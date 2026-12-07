"""Real Shadow navigation and QProcess, with an inert stand-in executable."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest


def test_shadow_distinguishes_child_failure_and_clean_retry(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from criba.ui import app_bridge
    from PySide6.QtCore import QProcess
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    win = ShadowWindow(database=str(tmp_path / "criba.sqlite3"))
    win.problem = "Mantener el problema sintético después de volver"
    button = win.sidebar.buttons["navBlackforge"]

    def until(predicate):
        deadline = time.monotonic() + 6
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(20)
        assert predicate()

    observed = []

    def run_child(code):
        marker = tmp_path / f"complete-{len(observed)}"
        script = (
            "from pathlib import Path; import sys,time\n"
            "deadline = time.monotonic()+7\n"
            "while not Path(sys.argv[1]).exists() and time.monotonic()<deadline:\n"
            "    time.sleep(0.02)\n"
            "sys.exit(int(sys.argv[2]) if Path(sys.argv[1]).exists() else 99)\n"
        )
        launch = app_bridge.BlackforgeLaunchSpec(
            program=sys.executable, arguments=("-c", script, str(marker), str(code)),
        )
        monkeypatch.setattr(app_bridge, "resolve_blackforge_launch", lambda: launch)
        assert button.isVisibleTo(win) and button.isEnabled()
        button.click()
        child = win._ctx._bf_process
        assert child is not None
        child.finished.connect(lambda number, status: observed.append((number, status)))
        try:
            until(lambda: child.state() == QProcess.ProcessState.Running)
            assert win.isVisible(), "Started is not proof of child-window readiness"
            button.click()
            assert win._ctx._bf_process is child
            assert win.isVisible(), "A repeated click must not hide Shadow"
        finally:
            marker.touch()
        until(lambda: win.isVisible() and win._ctx._bf_process is None)
        assert observed[-1] == (code, QProcess.ExitStatus.NormalExit)
        assert win.problem == "Mantener el problema sintético después de volver"

    win.show()
    try:
        run_child(17)
        assert win.errorBanner.isVisibleTo(win)
        assert "BLACKFORGE" in win.errorBannerText.text()
        assert "17" in win.errorBannerText.text()
        run_child(0)
        assert not win.errorBanner.isVisibleTo(win)
        from criba.ui.actions import show_error
        show_error(win, "Fuentes", "Error de prueba ajeno a BLACKFORGE")
        run_child(0)
        assert win.errorBanner.isVisibleTo(win)
        assert "Fuentes" in win.errorBannerText.text()
    finally:
        process = win._ctx._bf_process
        if process is not None:
            process.kill()
            process.waitForFinished(2500)
        win.close()
        app.processEvents()


def test_blackforge_card_is_a_keyboard_button_not_a_mouse_only_frame(qtbot, tmp_path, monkeypatch):
    from criba.ui import actions
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    contacted = []
    monkeypatch.setattr(actions, "on_blackforge", lambda window: contacted.append(window))
    win = ShadowWindow(database=str(tmp_path / "keyboard.sqlite3"))
    qtbot.addWidget(win)
    win.show()
    card = win.sidebar.bf_card
    assert isinstance(card, QPushButton)
    assert card.accessibleName() == "BLACKFORGE"
    card.setFocus()
    qtbot.keyClick(card, Qt.Key.Key_Space)
    assert contacted == [win]
