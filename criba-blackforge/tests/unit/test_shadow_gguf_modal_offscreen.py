from pathlib import Path
import os
import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QScrollArea
from PySide6.QtCore import QTimer, Qt
from shadow_window import ShadowWindow

@pytest.mark.parametrize("route", ["header", "gguf-button"])
def test_real_gguf_file_selector_and_cancellation(qtbot,tmp_path,route):
    win=ShadowWindow(database=tmp_path/"test.sqlite")
    qtbot.addWidget(win)
    win.resize(1380,900)
    win.show()
    qtbot.waitUntil(win.isVisible)
    selector=win.interpreter_selector
    previous=selector.currentIndex()
    control=win.header.model_btn if route=="header" else win.topcards.gguf_button
    for scroller in win.findChildren(QScrollArea):
        if scroller.widget() is win.topcards:
            scroller.ensureWidgetVisible(control)
    seen=[]
    def dismiss():
        w=QApplication.activeModalWidget()
        if isinstance(w,QFileDialog):
            seen.append((w.windowTitle(),w.nameFilters()))
            w.reject()
        elif w is not None:
            seen.append(("wrong-dialog",w.windowTitle()))
            w.reject()
    QTimer.singleShot(100,dismiss)
    qtbot.mouseClick(control,Qt.MouseButton.LeftButton)
    assert len(seen)==1 and seen[0][0]!="wrong-dialog" and "*.gguf" in " ".join(seen[0][1])
    assert selector.currentIndex()==previous
    assert not Path(os.environ["CRIBA_MODEL_CONFIG"]).exists()

