"""BLACKFORGE controls retain the Qt API while rendering a custom icon."""

import pytest
from PySide6.QtGui import QIcon

from criba.ui.blackforge_window import ForgeNavButton, LineIcon, ModeCard


@pytest.mark.parametrize(
    ("button_type", "args"),
    [
        (ForgeNavButton, ("home", "Navigation")),
        (ModeCard, ("quick", "home", "Quick", "One mode")),
    ],
)
def test_custom_line_icon_does_not_shadow_native_button_icon(qtbot, button_type, args):
    button = button_type(*args)
    qtbot.addWidget(button)
    custom_icon = button.findChild(LineIcon)
    assert custom_icon is not None
    assert isinstance(button.icon(), QIcon)
    button.click()
    assert button.isChecked()
    button.click()
    assert not button.isChecked()
