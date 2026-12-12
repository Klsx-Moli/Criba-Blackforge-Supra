"""GUI/lifecycle tests without native dialogs, model inference, or external access."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")
from criba.model_config import (
    ModelProfile,
    default_model_settings,
    load_model_settings,
    save_model_settings,
)
from criba.ui import gguf_loader as loader
from criba.ui.model_settings_dialog import ModelSettingsDialog
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def host(app, monkeypatch, tmp_path):
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    for name in ("warning", "information"):
        monkeypatch.setattr(loader.QMessageBox, name, lambda *_: QMessageBox.StandardButton.Ok)
    w = QWidget()
    yield w
    w.close()


@pytest.fixture()
def model(tmp_path):
    path = tmp_path / "Mi modelo con Ñ.GGUF"
    path.write_bytes(b"GGUF" + b"\0" * 24)
    return path


def test_file_cancel_never_opens_engine_or_settings(host, monkeypatch, tmp_path):
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: ("", ""))
    monkeypatch.setattr(loader.QInputDialog, "getItem", lambda *args: pytest.fail("engine opened"))
    monkeypatch.setattr(loader, "open_model_settings", lambda *args: pytest.fail("settings opened"))
    assert not loader.open_gguf_loader(host)
    assert not (tmp_path / "models.json").exists()


@pytest.mark.parametrize(
    "filename,contents",
    [
        ("text.txt", b"GGUF" + b"\0" * 24),
        ("bad.gguf", b"NOPE" + b"\0" * 24),
        ("short.gguf", b"GGUF"),
    ],
)
def test_bad_files_go_no_further(host, monkeypatch, tmp_path, filename, contents):
    path = tmp_path / filename
    path.write_bytes(contents)
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    monkeypatch.setattr(loader.QInputDialog, "getItem", lambda *args: pytest.fail("engine opened"))
    assert not loader.open_gguf_loader(host)


def test_native_picker_then_engine_cancel_keeps_config(host, monkeypatch, model, tmp_path):
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: (str(model), ""))
    monkeypatch.setattr(loader.QInputDialog, "getItem", lambda *args: ("", False))
    monkeypatch.setattr(loader, "open_model_settings", lambda *args: pytest.fail("settings opened"))
    assert not loader.open_gguf_loader(host)
    assert not (tmp_path / "models.json").exists()


def test_llama_prefill_uses_original_path_and_never_imports(host, monkeypatch, model, tmp_path):
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: (str(model), ""))
    monkeypatch.setattr(
        loader.QInputDialog, "getItem", lambda *args: (loader.t("model.gguf.llama"), True)
    )
    monkeypatch.setattr(loader, "_import_dialog", lambda *args: pytest.fail("imported"))
    requested = []

    def editor(_host, *, draft):
        requested.append(draft)
        return False

    monkeypatch.setattr(loader, "open_model_settings", editor)
    assert not loader.open_gguf_loader(host)
    (draft,) = requested
    assert (draft.backend, draft.gguf_path, draft.auto_start) == ("llama_cpp", str(model), False)
    assert not (tmp_path / "models.json").exists()


def test_ollama_import_needs_explicit_confirmation(host, monkeypatch, model):
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: (str(model), ""))
    monkeypatch.setattr(
        loader.QInputDialog, "getItem", lambda *args: (loader.t("model.gguf.ollama"), True)
    )
    monkeypatch.setattr(loader.QMessageBox, "exec", lambda *args: QMessageBox.StandardButton.No)
    monkeypatch.setattr(loader, "_import_dialog", lambda *args: pytest.fail("imported"))
    assert not loader.open_gguf_loader(host)


def test_ollama_confirmed_then_profiles_use_imported_tag(host, monkeypatch, model):
    monkeypatch.setattr(loader.QFileDialog, "getOpenFileName", lambda *args: (str(model), ""))
    monkeypatch.setattr(
        loader.QInputDialog, "getItem", lambda *args: (loader.t("model.gguf.ollama"), True)
    )
    monkeypatch.setattr(loader.QMessageBox, "exec", lambda *args: QMessageBox.StandardButton.Yes)
    events = []

    def importer(_host, path, tag):
        assert path == model and tag.startswith("criba-local:import-")
        events.append(("copy", tag))
        return True, tag

    def editor(_host, *, draft):
        assert draft.backend == "ollama" and not draft.gguf_path and not draft.auto_start
        events.append(("edit", draft.model))
        return False

    monkeypatch.setattr(loader, "_import_dialog", importer)
    monkeypatch.setattr(loader, "open_model_settings", editor)
    assert not loader.open_gguf_loader(host)
    assert [action for action, _ in events] == ["copy", "edit"]
    assert events[0][1] == events[1][1] and model.is_file()


@pytest.mark.parametrize("activate", (False, True))
def test_saving_draft_preserves_old_active_unless_enabled(host, model, tmp_path, activate):
    dst = tmp_path / "models.json"
    old = default_model_settings()
    old.enabled = True
    save_model_settings(old, dst)
    old_id = load_model_settings(dst).active_profile_id
    draft = ModelProfile(name="draft", gguf_path=str(model), auto_start=False)
    dialog = ModelSettingsDialog(host)
    dialog.seed_local_draft(draft)
    assert dialog.gguf_edit.text() == str(model)
    assert "llama-server.exe" in dialog.draft_guide.text()
    assert "Guardar configuración" in dialog.draft_guide.text()
    assert not dialog.auto_start.isChecked()
    assert not dialog.use_model.isChecked()
    assert load_model_settings(dst).active_profile_id == old_id
    dialog.use_model.setChecked(activate)
    dialog._save()
    saved = load_model_settings(dst)
    assert saved.enabled and saved.active_profile_id == (draft.id if activate else old_id)
    assert any(p.id == draft.id for p in saved.profiles)


def test_import_progress_dialog_dispatches_work_and_gets_terminal_value(host, monkeypatch, model):
    from criba import ollama_gguf_import
    from PySide6.QtCore import QTimer

    called = []

    def fixture(path, tag, *, cancelled, progress):
        assert not cancelled()
        progress("verify", 0, path.stat().st_size)
        progress("create", 0, 0)
        called.append((path, tag))
        return tag

    monkeypatch.setattr(ollama_gguf_import, "import_gguf", fixture)
    execute = loader._ImportProgress.exec

    def bounded(dialog):
        guard = QTimer(dialog)
        guard.setSingleShot(True)
        guard.timeout.connect(lambda: dialog.done(-1))
        guard.start(4000)
        return execute(dialog)

    monkeypatch.setattr(loader._ImportProgress, "exec", bounded)
    assert loader._import_dialog(host, model, "fixture:local") == (True, "fixture:local")
    assert called == [(model, "fixture:local")]
