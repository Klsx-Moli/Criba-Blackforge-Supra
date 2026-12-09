from types import SimpleNamespace
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget
from criba.ui.supra_viewport import reveal_supra_viewport


class LateLayoutScroll(QScrollArea):
    def ensureWidgetVisible(self, widget, xmargin=50, ymargin=50):
        super().ensureWidgetVisible(widget, xmargin, ymargin)
        # Reproduce the position observed in the Windows restart receipt:
        # only the top 11 px of a 30 px status label are in the viewport.
        top = widget.mapTo(self.viewport(), QPoint(0, 0)).y()
        self.verticalScrollBar().setValue(
            self.verticalScrollBar().value() + top - self.viewport().height() + 11
        )


def test_restore_places_visible_status_inside_compact_scroll_area(qtbot):
    viewport = LateLayoutScroll()
    content = QWidget()
    layout = QVBoxLayout(content)
    filler = QLabel("above")
    filler.setFixedHeight(380)
    layout.addWidget(filler)
    status = QLabel("SUPRA previo: COMPLETED · NOT_VALIDATED")
    status.setFixedHeight(30)
    layout.addWidget(status)
    tail = QLabel("below")
    tail.setFixedHeight(300)
    layout.addWidget(tail)
    viewport.setWidgetResizable(True)
    viewport.setWidget(content)
    viewport.resize(270, 245)
    qtbot.addWidget(viewport)
    viewport.show()
    qtbot.waitUntil(viewport.isVisible)
    title = QLabel("SUPRA recuperado")
    summary = QLabel("Resultado previo mediante GET")
    win = SimpleNamespace(
        refs={"ideaTitle": title, "ideaSummary": summary},
        right_panel_scroll=viewport, right_panel=SimpleNamespace(supra_result_status=status),
    )
    pending = []
    reveal_supra_viewport(win, enqueue=pending.append)
    pending[0]()
    pos = status.mapTo(viewport.viewport(), status.rect().center())
    assert viewport.viewport().rect().contains(pos)
