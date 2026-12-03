"""Creation authority must precede inference, including same-ID races.

Real manager and filesystem, synthetic provider and stopped workflow; no model calls.
"""

from __future__ import annotations

import json
import multiprocessing as mp
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from supra_agentic import runner as runner_module
from supra_agentic.runner import TaskmasterRunner
from supra_agentic.state import DuplicateProjectError, ProjectStateManager


def _runner(monkeypatch, manager, generate):
    monkeypatch.setattr(runner_module, "state_manager", manager)
    runner = TaskmasterRunner.__new__(TaskmasterRunner)
    runner.agent = SimpleNamespace(provider_name="fixture")
    monkeypatch.setattr(runner, "generate", generate)

    def stop(**_kwargs):
        raise RuntimeError("synthetic stop before deterministic stages")

    monkeypatch.setattr(runner_module, "decompose_objective", stop)
    return runner


@pytest.mark.parametrize("project_id", ["same", None])
def test_reservation_is_on_disk_before_inference(tmp_path, monkeypatch, project_id):
    manager = ProjectStateManager(tmp_path)
    observed = []

    def generate(_prompt):
        records = list(tmp_path.glob("*.json"))
        observed.extend(json.loads(p.read_text(encoding="utf-8")) for p in records)
        return SimpleNamespace(model="fixture", text="fixture", tool_calls=[])

    runner = _runner(monkeypatch, manager, generate)
    result = runner.run_golden_path("fixture objective", project_id=project_id, use_model=True)
    assert len(observed) == 1
    assert observed[0]["project_id"] == result.project_id
    assert observed[0]["stage"] == "RECEIVED"
    assert result.stage.value == "FAILED"


