"""Verify the real Qt modal without a model, backend or native desktop."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from criba.ui.dialogs import ask_problem  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QPushButton,
    QTextEdit,
    QWidget,
)


def _interact(qtbot, drive) -> str | None:
    win = QWidget()
    win.t = SimpleNamespace(spacing=lambda n: n)
    qtbot.addWidget(win)
    failures: list[BaseException] = []

    def drive_modal() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, QDialog)
            # Run after the platform has processed the modal's focus activation.
            QApplication.processEvents()
            drive(dialog)
        except BaseException as exc:
            failures.append(exc)
        finally:
            # A broken keyboard route must fail the test, not hang the nested event loop.
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, drive_modal)
    result = ask_problem(win)
    if failures:
        raise failures[0]
    return result


def test_blank_click_stays_open_then_accepts_corrected_input(qtbot) -> None:
    def drive(dialog: QDialog) -> None:
        editor = dialog.findChild(QTextEdit, "problemEditor")
        error = dialog.findChild(QLabel, "problemInputError")
        submit = dialog.findChild(QPushButton, "primary")
        assert editor is not None and error is not None and submit is not None
        assert QApplication.focusWidget() is editor
        assert not error.isVisible()
        editor.setPlainText(" \n\t   ")
        qtbot.mouseClick(submit, Qt.MouseButton.LeftButton)
        assert dialog.isVisible()
        assert error.isVisible() and "problema" in error.text()
        assert QApplication.focusWidget() is editor
        editor.setPlainText("   Reducir el desperdicio de pan.   ")
        assert not error.isVisible()
        qtbot.mouseClick(submit, Qt.MouseButton.LeftButton)
        assert not dialog.isVisible()

    assert _interact(qtbot, drive) == "Reducir el desperdicio de pan."


@pytest.mark.parametrize("enter_key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_plain_enter_inserts_newline_ctrl_enter_accepts(qtbot, enter_key) -> None:
    def drive(dialog: QDialog) -> None:
        editor = dialog.findChild(QTextEdit, "problemEditor")
        assert editor is not None
        qtbot.keyClicks(editor, "Reducir sobrantes")
        qtbot.keyClick(editor, Qt.Key.Key_Return)
        assert dialog.isVisible()
        qtbot.keyClicks(editor, "Sin nuevas compras")
        assert editor.toPlainText() == "Reducir sobrantes\nSin nuevas compras"
        qtbot.keyClick(editor, enter_key, Qt.KeyboardModifier.ControlModifier)
        assert not dialog.isVisible()

    assert _interact(qtbot, drive) == "Reducir sobrantes\nSin nuevas compras"


def test_keyboard_blank_submit_and_tab_navigation(qtbot) -> None:
    def drive(dialog: QDialog) -> None:
        editor = dialog.findChild(QTextEdit, "problemEditor")
        error = dialog.findChild(QLabel, "problemInputError")
        assert editor is not None and error is not None
        qtbot.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        assert dialog.isVisible() and error.isVisible()
        qtbot.keyClick(editor, Qt.Key.Key_Tab)
        assert isinstance(QApplication.focusWidget(), QPushButton)
        assert editor.toPlainText() == ""
        qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
        assert not dialog.isVisible()

    assert _interact(qtbot, drive) is None


@pytest.mark.parametrize("method", ["button", "escape", "close"])
def test_rejection_discards_draft(qtbot, method: str) -> None:
    def drive(dialog: QDialog) -> None:
        editor = dialog.findChild(QTextEdit, "problemEditor")
        cancel = dialog.findChild(QPushButton, "ghost")
        assert editor is not None and cancel is not None
        editor.setPlainText("Borrador no confirmado")
        if method == "button":
            qtbot.mouseClick(cancel, Qt.MouseButton.LeftButton)
        elif method == "escape":
            qtbot.keyClick(editor, Qt.Key.Key_Escape)
        else:
            dialog.close()
        assert not dialog.isVisible()

    assert _interact(qtbot, drive) is None
