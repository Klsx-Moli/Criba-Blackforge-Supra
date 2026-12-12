"""Both visible entry points are GGUF actions; cancel preserves the interpreter."""
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea

from criba.ui import gguf_loader, i18n


def test_generation_clearly_separates_local_file_from_interpreter(qtbot, monkeypatch, tmp_path):
    from shadow_window import ShadowWindow

    original_lang = i18n.lang()
    i18n.set_lang("es")
    win = ShadowWindow(database=tmp_path / "shadow.sqlite")
    qtbot.addWidget(win)
    win.show()
    try:
        selector = win.interpreter_selector
        assert selector.currentText() == "Sin modelo seleccionado"
        assert selector.currentData() is None
        button = win.topcards.gguf_button
        assert button.text() == "GGUF…"
        assert button.accessibleName() == "Cargar archivo GGUF"
        assert button.toolTip()
        desired = selector.findData("local_llama")
        selector.setCurrentIndex(desired)
        requests = []
        def stop_in_picker(parent, title, start, file_filter):
            requests.append((parent, title, start, file_filter))
            return "", ""
        monkeypatch.setattr(gguf_loader.QFileDialog, "getOpenFileName", stop_in_picker)
        for ancestor in win.findChildren(QScrollArea):
            if ancestor.widget() is win.topcards:
                ancestor.ensureWidgetVisible(button)
        for control in (button, win.header.model_btn):
            qtbot.mouseClick(control, Qt.MouseButton.LeftButton)
            assert selector.currentIndex() == desired
        assert len(requests) == 2
        assert all(r[0] is win and r[1] == "Seleccionar modelo GGUF" and "*.gguf" in r[3]
                   for r in requests)
        assert not Path(os.environ["CRIBA_MODEL_CONFIG"]).exists()
        i18n.set_lang("en")
        assert selector.itemText(0) == "No model selected"
        assert button.accessibleName() == "Load GGUF file"
        assert selector.currentIndex() == desired
    finally:
        i18n.set_lang(original_lang)
        win.close()
