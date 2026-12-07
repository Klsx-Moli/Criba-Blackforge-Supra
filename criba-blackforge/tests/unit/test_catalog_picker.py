from criba.ui.catalog_picker import _CatalogPicker, filter_catalog_rows, pick_catalog_row
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QWidget

LONG_TITLE = "opencode/" + "qwen-very-long-model-identifier-" * 8 + "/q4"
ROWS = [
    (19, "Hermes · Straẞen-Test", "Disponible en el proxy local."),
    (0, LONG_TITLE, "Solo catálogo — no ejecuta\n<remote-model>"),
    (42, "Hermes · otro-modelo", "Sin ejecutar consultas."),
]


def test_catalog_filter_casefolds_and_matches_unordered_words_in_a_row():
    assert filter_catalog_rows(ROWS, "  PROXY   STRASSEN ") == [ROWS[0]]
    assert filter_catalog_rows(ROWS, "EJECUTA OPENCODE Q4") == [ROWS[1]]
    assert filter_catalog_rows(ROWS, "hermes") == [ROWS[0], ROWS[2]]
    assert filter_catalog_rows(ROWS, "opencode proxy") == []
    assert filter_catalog_rows(ROWS, "   ") == ROWS


def test_catalog_filter_and_details_do_not_accept_automatically(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = _CatalogPicker(parent, ROWS)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.width() <= 1093 and dialog.height() <= 614
    assert not dialog.select_button.isEnabled()

    qtbot.keyClicks(dialog.search, "opencode")
    qtbot.keyClick(dialog.search, Qt.Key.Key_Return)
    assert dialog.isVisible()
    assert dialog.results.count() == 1
    assert "1 de 3" in dialog.count.text()
    assert dialog.selected_id is None

    item = dialog.results.item(0)
    qtbot.mouseClick(
        dialog.results.viewport(),
        Qt.MouseButton.LeftButton,
        pos=dialog.results.visualItemRect(item).center(),
    )
    assert dialog.details.isReadOnly()
    assert dialog.details.toPlainText() == LONG_TITLE + "\n\n" + ROWS[1][2]
    assert "&lt;remote-model&gt;" in item.toolTip()
    assert dialog.selected_id is None
    assert dialog.select_button.isEnabled()

    qtbot.mouseClick(dialog.select_button, Qt.MouseButton.LeftButton)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_id == 0


def test_catalog_empty_state_and_escape_remain_non_mutating(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = _CatalogPicker(parent, ROWS)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.results.setCurrentRow(0)
    assert dialog.select_button.isEnabled()

    dialog.search.setText("not-a-model")
    assert dialog.results.count() == 0
    assert dialog.count.text() == "Sin resultados."
    assert dialog.details.toPlainText() == ""
    assert not dialog.select_button.isEnabled()

    qtbot.keyClick(dialog.search, Qt.Key.Key_Escape)
    assert not dialog.isVisible()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog.selected_id is None


def test_catalog_picker_public_modal_selects_original_index_and_cancel(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)

    def choose():
        dialog = QApplication.activeModalWidget()
        dialog.search.setText("opencode")
        dialog.results.setCurrentRow(0)
        qtbot.mouseClick(dialog.select_button, Qt.MouseButton.LeftButton)

    QTimer.singleShot(0, choose)
    assert pick_catalog_row(parent, ROWS) == 0

    def cancel():
        dialog = QApplication.activeModalWidget()
        assert dialog.count.text() == "El catálogo está vacío."
        qtbot.mouseClick(dialog.cancel_button, Qt.MouseButton.LeftButton)

    QTimer.singleShot(0, cancel)
    assert pick_catalog_row(parent, []) is None


def test_catalog_double_click_confirms_row_without_using_display_order(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = _CatalogPicker(parent, ROWS)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.search.setText("otro-modelo")
    item = dialog.results.item(0)
    position = dialog.results.visualItemRect(item).center()
    qtbot.mouseClick(dialog.results.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert dialog.selected_id is None
    qtbot.mouseDClick(dialog.results.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_id == 42
