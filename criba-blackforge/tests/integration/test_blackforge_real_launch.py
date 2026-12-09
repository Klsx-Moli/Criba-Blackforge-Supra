"""B1 - Shadow starts the REAL BLACKFORGE child process on Windows.

The existing unit test replaces the launch spec with an inert script.  This
integration test uses the real development launch spec
(``python -m criba.blackforge_gui``), the real shared database argument and the
real environment prepared by ``ShadowActionContext``; the child is asked to
close itself through ``CRIBA_SMOKE_EXIT_MS`` so the circuit completes.

The packaged ``BLACKFORGE.exe`` sibling launch is exercised by the same
``app_bridge`` contract but requires a built bundle: PENDING, not claimed here.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")
pytestmark = pytest.mark.integration


def test_shadow_opens_real_blackforge_and_returns_cleanly(tmp_path, monkeypatch):
    from PySide6.QtCore import QProcess
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    # The child closes its own window after this delay; 0 would race the event
    # loop start, so leave enough time for the window to be constructed.
    monkeypatch.setenv("CRIBA_SMOKE_EXIT_MS", "3500")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    database = tmp_path / "shared.sqlite3"
    win = ShadowWindow(database=str(database))
    win.problem = "Contexto real para BLACKFORGE"
    win.show()

    def until(predicate, seconds=60):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(50)
        assert predicate()

    try:
        win.sidebar.buttons["navBlackforge"].click()
        child = win._ctx._bf_process
        assert child is not None, "the real launch spec did not start a process"
        assert child.program(), "QProcess must have a program"
        assert "-m" in child.arguments() and "criba.blackforge_gui" in child.arguments()
        assert any(
            str(arg).startswith("--database=") and str(database) in str(arg)
            for arg in child.arguments()
        ), child.arguments()
        until(
            lambda: child.state() == QProcess.ProcessState.Running
            or win._ctx._bf_process is None
        )
        until(lambda: win._ctx._bf_process is None, seconds=90)
        assert not win.errorBanner.isVisibleTo(win), win.errorBannerText.text()
        assert win.isVisible()
    finally:
        process = win._ctx._bf_process
        if process is not None:
            process.kill()
            process.waitForFinished(3000)
        win.close()
        app.processEvents()
