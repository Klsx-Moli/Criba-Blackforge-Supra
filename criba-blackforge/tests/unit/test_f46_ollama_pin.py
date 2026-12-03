"""F46 regression for Ollama identity preflight (no live provider)."""
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from test_phase29_shadow_source_selector import app as app, win as win  # noqa: E402
from criba.model_config import (  # noqa: E402
    ModelProfile, default_model_settings, save_model_settings,
)
from criba.ui import actions  # noqa: E402


class ReachedMutators(Exception):
    pass


def _configure(win, model="qwen:original", endpoint="http://127.0.0.1:11434",
               backend="ollama"):
    settings = default_model_settings()
    profile = ModelProfile(backend=backend, model=model, endpoint=endpoint,
                           auto_start=False)
    settings.profiles.append(profile)
    settings.active_profile_id = profile.id
    settings.enabled = True
    save_model_settings(settings)
    selector = win.interpreter_selector
    selector.addItem("Ollama regression fixture", "local_llama")
    index = selector.count() - 1
    selector.setItemData(index, ("ollama", "qwen:original"), Qt.ItemDataRole.UserRole + 2)
    selector.setCurrentIndex(index)
    win.problem = "local fixture"
    return settings


def _stop_at_boundary(monkeypatch):
    def stop(_win):
        raise ReachedMutators()
    monkeypatch.setattr(actions, "_cancelar_protocolo_pendiente", stop)
    monkeypatch.setattr(actions, "_run_inventar", lambda *a, **kw:
                        pytest.fail("no live inference"))


def test_unchanged_ollama_pin_reaches_pre_dispatch_boundary(win, monkeypatch):
    _configure(win)
    _stop_at_boundary(monkeypatch)
    with pytest.raises(ReachedMutators):
        actions.on_inventar(win)


@pytest.mark.parametrize("mutation", ["model", "backend", "endpoint", "malformed_pin"])
def test_ollama_pin_drift_stops_before_mutation(win, monkeypatch, mutation):
    opts = {}
    if mutation == "model":
        opts["model"] = "qwen:replacement"
    elif mutation == "backend":
        opts["backend"] = "llama_cpp"
    elif mutation == "endpoint":
        opts["endpoint"] = "http://127.0.0.1:11435"
    _configure(win, **opts)
    if mutation == "malformed_pin":
        selector = win.interpreter_selector
        selector.setItemData(selector.currentIndex(), ("ollama",), Qt.ItemDataRole.UserRole + 2)
    _stop_at_boundary(monkeypatch)
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _w, title, text: errors.append(title))
    actions.on_inventar(win)
    assert errors == ["Ollama · perfil cambiado"]


def test_pin_check_uses_the_same_bytes_as_the_queued_snapshot(win, monkeypatch):
    settings = _configure(win)
    # Install the mutation exactly after the snapshot read. The queued worker
    # must still be bound to the original bytes, never the newly changed file.
    real_snapshot = actions._local_run_state_snapshot
    first = True
    def change_after_capture():
        nonlocal first
        snapshot = real_snapshot()
        if first:
            first = False
            settings.active_profile().model = "qwen:replacement"
            save_model_settings(settings)
        return snapshot
    monkeypatch.setattr(actions, "_local_run_state_snapshot", change_after_capture)
    queued = []
    monkeypatch.setattr(actions, "_start_worker",
                        lambda _w, worker, operation="": queued.append(worker))
    monkeypatch.setattr(actions, "_run_inventar", lambda *a, **kw:
                        pytest.fail("drift must not reach inference"))
    actions.on_inventar(win)
    assert len(queued) == 1
    with pytest.raises(RuntimeError, match="LOCAL_CONFIG_CHANGED_BEFORE_DISPATCH"):
        queued[0].fn()
