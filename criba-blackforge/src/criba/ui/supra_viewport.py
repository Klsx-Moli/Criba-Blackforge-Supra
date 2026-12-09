"""Reveal an accepted SUPRA result after its final presentation update.

No network, persistence, authorization or scientific status decisions here.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


def select_supra_tab(candidates: Any) -> None:
    """Expand Shadow's secondary tabs before selecting the SUPRA result."""
    toggle = getattr(candidates, "_toggle_details", None)
    if callable(toggle) and getattr(candidates, "details_expanded", None) is False:
        toggle()
    candidates.output_tabs.setCurrentWidget(candidates.supra_output)


def _ensure_label_readable(scroll: Any, label: Any) -> None:
    scroll.ensureWidgetVisible(label, 8, 8)
    viewport_fn = getattr(scroll, "viewport", None)
    if not callable(viewport_fn):
        return
    viewport = viewport_fn()
    rect = viewport.rect()
    if rect.isEmpty():
        return
    # In a narrow window Qt may scroll to the label's focus rectangle,
    # leaving only a sliver of its wrapped receipt text visible. Verify
    # against the actual viewport and reveal the label itself if clipped.
    label_rect = label.rect()
    top = label.mapTo(viewport, label_rect.topLeft()).y()
    bottom = label.mapTo(viewport, label_rect.bottomLeft()).y()
    if label_rect.height() > rect.height():
        center = (top + bottom) // 2
        if rect.top() <= center <= rect.bottom():
            return
        shift = center - rect.center().y()
    elif top < rect.top():
        shift = top - rect.top()
    elif bottom > rect.bottom():
        shift = bottom - rect.bottom()
    else:
        return
    bar = scroll.verticalScrollBar()
    bar.setValue(bar.value() + shift)


def reveal_supra_viewport(
    win: Any, *, enqueue: Callable[[Callable[[], None]], None] | None = None,
) -> None:
    """Scroll only the accepted presentation, once more after Qt settles.

    Call AFTER all report text, tabs and chips have been updated. The queued
    pass cannot reveal a different session, selection, request or widget.
    A synchronous pass also handles windows with no pending layout events.
    No nested processEvents(), polling, worker, or indefinite retry.
    """
    refs = win.refs
    title = refs["ideaTitle"]
    summary = refs["ideaSummary"]
    center = getattr(win, "candidates_scroll", None)
    side = getattr(win, "right_panel_scroll", None)
    status = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    targets = [(scroll, label) for scroll, label in ((center, title), (side, status))
               if scroll is not None and label is not None]
    if not targets:
        return
    sheet = getattr(win, "invent_sheet", None)
    packet = getattr(win, "packet", None)
    problem = getattr(win, "problem", None)
    run_id = sheet.get("run_id") if isinstance(sheet, dict) else None
    candidates = getattr(win, "candidates", None)
    index = getattr(candidates, "interpretation_index", None)
    tokens = tuple(getattr(win, name, None) for name in (
        "_supra_vertical_token", "_supra_restore_token", "_supra_batch_recovery_token",
    ))
    title_text, summary_text = title.text(), summary.text()
    status_text = status.text() if status is not None else None
    marker = object()
    win._supra_viewport_marker = marker

    def current() -> bool:
        return (
            getattr(win, "_supra_viewport_marker", None) is marker
            and getattr(win, "invent_sheet", None) is sheet
            and getattr(win, "packet", None) is packet
            and getattr(win, "problem", None) == problem
            and (not isinstance(sheet, dict) or sheet.get("run_id") == run_id)
            and getattr(win, "candidates", None) is candidates
            and getattr(candidates, "interpretation_index", None) == index
            and all(getattr(win, name, None) is token for name, token in zip((
                "_supra_vertical_token", "_supra_restore_token", "_supra_batch_recovery_token",
            ), tokens))
            and win.refs.get("ideaTitle") is title
            and win.refs.get("ideaSummary") is summary
            and title.text() == title_text
            and summary.text() == summary_text
            and getattr(win, "candidates_scroll", None) is center
            and getattr(win, "right_panel_scroll", None) is side
            and getattr(getattr(win, "right_panel", None), "supra_result_status", None) is status
            and (status is None or status.text() == status_text)
        )

    def reveal() -> None:
        try:
            if not current():
                return
            for scroll, label in targets:
                root = scroll.widget()
                if root is None or not root.isAncestorOf(label) or not label.isVisibleTo(root):
                    continue
                layout = root.layout()
                if layout is not None:
                    layout.activate()
                if not current():
                    return
                _ensure_label_readable(scroll, label)
        except RuntimeError:
            # Qt may destroy the window between scheduling and delivery.
            return

    reveal()
    if enqueue is None:
        from PySide6.QtCore import QTimer

        # A queued geometry update can land after the immediate zero-timer.
        QTimer.singleShot(35, reveal)
    else:
        enqueue(reveal)
