"""A read-only picker over the model rows already loaded by the dialog."""

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from .i18n import t

CatalogRow = tuple[int, str, str]
_ROW_ID = Qt.ItemDataRole.UserRole
_ROW_DETAILS = Qt.ItemDataRole.UserRole + 1


def filter_catalog_rows(rows: list[CatalogRow], query: str) -> list[CatalogRow]:
    """Match every word anywhere in each row; preserve the input ordering."""
    words = query.casefold().split()
    if not words:
        return list(rows)
    matches = []
    for row in rows:
        haystack = f"{row[1]}\n{row[2]}".casefold()
        if all(word in haystack for word in words):
            matches.append(row)
    return matches


class _CatalogPicker(QDialog):
    def __init__(self, parent: QWidget, rows: list[CatalogRow]) -> None:
        super().__init__(parent)
        self._rows = list(rows)
        self.selected_id: int | None = None
        self.setWindowTitle(t("model.search"))
        self.resize(680, 440)
        layout = QVBoxLayout(self)

        search_label = QLabel(t("model.search.label"))
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(t("model.search.input"))
        search_label.setBuddy(self.search)
        layout.addWidget(search_label)
        layout.addWidget(self.search)

        self.count = QLabel()
        layout.addWidget(self.count)

        self.results = QListWidget()
        self.results.setAccessibleName(t("model.search.results"))
        self.results.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setUniformItemSizes(True)
        layout.addWidget(self.results, 3)

        details_label = QLabel(t("model.search.details"))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText(t("model.search.copy"))
        self.details.setMinimumHeight(64)
        details_label.setBuddy(self.details)
        layout.addWidget(details_label)
        layout.addWidget(self.details, 1)

        note = QLabel(t("model.search.note"))
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox()
        self.select_button = buttons.addButton(
            t("model.search.select"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.cancel_button = buttons.addButton(
            t("model.search.cancel"), QDialogButtonBox.ButtonRole.RejectRole
        )
        for button in (self.select_button, self.cancel_button):
            button.setAutoDefault(False)
            button.setDefault(False)
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.search.textChanged.connect(self._refresh)
        self.results.currentItemChanged.connect(self._show_details)
        self.results.itemDoubleClicked.connect(self._confirm_item)
        self._refresh("")
        self.search.setFocus()

    def _refresh(self, query: str) -> None:
        current = self.results.currentItem()
        previous_id = current.data(_ROW_ID) if current is not None else None
        self.results.clear()
        hits = filter_catalog_rows(self._rows, query)
        previous_match = None
        for row_id, title, description in hits:
            item = QListWidgetItem(title)
            details = f"{title}\n\n{description}" if description else title
            item.setData(_ROW_ID, row_id)
            item.setData(_ROW_DETAILS, details)
            # Tooltips use HTML for wrapping, but model metadata is untrusted text.
            item.setToolTip(f'<div style="white-space:pre-wrap">{escape(details)}</div>')
            self.results.addItem(item)
            if row_id == previous_id:
                previous_match = item
        self.results.setCurrentItem(previous_match)
        self._show_details(previous_match)
        if hits:
            self.count.setText(
                t("model.search.count").format(shown=len(hits), total=len(self._rows))
            )
        else:
            self.count.setText(t("model.search.none") if self._rows else t("model.search.empty"))

    def _show_details(self, item: QListWidgetItem | None, _previous=None) -> None:
        self.select_button.setEnabled(item is not None)
        self.details.setPlainText(item.data(_ROW_DETAILS) if item is not None else "")

    def _confirm(self) -> None:
        item = self.results.currentItem()
        if item is not None:
            self._confirm_item(item)

    def _confirm_item(self, item: QListWidgetItem) -> None:
        self.selected_id = item.data(_ROW_ID)
        self.accept()


def pick_catalog_row(parent: QWidget, rows: list[CatalogRow]) -> int | None:
    """Return the original combo index when chosen, or None on cancellation."""
    dialog = _CatalogPicker(parent, rows)
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.selected_id
        return None
    finally:
        dialog.deleteLater()
