"""Model selection never equates an advertised alias with loaded weights."""
from dataclasses import replace

import pytest
from criba import model_runtime
from criba.model_config import ModelProfile
from criba.model_runtime import ModelRuntimeError


def test_preexisting_runtime_reports_alias_without_attesting_selected_file(
    tmp_path, monkeypatch,
):
    profile = ModelProfile(gguf_path=str(tmp_path / "chosen.gguf"))
    monkeypatch.setattr(
        model_runtime, "_runtime_status", lambda *_a, **_kw: {"data": [{"id": profile.model}]},
    )

    assert "GGUF no verificado" in model_runtime.test_model_profile(profile, start=False)


@pytest.mark.parametrize("new_profile_id", [False, True])
def test_live_managed_server_does_not_reuse_same_alias_for_changed_gguf(
    tmp_path, monkeypatch, new_profile_id,
):
    original = tmp_path / "first.gguf"
    replacement = tmp_path / "second.gguf"
    binary = tmp_path / "llama-server.exe"
    for file in (original, replacement, binary):
        file.touch()
    profile = ModelProfile(gguf_path=str(original), server_path=str(binary))
    changed = replace(
        profile,
        id="different-profile" if new_profile_id else profile.id,
        endpoint="http://localhost:8080",
        gguf_path=str(replacement),
    )
    commands = []
    calls = []

    class Running:
        def poll(self):
            return None

    def fake_launch(command, **_kwargs):
        commands.append(command)
        return Running()

    def status(*_args, **_kwargs):
        calls.append(True)
        if not commands:
            raise ModelRuntimeError("not listening")
        return {"data": [{"id": profile.model}]}

    monkeypatch.setattr(model_runtime, "_STARTED_SERVERS", {})
    monkeypatch.setattr(model_runtime.subprocess, "Popen", fake_launch)
    monkeypatch.setattr(model_runtime, "_runtime_status", status)

    model_runtime.ensure_profile_available(profile)
    model_runtime.ensure_profile_available(profile, start=False)
    assert len(commands) == 1
    assert commands[0][commands[0].index("-m") + 1] == str(original.resolve())

    before = len(calls)
    with pytest.raises(ModelRuntimeError, match="otro archivo GGUF"):
        model_runtime.ensure_profile_available(changed, start=False)
    assert len(calls) == before
    assert len(commands) == 1


def test_exited_process_does_not_bind_a_now_external_runtime(tmp_path, monkeypatch):
    class Exited:
        def poll(self):
            return 0

    launched = tmp_path / "past.gguf"
    active = ModelProfile(gguf_path=str(tmp_path / "current.gguf"))
    entries = {8080: model_runtime._StartedServer(Exited(), launched)}
    monkeypatch.setattr(model_runtime, "_STARTED_SERVERS", entries)
    monkeypatch.setattr(
        model_runtime, "_runtime_status", lambda *_a, **_kw: {"data": [{"id": active.model}]},
    )

    assert "GGUF no verificado" in model_runtime.test_model_profile(active, start=False)
    assert not entries


def test_ollama_does_not_label_models_as_gguf(monkeypatch):
    profile = ModelProfile(backend="ollama", model="qwen")
    monkeypatch.setattr(
        model_runtime, "_runtime_status", lambda *_a, **_kw: {"models": [{"name": "qwen:latest"}]},
    )
    assert model_runtime.test_model_profile(profile, start=False) == (
        "Ollama conectado · qwen (1 disponible/s)"
    )


def test_concurrent_local_starts_cannot_share_port_for_different_files(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, local

    binary = tmp_path / "llama-server.exe"
    binary.touch()
    profiles = []
    for name in ("first", "second"):
        path = tmp_path / f"{name}.gguf"
        path.touch()
        profiles.append(ModelProfile(gguf_path=str(path), server_path=str(binary)))
    barrier = Barrier(2, timeout=5)
    per_thread = local()
    commands = []

    class Running:
        def poll(self):
            return None

    def fake_launch(command, **_kwargs):
        commands.append(command)
        return Running()

    def status(profile, **_kwargs):
        if not getattr(per_thread, "already_probed", False):
            per_thread.already_probed = True
            barrier.wait()
            raise ModelRuntimeError("not listening")
        return {"data": [{"id": profile.model}]}

    def start(profile):
        try:
            model_runtime.ensure_profile_available(profile)
        except ModelRuntimeError as exc:
            assert "otro archivo GGUF" in str(exc)
            return "conflict"
        return "started"

    monkeypatch.setattr(model_runtime, "_STARTED_SERVERS", {})
    monkeypatch.setattr(model_runtime.subprocess, "Popen", fake_launch)
    monkeypatch.setattr(model_runtime, "_runtime_status", status)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(start, profiles)) == ["conflict", "started"]
    assert len(commands) == 1
