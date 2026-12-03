"""Durable CAS: exercise real local files and cooperating independent managers.

These are synthetic workflow checks, not scientific/OS-isolation certification.
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
from pathlib import Path
from typing import Any

import pytest
from supra_agentic import state as state_module
from supra_agentic import tools
from supra_agentic.models import (
    StrategyCandidate,
    StructuredDecomposition,
    VerificationReport,
)
from supra_agentic.state import (
    ProjectStateLoadError,
    ProjectStateManager,
    StaleProjectSnapshotError,
)

PID = "project"


def _candidate(text: str = "rollback") -> StrategyCandidate:
    return StrategyCandidate(
        candidate_id="same-id",
        pathway_name="fixture",
        paradigm_type="CONSERVATIVE",
        hypothesis=text,
        action_plan=[text],
        divergence_score=0.5,
        feasibility_score=0.5,
    )


def _decomposition() -> StructuredDecomposition:
    return StructuredDecomposition(
        domain="fixture", core_objective="objective", invariants=["rollback"]
    )


def _seed(
    directory: Path, monkeypatch: pytest.MonkeyPatch, *, complete: bool = True
) -> ProjectStateManager:
    manager = ProjectStateManager(directory)
    manager.create_project("objective", PID)
    manager.update_decomposition(PID, _decomposition())
    manager.add_candidates(PID, [_candidate()])
    monkeypatch.setattr(tools, "state_manager", manager)
    if complete:
        assert tools.verify_solution(PID)["report"]["verdict"] == "PASS"
        tools.restricted_python_executor(PID, fuzz_iterations=1)
        tools.record_checkpoint(PID, "title", "summary")
        assert manager.get_project(PID).stage.value == "COMPLETED"
    return manager


def _replace_revision(directory: Path) -> bytes:
    other = ProjectStateManager(directory)
    other.add_candidates(PID, [_candidate("different new revision")])
    return (directory / f"{PID}.json").read_bytes()


@pytest.mark.parametrize(
    "transition",
    [
        "decompose",
        "candidates",
        "candidate-token",
        "verification",
        "verification-replay",
        "attempt",
        "execution-replay",
        "complete",
        "block",
        "fail",
        "snapshot",
        "private-persist",
    ],
)
def test_stale_manager_cannot_mutate_or_replay(tmp_path, monkeypatch, transition):
    stale = _seed(tmp_path, monkeypatch)
    p = stale.get_project(PID)
    original = p.model_dump_json()
    _, token = stale.get_project_snapshot(PID)
    report = p.verification.model_copy(deep=True)
    execution = p.restricted_execution_results[-1].model_copy(deep=True)
    delivery = dict(p.final_output)
    durable = _replace_revision(tmp_path)
    operations = {
        "decompose": lambda: stale.update_decomposition(PID, _decomposition()),
        "candidates": lambda: stale.add_candidates(PID, [_candidate("obsolete")]),
        "candidate-token": lambda: stale.add_candidates(
            PID, [_candidate("obsolete")], expected_snapshot=token
        ),
        "verification": lambda: stale.record_verification(
            PID, VerificationReport(candidate_id="same-id", verdict="FAIL")
        ),
        "verification-replay": lambda: stale.record_verification(PID, report),
        "attempt": lambda: stale.issue_restricted_execution_attempt(PID),
        "execution-replay": lambda: stale.record_restricted_execution(PID, execution),
        "complete": lambda: stale.complete_project(PID, delivery, expected_snapshot=token),
        "block": lambda: stale.block_project(PID, "obsolete"),
        "fail": lambda: stale.fail_project(PID, "obsolete"),
        "snapshot": lambda: stale.get_project_snapshot(PID),
        "private-persist": lambda: stale._persist_project(PID),
    }
    with pytest.raises(StaleProjectSnapshotError):
        operations[transition]()
    assert (tmp_path / f"{PID}.json").read_bytes() == durable
    assert p.model_dump_json() == original
    assert (
        ProjectStateManager(tmp_path).get_project(PID).selected_candidate.hypothesis
        == "different new revision"
    )


def test_race_after_transition_computation_rolls_back_alias_and_preserves_winner(
    tmp_path, monkeypatch
):
    manager = _seed(tmp_path, monkeypatch)
    alias = manager.get_project(PID)
    before = alias.model_dump_json()
    persist = manager._persist_project
    winner = []

    def interleaved(pid):
        winner.append(_replace_revision(tmp_path))
        persist(pid)

    monkeypatch.setattr(manager, "_persist_project", interleaved)
    with pytest.raises(StaleProjectSnapshotError):
        manager.block_project(PID, "stale computation")
    assert alias.model_dump_json() == before
    assert manager.get_project(PID).model_dump_json() == before
    assert (tmp_path / f"{PID}.json").read_bytes() == winner[0]


@pytest.mark.parametrize(
    "change", ["missing", "invalid", "format-only", "schema", "identity", "duplicate", "nonfinite"]
)
def test_warm_conflict_never_repairs_disk_silently(tmp_path, monkeypatch, change):
    manager = _seed(tmp_path, monkeypatch, complete=False)
    p = tmp_path / f"{PID}.json"
    old = p.read_bytes()
    data = json.loads(old)
    if change == "missing":
        p.unlink()
    elif change == "invalid":
        p.write_bytes(b"not-json")
    elif change == "format-only":
        p.write_bytes(old + b"\n")
    elif change == "duplicate":
        p.write_bytes(b'{"objective":"duplicate",' + old[1:])
    elif change == "nonfinite":
        p.write_bytes(old.replace(b'"updated_at":', b'"updated_at": NaN, "unused":', 1))
    else:
        data["future_schema" if change == "schema" else "project_id"] = "other"
        p.write_text(json.dumps(data), encoding="utf-8")
    expected = p.read_bytes() if p.exists() else None
    with pytest.raises(StaleProjectSnapshotError):
        manager.add_candidates(PID, [_candidate("must not overwrite")])
    assert (p.read_bytes() if p.exists() else None) == expected


@pytest.mark.parametrize("change", ["duplicate", "nonfinite", "overflow", "identity"])
def test_cold_mutation_rejects_bad_raw_artifact(tmp_path, monkeypatch, change):
    _seed(tmp_path, monkeypatch, complete=False)
    p = tmp_path / f"{PID}.json"
    data = json.loads(p.read_bytes())
    if change == "duplicate":
        raw = b'{"objective":"duplicate",' + p.read_bytes()[1:]
    elif change in {"nonfinite", "overflow"}:
        data["updated_at"] = "MARKER"
        raw = (
            json.dumps(data)
            .replace('"MARKER"', "NaN" if change == "nonfinite" else "1e9999")
            .encode()
        )
    else:
        data["project_id"] = "other"
        raw = json.dumps(data).encode()
    p.write_bytes(raw)
    cold = ProjectStateManager(tmp_path)
    with pytest.raises(ProjectStateLoadError):
        cold.block_project(PID, "must not overwrite")
    assert p.read_bytes() == raw
    assert PID not in cold._projects


def test_storage_directory_switch_is_not_write_authority(tmp_path, monkeypatch):
    original, alternate = tmp_path / "original", tmp_path / "alternate"
    manager = _seed(original, monkeypatch, complete=False)
    alternate.mkdir()
    raw = (original / f"{PID}.json").read_bytes()
    (alternate / f"{PID}.json").write_bytes(raw)
    manager.storage_dir = alternate
    with pytest.raises(StaleProjectSnapshotError):
        manager.block_project(PID, "wrong storage directory")
    assert (alternate / f"{PID}.json").read_bytes() == raw
    assert (original / f"{PID}.json").read_bytes() == raw


def test_new_manager_can_continue_and_reads_do_not_rebase_old_manager(tmp_path, monkeypatch):
    old = _seed(tmp_path, monkeypatch, complete=False)
    durable = _replace_revision(tmp_path)
    assert old.get_project_with_provenance(PID)[2] == "DIVERGES_FROM_CACHE"
    assert old.get_project_with_provenance(PID, artifact_only=True)[0] is None
    with pytest.raises(StaleProjectSnapshotError):
        old.get_project_snapshot(PID)
    assert (tmp_path / f"{PID}.json").read_bytes() == durable
    fresh = ProjectStateManager(tmp_path)
    fresh.add_candidates(PID, [_candidate("rollback fresh")])
    fresh.update_decomposition(PID, _decomposition())
    fresh.add_candidates(PID, [_candidate()])
    monkeypatch.setattr(tools, "state_manager", fresh)
    tools.verify_solution(PID)
    tools.restricted_python_executor(PID, fuzz_iterations=1)
    tools.record_checkpoint(PID, "title", "summary")
    assert ProjectStateManager(tmp_path).get_project(PID).stage.value == "COMPLETED"


def _process_transition(
    directory: str, role: str, ready: Any, release: Any, attempting: Any, queue: Any
) -> None:
    manager = ProjectStateManager(Path(directory))
    manager.get_project(PID)
    if role == "first":
        original_replace = Path.replace

        def paused_replace(path, target):
            if Path(target).name == f"{PID}.json":
                ready.set()
                if not release.wait(15):
                    raise RuntimeError("fixture timeout")
            return original_replace(path, target)

        Path.replace = paused_replace
    else:
        ready.set()
        if not release.wait(15):
            queue.put((role, "timeout"))
            return
    attempting.set()
    try:
        manager.add_candidates(PID, [_candidate(role)])
        queue.put((role, "committed"))
    except StaleProjectSnapshotError:
        queue.put((role, "conflict"))
    except Exception as exc:
        queue.put((role, type(exc).__name__))


def test_independent_processes_cannot_both_pass_cas(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, complete=False)
    monkeypatch.setenv("SUPRA_STORAGE_DIR", str(tmp_path / "singleton"))
    ctx = mp.get_context("spawn")
    first_ready, first_release, first_attempt = ctx.Event(), ctx.Event(), ctx.Event()
    second_ready, second_release, second_attempt = ctx.Event(), ctx.Event(), ctx.Event()
    queue = ctx.Queue()
    first = ctx.Process(
        target=_process_transition,
        args=(str(tmp_path), "first", first_ready, first_release, first_attempt, queue),
    )
    second = ctx.Process(
        target=_process_transition,
        args=(str(tmp_path), "second", second_ready, second_release, second_attempt, queue),
    )
    first.start()
    try:
        assert first_ready.wait(15)
        second.start()
        assert second_ready.wait(15)
        second_release.set()
        assert second_attempt.wait(15)
        # First is paused at replace. Without a common lock second commits
        # while it is paused, then first overwrites second. Both would succeed.
        second.join(timeout=0.5)
        first_release.set()
        first.join(timeout=15)
        second.join(timeout=15)
        assert first.exitcode == second.exitcode == 0
        assert {queue.get(timeout=5), queue.get(timeout=5)} == {
            ("first", "committed"),
            ("second", "conflict"),
        }
        assert (
            ProjectStateManager(tmp_path).get_project(PID).selected_candidate.hypothesis == "first"
        )
    finally:
        first_release.set()
        second_release.set()
        for process in (first, second):
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
        queue.close()
        queue.join_thread()


def test_tmp_write_failure_cleans_file_and_keeps_cas_base(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch, complete=False)
    path = tmp_path / f"{PID}.json"
    before = path.read_bytes()
    with monkeypatch.context() as mp_:

        def fail(_fd):
            raise OSError("injected fsync failure")

        mp_.setattr(state_module.os, "fsync", fail)
        with pytest.raises(RuntimeError):
            manager.block_project(PID, "cannot persist")
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))
    manager.block_project(PID, "retry after recovery")
    assert ProjectStateManager(tmp_path).get_project(PID).stage.value == "BLOCKED"


def test_publication_holds_the_f49_sidecar_until_replace(tmp_path, monkeypatch):
    """Probe the lock itself, not a timing-dependent racing writer outcome."""
    _seed(tmp_path, monkeypatch, complete=False)
    monkeypatch.setenv("SUPRA_STORAGE_DIR", str(tmp_path / "singleton"))
    ctx = mp.get_context("spawn")
    ready, release, attempting = ctx.Event(), ctx.Event(), ctx.Event()
    queue = ctx.Queue()
    child = ctx.Process(
        target=_process_transition, args=(str(tmp_path), "first", ready, release, attempting, queue)
    )
    child.start()
    try:
        assert ready.wait(15)
        with (tmp_path / ".project-create.lock").open("a+b") as stream:
            if state_module.os.name == "nt":
                import msvcrt

                stream.seek(0)
                with pytest.raises(OSError):
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                with pytest.raises(BlockingIOError):
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        release.set()
        child.join(timeout=15)
        assert child.exitcode == 0
        assert queue.get(timeout=5) == ("first", "committed")
    finally:
        release.set()
        if child.is_alive():
            child.terminate()
        child.join(timeout=5)
        queue.close()
        queue.join_thread()


def test_disk_change_during_staging_is_detected_before_replace(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch, complete=False)
    path = tmp_path / f"{PID}.json"
    original = path.read_bytes()
    rival = original + b"\n"
    fsync = state_module.os.fsync

    def interleaved(fd):
        fsync(fd)
        path.write_bytes(rival)

    monkeypatch.setattr(state_module.os, "fsync", interleaved)
    with pytest.raises(StaleProjectSnapshotError):
        manager.block_project(PID, "stale after staging")
    assert path.read_bytes() == rival
    assert not list(tmp_path.glob("*.tmp"))


def test_private_persist_cannot_adopt_unobserved_cache(tmp_path, monkeypatch):
    source = _seed(tmp_path, monkeypatch, complete=False)
    raw = (tmp_path / f"{PID}.json").read_bytes()
    manager = ProjectStateManager(tmp_path)
    manager._projects[PID] = source.get_project(PID).model_copy(deep=True)
    with pytest.raises(StaleProjectSnapshotError):
        manager._persist_project(PID)
    assert (tmp_path / f"{PID}.json").read_bytes() == raw


def test_failed_create_does_not_leave_write_base(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    with monkeypatch.context() as mp_:

        def fail(_):
            raise OSError("fixture failure")

        mp_.setattr(state_module.os, "fsync", fail)
        with pytest.raises(RuntimeError):
            manager.create_project("first", PID)
    assert PID not in manager._projects
    assert PID not in manager._write_bases
    assert not list(tmp_path.glob("*.tmp"))
    manager.create_project("second", PID)
    assert ProjectStateManager(tmp_path).get_project(PID).objective == "second"


@pytest.mark.parametrize("mode", ["live", "dangling"])
def test_symlink_never_becomes_a_durable_project(tmp_path, monkeypatch, mode):
    _seed(tmp_path, monkeypatch, complete=False)
    path = tmp_path / f"{PID}.json"
    other = tmp_path / "foreign.bin"
    raw = path.read_bytes()
    if mode == "live":
        other.write_bytes(raw)
    path.unlink()
    try:
        path.symlink_to(other)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable in this environment")
    for strict in (False, True):
        with pytest.raises(ProjectStateLoadError):
            ProjectStateManager(tmp_path).get_project_with_provenance(PID, artifact_only=strict)
    assert path.is_symlink()
    assert (other.read_bytes() if other.exists() else None) == (raw if mode == "live" else None)


def test_successive_writes_adopt_only_their_own_published_bytes(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch, complete=False)
    path = tmp_path / f"{PID}.json"
    before = path.read_bytes()
    for text in ("revision A", "revision B", "revision A"):
        manager.add_candidates(PID, [_candidate(text)])
        current = path.read_bytes()
        assert current != before
        assert manager._write_bases[PID] == (path.resolve(), hashlib.sha256(current).hexdigest())
        before = current
