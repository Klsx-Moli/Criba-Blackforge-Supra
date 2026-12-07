"""Model catalog recovery. The commands shown here are never executed by Shadow."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from .i18n import t

_COMMAND = {
    "hermes": "hermes proxy start",
    "opencode": "opencode serve --hostname 127.0.0.1 --port 4096",
}
_NAME = {
    "hermes": "Hermes", "opencode": "OpenCode", "openrouter": "OpenRouter", "ollama": "Ollama",
}


def close_source_help(parent: QWidget) -> None:
    dialog = getattr(parent, "_source_help_dialog", None)
    if dialog is not None:
        dialog.reject()


def open_source_help(
    parent: QWidget, source: str, reason: str, retry: Callable[[], None],
    full: Callable[[], None] | None = None,
) -> None:
    if source not in _NAME:
        return
    close_source_help(parent)
    dialog = QDialog(parent)
    dialog.setObjectName("shadowModelSourceHelp")
    parent._source_help_dialog = dialog
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowTitle(f"{_NAME[source]} · {t('model.help.title')}")
    dialog.resize(510, 210)
    layout = QVBoxLayout(dialog)
    label = QLabel(dialog)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    message = t(f"model.help.{reason}")
    if reason == "unavailable":
        message = t(f"model.help.start.{source}")
    elif reason == "free" and source != "hermes":
        message = t(f"model.help.free.{source}")
    note = t(f"model.help.note.{source}")
    label.setText(f"{message}\n\n{note}")
    layout.addWidget(label)
    command = _COMMAND.get(source) if reason == "unavailable" else None
    if command:
        field = QLineEdit(command, dialog)
        field.setObjectName("sourceHelpCommand")
        field.setAccessibleName(t("model.help.command"))
        field.setReadOnly(True)
        layout.addWidget(field)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    role = QDialogButtonBox.ButtonRole
    if command:
        copy = buttons.addButton(t("model.help.copy"), role.ActionRole)
        copy.setObjectName("sourceHelpCopy")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(command))

    def submit(action: Callable[[], None]) -> None:
        dialog.accept()
        action()

    if full is not None:
        all_button = buttons.addButton(t("model.help.full"), role.ActionRole)
        all_button.setObjectName("sourceHelpFull")
        all_button.clicked.connect(lambda: submit(full))
    retry_button = buttons.addButton(t("model.help.retry"), role.ActionRole)
    retry_button.setObjectName("sourceHelpRetry")
    retry_button.clicked.connect(lambda: submit(retry))

    def finished(_result: int) -> None:
        if getattr(parent, "_source_help_dialog", None) is dialog:
            parent._source_help_dialog = None

    dialog.finished.connect(finished)
    close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
    close_button.setText(t("model.help.close"))
    close_button.setFocus()
    dialog.show()
