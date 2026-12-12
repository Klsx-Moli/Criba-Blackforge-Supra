"""F35: shared GGUF/Ollama dialog cannot overwrite edits made after open.

Qt is offscreen; no external inference and no user configuration is touched.
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from criba.model_config import (  # noqa: E402
    ModelProfile,
    default_model_settings,
    save_model_settings,
)
from criba.ui.model_settings_dialog import (  # noqa: E402
    ModelSettingsDialog,
    _read_shared_settings_snapshot,
)
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_two_open_model_dialogs_cannot_silently_lose_first_save(
    app, tmp_path, monkeypatch,
):
    target = tmp_path / "models.json"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    # Both editors start from the same absent file, and have distinct
    # in-memory random default profile IDs. The second must not overwrite.
    first = ModelSettingsDialog()
    second = ModelSettingsDialog()
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda _dialog, title, message: warnings.append((title, message)),
    )
    try:
        first.name_edit.setText("first saved")
        first._save()
        assert first.result() == first.DialogCode.Accepted
        saved = target.read_bytes()

        second.name_edit.setText("second stale")
        second._save()
        assert target.read_bytes() == saved
        assert second.result() != second.DialogCode.Accepted
        assert warnings and "cambios externos" in warnings[-1][0]
    finally:
        first.close()
        second.close()
        app.processEvents()


@pytest.mark.parametrize(
    "corrupt",
    [
        b"{broken",
        b'{"future_version":2,"enabled":true,"profiles":[]}',
        b"x" * 1_048_577,
    ],
    ids=["invalid-json", "unknown-schema", "over-size-limit"],
)
def test_model_dialog_never_overwrites_untrusted_existing_config(
    app, tmp_path, monkeypatch, corrupt,
):
    target = tmp_path / "models.json"
    target.write_bytes(corrupt)
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    dialog = ModelSettingsDialog()
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda _d, title, msg: warnings.append((title, msg)),
    )
    try:
        dialog._save()
        assert dialog.result() != dialog.DialogCode.Accepted
        assert warnings and "cambios externos" in warnings[-1][0]
        assert target.read_bytes() == corrupt
    finally:
        dialog.close()
        app.processEvents()


def test_model_dialog_detects_existing_config_changed_during_edit(
    app, tmp_path, monkeypatch,
):
    target = tmp_path / "models.json"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    settings = default_model_settings()
    save_model_settings(settings, target)
    dialog = ModelSettingsDialog()
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda _d, title, msg: warnings.append((title, msg)),
    )
    try:
        other = default_model_settings()
        other.profiles = [ModelProfile(name="other editor", model="other")]
        other.active_profile_id = other.profiles[0].id
        other.enabled = True
        save_model_settings(other, target)
        external_bytes = target.read_bytes()

        dialog.name_edit.setText("stale editor")
        dialog._save()
        assert target.read_bytes() == external_bytes
        assert dialog.result() != dialog.DialogCode.Accepted
        assert warnings
    finally:
        dialog.close()
        app.processEvents()


def test_model_dialog_detects_config_path_changed_while_open(
    app, tmp_path, monkeypatch,
):
    original = tmp_path / "original.json"
    replacement = tmp_path / "replacement.json"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(original))
    dialog = ModelSettingsDialog()
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda _d, title, msg: warnings.append((title, msg)),
    )
    try:
        monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(replacement))
        dialog._save()
        assert not original.exists()
        assert not replacement.exists()
        assert dialog.result() != dialog.DialogCode.Accepted
        assert warnings
    finally:
        dialog.close()
        app.processEvents()


def test_model_dialog_snapshot_rejects_oversized_file(tmp_path, monkeypatch):
    target = tmp_path / "models.json"
    target.write_bytes(b"x" * 1_048_577)
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    observed_path, _data, writable = _read_shared_settings_snapshot()
    assert observed_path == target
    assert writable is False


def test_dialog_edits_captured_bytes_not_a_second_disk_read(
    app, tmp_path, monkeypatch,
):
    """A disk mutation after snapshot must not silently change the editor."""
    import criba.ui.model_settings_dialog as dialog_module

    target = tmp_path / "models.json"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    first = default_model_settings()
    first.profiles[0].name = "first-snapshot"
    first.profiles[0].model = "fixture-A"
    save_model_settings(first, target)
    captured_bytes = target.read_bytes()
    assert dialog_module._read_shared_settings_snapshot()[2] is True

    # The real file changes just AFTER the read-only snapshot is captured.
    # Previously, ModelSettingsDialog then re-opened the path and edited B.
    real_reader = dialog_module._read_shared_settings_snapshot

    def snapshot_then_replace():
        captured = real_reader()
        changed = default_model_settings()
        changed.profiles[0].name = "second-file"
        changed.profiles[0].model = "fixture-B"
        save_model_settings(changed, target)
        return captured

    monkeypatch.setattr(
        dialog_module, "_read_shared_settings_snapshot", snapshot_then_replace,
    )
    dialog = ModelSettingsDialog()
    try:
        assert dialog.settings.active_profile().name == "first-snapshot"
        assert dialog.settings.active_profile().model == "fixture-A"
        # No client of this editor may save after the concurrent change.
        monkeypatch.setattr(dialog_module, "_read_shared_settings_snapshot", real_reader)
        warnings = []
        monkeypatch.setattr(
            QMessageBox, "warning",
            lambda _d, title, msg: warnings.append((title, msg)),
        )
        dialog._save()
        assert dialog.result() != dialog.DialogCode.Accepted
        assert warnings
        assert target.read_bytes() != captured_bytes
    finally:
        dialog.close()
        app.processEvents()


def test_model_test_button_displays_alias_not_loaded_gguf(app, tmp_path, monkeypatch):
    from time import monotonic, sleep

    from criba import model_runtime

    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.setattr(
        model_runtime, "_runtime_status",
        lambda *_a, **_kw: {"data": [{"id": "criba-local"}]},
    )
    dialog = ModelSettingsDialog()
    try:
        dialog.test_button.click()
        deadline = monotonic() + 4
        while not dialog.test_button.isEnabled() and monotonic() < deadline:
            app.processEvents()
            sleep(0.01)
        assert dialog.test_button.isEnabled()
        assert "solo alias comprobado; GGUF no verificado" in dialog.status_label.text()
    finally:
        dialog.close()
        app.processEvents()



def test_model_dialog_displays_path_disagreement_without_disclosing_paths(
    app, tmp_path, monkeypatch,
):
    from criba import model_runtime
    from PySide6.QtTest import QTest

    target = tmp_path / "synthetic-models.json"
    selected = tmp_path / "chosen.gguf"
    reported = tmp_path / "other.gguf"
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    calls = []

    def fixture(url, *, timeout=2.0):
        calls.append(url)
        if url.endswith("/v1/models"):
            return {"data": [{"id": "fixture-local"}]}
        assert url == "http://127.0.0.1:8080/props"
        return {"model_path": str(reported)}

    monkeypatch.setattr(model_runtime, "_http_json", fixture)
    dlg = ModelSettingsDialog()
    try:
        dlg.backend_combo.setCurrentIndex(dlg.backend_combo.findData("llama_cpp"))
        dlg.gguf_edit.setText(str(selected))
        dlg.model_edit.setText("fixture-local")
        dlg.endpoint_edit.setText("http://127.0.0.1:8080")
        dlg.test_button.click()
        for _ in range(100):
            if dlg.test_button.isEnabled() and "GGUF no verificado" in dlg.status_label.text():
                break
            QTest.qWait(20)
        result = dlg.status_label.text()
        assert "ruta distinta" in result and "GGUF no verificado" in result
        assert str(selected) not in result and str(reported) not in result
        assert calls == ["http://127.0.0.1:8080/v1/models", "http://127.0.0.1:8080/props"]
        assert not target.exists()
    finally:
        dlg.close()
        app.processEvents()


def test_probe_result_does_not_claim_success_for_edited_profile(app, tmp_path, monkeypatch):
    from criba.ui import model_settings_dialog as msd

    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    queued = []
    monkeypatch.setattr(msd, "_start_worker", lambda _dialog, worker: queued.append(worker))
    dialog = ModelSettingsDialog()
    try:
        dialog.model_edit.setText("profile-a")
        dialog.test_button.click()
        assert queued and not dialog.test_button.isEnabled()
        dialog.model_edit.setText("profile-b")
        queued[-1].signals.done.emit("profile-a passed")
        assert dialog.test_button.isEnabled()
        assert "perfil cambió" in dialog.status_label.text()
        assert "passed" not in dialog.status_label.text()
    finally:
        dialog.close()
        app.processEvents()
