"""Profile removal is explicit, staged, and reversible until Save."""
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

import pytest

from criba.model_config import (
    ModelProfile,
    default_model_settings,
    load_model_settings,
    save_model_settings,
)
from criba.ui.model_settings_dialog import ModelSettingsDialog


@pytest.mark.parametrize("confirm, save", [(False, False), (True, False), (True, True)])
def test_remove_profile_control_requires_confirmation(qtbot, tmp_path, monkeypatch, confirm, save):
    target = tmp_path / "models.json"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    settings = default_model_settings()
    profiles = [ModelProfile(name="<b>Original ñ</b>"), ModelProfile(name="Conservar")]
    settings.profiles = profiles
    settings.active_profile_id = profiles[0].id
    save_model_settings(settings, target)
    before = target.read_bytes()

    dialog = ModelSettingsDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    remove = next(button for button in dialog.findChildren(QPushButton) if button.text() == "Eliminar")
    seen = []

    def dismiss():
        modal = QApplication.activeModalWidget()
        if not isinstance(modal, QMessageBox):
            return
        seen.append((modal.text(), modal.textFormat(), modal.standardButton(modal.defaultButton())))
        choice = QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No
        qtbot.mouseClick(modal.button(choice), Qt.MouseButton.LeftButton)

    QTimer.singleShot(0, dismiss)
    qtbot.mouseClick(remove, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert len(seen) == 1, "Eliminar actuó sin pedir confirmación"
    message, fmt, default = seen[0]
    assert profiles[0].name in message
    assert fmt == Qt.TextFormat.PlainText
    assert default == QMessageBox.StandardButton.No
    assert dialog.profile_list.count() == (1 if confirm else 2)
    assert target.read_bytes() == before
    if save:
        qtbot.mouseClick(dialog.findChild(QPushButton, "primaryModelButton"), Qt.MouseButton.LeftButton)
        persisted = load_model_settings(target)
        assert [p.id for p in persisted.profiles] == [profiles[1].id]
    else:
        dialog.reject()
        assert target.read_bytes() == before
