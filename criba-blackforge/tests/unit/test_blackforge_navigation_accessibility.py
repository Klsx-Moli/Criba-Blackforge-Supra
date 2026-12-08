"""BLACKFORGE sidebar controls must expose their visible labels to assistive tools."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")


def test_blackforge_sidebar_buttons_expose_distinct_accessible_names(qtbot):
    from criba.ui.blackforge_window import BlackforgeWindow, ForgeNavButton

    buttons = [ForgeNavButton(kind, label) for kind, label in BlackforgeWindow.NAVIGATION]
    for button in buttons:
        qtbot.addWidget(button)
    expected = [label for _, label in BlackforgeWindow.NAVIGATION]
    assert [button.accessibleName() for button in buttons] == expected
    assert len(set(expected)) == len(expected)
    # Keep visual style and existing object selectors unaffected.
    assert {button.objectName() for button in buttons} == {"bfNavButton"}