def test_duplicate_does_not_generate_or_change_original(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("original", "same")
    before = (tmp_path / "same.json").read_bytes()
    calls = []
    runner = _runner(monkeypatch, manager, lambda prompt: calls.append(prompt))
    with pytest.raises(DuplicateProjectError):
        runner.run_golden_path("other objective", "same", use_model=True)
    assert not calls
    assert (tmp_path / "same.json").read_bytes() == before


def test_persistence_failure_does_not_generate(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    calls = []
    runner = _runner(monkeypatch, manager, lambda prompt: calls.append(prompt))

    def fail(_pid):
        raise OSError("injected disk failure")

    monkeypatch.setattr(manager, "_persist_project", fail)
    with pytest.raises(OSError, match="disk failure"):
        runner.run_golden_path("fixture objective", "same", use_model=True)
    assert not calls
    assert not manager._projects
    assert not (tmp_path / "same.json").exists()


def test_concurrent_runner_only_one_inference(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    entered, release = Event(), Event()
    calls = []

    def generate(prompt):
        calls.append(prompt)
        if prompt == "first objective":
            entered.set()
            assert release.wait(10)
        return SimpleNamespace(model="fixture", text="fixture", tool_calls=[])

    runner = _runner(monkeypatch, manager, generate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runner.run_golden_path, "first objective", "same", use_model=True)
        try:
            assert entered.wait(10)
            second = pool.submit(runner.run_golden_path, "second objective", "same", use_model=True)
            with pytest.raises(DuplicateProjectError):
                second.result(timeout=10)
        finally:
            release.set()
        first.result(timeout=10)
    assert calls == ["first objective"]
    assert json.loads((tmp_path / "same.json").read_text())["objective"] == "first objective"


def _process_create(directory, owner, entered, release, attempting, output):
    manager = ProjectStateManager(Path(directory))
    persist = manager._persist_project
    if owner == "first":

        def paused(pid):
            entered.set()
            if not release.wait(15):
                raise RuntimeError("fixture timeout")
            persist(pid)

        manager._persist_project = paused
    attempting.set()
    try:
        manager.create_project(owner, "same")
        output.put((owner, "created"))
    except DuplicateProjectError:
        output.put((owner, "duplicate"))
    except Exception as exc:
        output.put((owner, type(exc).__name__))


def test_independent_processes_cannot_both_publish_same_id(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPRA_STORAGE_DIR", str(tmp_path))
    ctx = mp.get_context("spawn")
    entered, release = ctx.Event(), ctx.Event()
    first_attempt, second_attempt = ctx.Event(), ctx.Event()
    output = ctx.Queue()
    first = ctx.Process(
        target=_process_create,
        args=(
            str(tmp_path),
            "first",
            entered,
            release,
            first_attempt,
            output,
        ),
    )
    second = ctx.Process(
        target=_process_create,
        args=(
            str(tmp_path),
            "second",
            entered,
            release,
            second_attempt,
            output,
        ),
    )
    first.start()
    try:
        assert entered.wait(15)
        second.start()
        assert second_attempt.wait(15)
        # Let the competitor attempt creation while publication is paused.
        # The lock, not the short timeout, determines the final winner.
        second.join(timeout=0.5)
        release.set()
        first.join(timeout=15)
        second.join(timeout=15)
        assert not first.is_alive() and not second.is_alive()
        assert first.exitcode == second.exitcode == 0
        outcomes = {output.get(timeout=5), output.get(timeout=5)}
        assert outcomes == {("first", "created"), ("second", "duplicate")}
        assert json.loads((tmp_path / "same.json").read_text())["objective"] == "first"
    finally:
        release.set()
        for process in (first, second):
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
        output.close()
        output.join_thread()


@pytest.mark.parametrize("bad_id", ["../other", "", "x" * 65])
def test_invalid_identity_never_reaches_provider(tmp_path, monkeypatch, bad_id):
    manager = ProjectStateManager(tmp_path)
    calls = []

    def generate(prompt):
        calls.append(prompt)
        return SimpleNamespace(model="fixture", text="fixture", tool_calls=[])

    runner = _runner(monkeypatch, manager, generate)
    with pytest.raises(ValueError):
        runner.run_golden_path("fixture objective", bad_id, use_model=True)
    assert not calls
    assert not list(tmp_path.glob("*.json"))


def test_crash_during_inference_retains_reservation(tmp_path, monkeypatch):
    class SimulatedCrash(BaseException):
        pass

    manager = ProjectStateManager(tmp_path)

    def crash(_prompt):
        raise SimulatedCrash()

    runner = _runner(monkeypatch, manager, crash)
    with pytest.raises(SimulatedCrash):
        runner.run_golden_path("original objective", "same", use_model=True)
    path = tmp_path / "same.json"
    assert json.loads(path.read_text())["stage"] == "RECEIVED"
    before = path.read_bytes()
    restarted = ProjectStateManager(tmp_path)
    calls = []
    retry = _runner(monkeypatch, restarted, lambda prompt: calls.append(prompt))
    with pytest.raises(DuplicateProjectError):
        retry.run_golden_path("original objective", "same", use_model=True)
    assert not calls
    assert path.read_bytes() == before


def test_unexpected_provider_error_records_failed_not_ghost(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)

    def generate(_prompt):
        raise RuntimeError("unexpected synthetic provider failure")

    runner = _runner(monkeypatch, manager, generate)
    result = runner.run_golden_path("fixture objective", "same", use_model=True)
    assert result.stage.value == "FAILED"
    assert json.loads((tmp_path / "same.json").read_text())["stage"] == "FAILED"


def test_no_model_mode_reserves_without_provider_call(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    calls = []
    runner = _runner(monkeypatch, manager, lambda prompt: calls.append(prompt))
    result = runner.run_golden_path("fixture objective", "same", use_model=False)
    assert not calls
    assert result.stage.value == "FAILED"
    assert (tmp_path / "same.json").is_file()


def test_missing_artifact_symlink_is_not_creation_authority(tmp_path):
    path = tmp_path / "same.json"
    try:
        path.symlink_to(tmp_path / "absent.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable on this host")
    manager = ProjectStateManager(tmp_path)
    with pytest.raises(DuplicateProjectError):
        manager.create_project("new objective", "same")
    assert path.is_symlink()
    assert not (tmp_path / "absent.json").exists()
