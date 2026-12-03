"""F53A: deterministic interleavings in real producers and filesystem manager."""

from __future__ import annotations

import threading
from copy import deepcopy

import pytest
from supra_agentic import tools
from supra_agentic.models import TaskmasterStage, current_authoritative_execution
from supra_agentic.state import ProjectStateManager
from test_f51_candidate_authority import (
    bound_report,
    candidate,
    decomposition,
    execution,
    report,
    seeded,
)
from test_f52_delivery_integrity import assert_hot_cold, prepared


def bind_tools(monkeypatch, manager):
    monkeypatch.setattr(tools, "state_manager", manager)


def revise(manager, kind):
    if kind == "same-id":
        changed = candidate(hypothesis="no safeguards")
        changed.action_plan = ["do nothing"]
        manager.add_candidates("project", [changed])
    elif kind == "aba":
        manager.add_candidates("project", [candidate("different")])
        manager.add_candidates("project", [candidate()])
    elif kind == "identical":
        manager.add_candidates("project", [candidate()])
    elif kind == "decomposition":
        manager.update_decomposition("project", decomposition("integrity"))
        manager.add_candidates("project", [candidate()])
    elif kind == "new-report":
        manager.record_verification("project", report().model_copy(update={"verdict": "FAIL"}))
    elif kind == "new-attempt":
        manager.issue_restricted_execution_attempt("project")
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind", ["same-id", "aba", "identical", "decomposition", "new-report", "new-attempt"]
)
def test_late_verification_rejected_before_commit(tmp_path, monkeypatch, kind):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    evaluate = tools._run_invariant_evidence
    observed = {}

    def interleave(cand, invariants):
        evidence = evaluate(cand, invariants)
        assert all(e["status"] == "PASS" for e in evidence)
        revise(m, kind)
        observed["state"] = deepcopy(m.get_project("project").model_dump())
        observed["disk"] = (tmp_path / "project.json").read_bytes()
        return evidence

    monkeypatch.setattr(tools, "_run_invariant_evidence", interleave)
    with pytest.raises(ValueError, match="snapshot"):
        tools.verify_solution("project")
    assert m.get_project("project").model_dump() == observed["state"]
    assert (tmp_path / "project.json").read_bytes() == observed["disk"]
    assert_hot_cold(m, tmp_path)


def test_two_threads_late_pass_does_not_overwrite_new_fail(tmp_path, monkeypatch):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    evaluated, release = threading.Event(), threading.Event()
    evaluate = tools._run_invariant_evidence
    errors = []

    def wait(cand, invariants):
        value = evaluate(cand, invariants)
        evaluated.set()
        assert release.wait(5)
        return value

    def worker():
        try:
            tools.verify_solution("project")
        except Exception as e:
            errors.append(e)

    monkeypatch.setattr(tools, "_run_invariant_evidence", wait)
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert evaluated.wait(5)
        revise(m, "new-report")
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ValueError) and "snapshot" in str(errors[0])
    assert m.get_project("project").verification.verdict == "FAIL"
    assert_hot_cold(m, tmp_path)


@pytest.mark.parametrize("kind", ["same-id", "identical", "aba", "decomposition", "new-attempt"])
def test_execution_does_not_reserve_slot_for_stale_context(tmp_path, monkeypatch, kind):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    reserve = m.issue_restricted_execution_attempt
    executed = []
    state = {}

    def interleave(pid, **kwargs):
        # Temporarily restore the reservation for the deliberate competing writer.
        monkeypatch.setattr(m, "issue_restricted_execution_attempt", reserve)
        revise(m, kind)
        state["disk"] = (tmp_path / "project.json").read_bytes()
        return reserve(pid, **kwargs)

    monkeypatch.setattr(m, "issue_restricted_execution_attempt", interleave)
    execute = tools._execute_trusted_code

    def count(*args):
        executed.append(True)
        return execute(*args)

    monkeypatch.setattr(tools, "_execute_trusted_code", count)
    with pytest.raises(ValueError, match="snapshot"):
        tools.restricted_python_executor("project", fuzz_iterations=1)
    assert not executed
    assert (tmp_path / "project.json").read_bytes() == state["disk"]
    assert_hot_cold(m, tmp_path)


@pytest.mark.parametrize(
    "kind", ["same-id", "identical", "aba", "decomposition", "new-report", "new-attempt"]
)
def test_completion_never_combines_old_payload_with_new_authority(tmp_path, monkeypatch, kind):
    m, _, _ = prepared(tmp_path)
    bind_tools(monkeypatch, m)
    complete = m.complete_project
    observed = {}

    def interleave(pid, payload, **kwargs):
        revise(m, kind)
        if kind != "new-report":
            # Establish legitimate new authority. Old implementation can then
            # finish against a payload describing the earlier report/attempt.
            p = m.get_project(pid)
            m.record_verification(pid, bound_report(m, pid))
            a, g = m.issue_restricted_execution_attempt(pid)
            m.record_restricted_execution(pid, execution(p.selected_candidate, a, g))
        observed["disk"] = (tmp_path / "project.json").read_bytes()
        return complete(pid, payload, **kwargs)

    monkeypatch.setattr(m, "complete_project", interleave)
    with pytest.raises(ValueError, match="snapshot"):
        tools.record_checkpoint("project", "title", "summary")
    assert (tmp_path / "project.json").read_bytes() == observed["disk"]
    assert m.get_project("project").stage != TaskmasterStage.COMPLETED
    assert_hot_cold(m, tmp_path)


def test_synthesis_does_not_commit_candidates_for_obsolete_decomposition(tmp_path, monkeypatch):
    m = ProjectStateManager(tmp_path)
    m.create_project("objective", "project")
    m.update_decomposition("project", decomposition())
    bind_tools(monkeypatch, m)
    add = m.add_candidates
    observed = {}

    def interleave(pid, candidates, **kwargs):
        m.update_decomposition(pid, decomposition("integrity"))
        observed["disk"] = (tmp_path / "project.json").read_bytes()
        return add(pid, candidates, **kwargs)

    monkeypatch.setattr(m, "add_candidates", interleave)
    with pytest.raises(ValueError, match="snapshot"):
        tools.synthesize_strategy("project")
    assert (tmp_path / "project.json").read_bytes() == observed["disk"]
    assert m.get_project("project").candidates == []
    assert_hot_cold(m, tmp_path)


def test_new_pass_revokes_previous_completion_and_hash(tmp_path, monkeypatch):
    m, _, _ = prepared(tmp_path)
    bind_tools(monkeypatch, m)
    before = tools.record_checkpoint("project", "title", "summary")["final_deliverable"]
    new = tools.verify_solution("project")["report"]
    assert new["verdict"] == "PASS"
    p = assert_hot_cold(m, tmp_path)
    assert p.stage == TaskmasterStage.RESTRICTED_EXECUTION_VERIFIED
    assert p.final_output_original == before
    assert p.final_output["workflow_status"] == "EVIDENCE_INVALIDATED"
    assert "audit_sha256" not in p.final_output
    assert p.verification.report_id == new["report_id"]


def test_execution_input_no_alias_and_failed_result_write_does_not_mutate_caller(
    tmp_path, monkeypatch
):
    m, cand, a, g = seeded(tmp_path, completed=False)
    incoming = execution(cand, a, g)
    m.record_restricted_execution("project", incoming)
    incoming.output_log = "changed externally"
    incoming.identity_bound = False
    p = assert_hot_cold(m, tmp_path)
    assert current_authoritative_execution(p).output_log == "fixture"
    assert current_authoritative_execution(p).identity_bound
    b, h = m.issue_restricted_execution_attempt("project")
    stale = execution(cand, a, g)
    stale.execution_id = "late-fixture"
    # New event with a non-current, unused attempt identity.
    stale.attempt_id = "attempt-" + "b" * 32
    before = stale.model_dump()

    def fail(_):
        raise OSError("injected")

    monkeypatch.setattr(m, "_persist_project", fail)
    with pytest.raises(OSError):
        m.record_restricted_execution("project", stale)
    assert stale.model_dump() == before
    assert_hot_cold(m, tmp_path)


def test_returned_delivery_is_commit_snapshot_not_live_later_revision(tmp_path, monkeypatch):
    m, _, _ = prepared(tmp_path)
    bind_tools(monkeypatch, m)
    complete = m.complete_project
    stored = {}

    def interleave(pid, payload, **kwargs):
        p = complete(pid, payload, **kwargs)
        stored["delivery"] = deepcopy(p.final_output)
        revise(m, "identical")
        return p

    monkeypatch.setattr(m, "complete_project", interleave)
    answer = tools.record_checkpoint("project", "title", "summary")
    assert answer["stage"] == "COMPLETED"
    assert answer["final_deliverable"] == stored["delivery"]
    assert m.get_project("project").stage != TaskmasterStage.COMPLETED
    assert_hot_cold(m, tmp_path)


def test_execution_return_reports_actual_commit_and_not_later_revoke(tmp_path, monkeypatch):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    record = m.record_restricted_execution

    def interleave(pid, result, **kwargs):
        p = record(pid, result, **kwargs)
        revise(m, "identical")
        return p

    monkeypatch.setattr(m, "record_restricted_execution", interleave)
    result = tools.restricted_python_executor("project", fuzz_iterations=1)
    assert result["stage"] == "RESTRICTED_EXECUTION_VERIFIED"
    assert result["restricted_execution_result"]["identity_bound"] is True
    assert not any(x.identity_bound for x in m.get_project("project").restricted_execution_results)
    assert_hot_cold(m, tmp_path)


def test_honest_stale_execution_remains_unbound_history(tmp_path, monkeypatch):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    execute = tools._execute_trusted_code

    def interleave(*args):
        result = execute(*args)
        revise(m, "identical")
        return result

    monkeypatch.setattr(tools, "_execute_trusted_code", interleave)
    answer = tools.restricted_python_executor("project", fuzz_iterations=1)
    assert answer["restricted_execution_result"]["passed"] is True
    assert answer["restricted_execution_result"]["identity_bound"] is False
    p = assert_hot_cold(m, tmp_path)
    assert current_authoritative_execution(p) is None
    assert p.verification is None


def test_normal_producer_pipeline_completes_and_survives_restart(tmp_path, monkeypatch):
    m, _, _, _ = seeded(tmp_path, completed=False)
    bind_tools(monkeypatch, m)
    assert tools.verify_solution("project")["report"]["verdict"] == "PASS"
    e = tools.restricted_python_executor("project", fuzz_iterations=1)
    assert e["restricted_execution_result"]["identity_bound"] is True
    result = tools.record_checkpoint("project", "title", "summary")
    assert result["stage"] == "COMPLETED"
    p = assert_hot_cold(m, tmp_path)
    assert p.final_output == result["final_deliverable"]
    assert p.final_output["scientific_status"] == "NOT_VALIDATED"


@pytest.mark.parametrize("wrong_token", ["", False, 0, "f" * 64])
def test_explicit_wrong_snapshot_never_bypasses_guard(tmp_path, wrong_token):
    m, _, _, _ = seeded(tmp_path, completed=False)
    disk = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError, match="snapshot"):
        m.add_candidates("project", [candidate()], expected_snapshot=wrong_token)
    assert (tmp_path / "project.json").read_bytes() == disk


def test_snapshot_detached_from_live_and_rejects_external_live_drift(tmp_path):
    m, _, _, _ = seeded(tmp_path, completed=False)
    p, token = m.get_project_snapshot("project")
    p.selected_candidate.action_plan.append("detached edit")
    p.decomposition.invariants.append("detached edit")
    p.verification.rationale = "detached edit"
    assert m.get_project_snapshot("project")[1] == token
    live = m.get_project("project")
    live.decomposition.invariants.append("real drift")
    disk = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError, match="snapshot"):
        m.record_verification("project", report(), expected_snapshot=token)
    assert (tmp_path / "project.json").read_bytes() == disk


def test_identical_candidate_revision_with_frozen_clock_still_changes_token(tmp_path, monkeypatch):
    from supra_agentic import state

    monkeypatch.setattr(state.time, "time", lambda: 123.0)
    m, _, _, _ = seeded(tmp_path, completed=False)
    _, token = m.get_project_snapshot("project")
    m.add_candidates("project", [candidate()])
    _, new = m.get_project_snapshot("project")
    assert new != token
    with pytest.raises(ValueError, match="snapshot"):
        m.record_verification("project", report(), expected_snapshot=token)


def test_token_from_different_project_is_not_accepted(tmp_path):
    m, _, _, _ = seeded(tmp_path, completed=False)
    _, token = m.get_project_snapshot("project")
    m.create_project("objective", "other")
    m.add_candidates("other", [candidate()])
    before = (tmp_path / "other.json").read_bytes()
    with pytest.raises(ValueError, match="snapshot"):
        m.record_verification("other", report(), expected_snapshot=token)
    assert (tmp_path / "other.json").read_bytes() == before


def test_failed_transition_does_not_invalidate_token_for_restored_state(tmp_path, monkeypatch):
    m, _, _, _ = seeded(tmp_path, completed=False)
    _, token = m.get_project_snapshot("project")
    persist = m._persist_project

    def fail(_):
        raise OSError("injected")

    monkeypatch.setattr(m, "_persist_project", fail)
    with pytest.raises(OSError):
        m.add_candidates("project", [candidate("other")], expected_snapshot=token)
    assert m.get_project_snapshot("project")[1] == token
    monkeypatch.setattr(m, "_persist_project", persist)
    m.record_verification("project", bound_report(m), expected_snapshot=token)
    assert_hot_cold(m, tmp_path)


def test_exact_report_replay_noop_and_conflicting_report_id_rejected(tmp_path):
    m, _, payload = prepared(tmp_path)
    m.complete_project("project", payload)
    p, token = m.get_project_snapshot("project")
    before = (tmp_path / "project.json").read_bytes()
    replay = m.record_verification("project", p.verification, expected_snapshot=token)
    assert replay.stage == TaskmasterStage.COMPLETED
    assert replay.final_output == payload
    assert (tmp_path / "project.json").read_bytes() == before
    changed = p.verification.model_copy(update={"rationale": "different semantic payload"})
    with pytest.raises(ValueError, match="report_id conflict"):
        m.record_verification("project", changed, expected_snapshot=token)
    assert (tmp_path / "project.json").read_bytes() == before


def test_fingerprint_does_not_fold_bool_and_number_inside_report_evidence(tmp_path):
    m, _, _, _ = seeded(tmp_path, completed=False)
    r = report()
    r.evidence = [{"value": True}]
    m.record_verification("project", bound_report(m, incoming=r))
    _, token = m.get_project_snapshot("project")
    m.get_project("project").verification.evidence[0]["value"] = 1
    # Python dict equality folds these values; the JSON commitment must not.
    with pytest.raises(ValueError, match="snapshot"):
        m.record_verification("project", report(), expected_snapshot=token)


def test_nonfinite_snapshot_is_not_authority(tmp_path):
    m, _, _, _ = seeded(tmp_path, completed=False)
    m.get_project("project").verification.evidence = [{"value": float("nan")}]
    with pytest.raises(ValueError):
        m.get_project_snapshot("project")


def test_synthesis_return_is_commit_snapshot_not_live_later_revision(tmp_path, monkeypatch):
    m = ProjectStateManager(tmp_path)
    m.create_project("objective", "project")
    m.update_decomposition("project", decomposition())
    bind_tools(monkeypatch, m)
    add = m.add_candidates

    def interleave(pid, candidates, **kwargs):
        p = add(pid, candidates, **kwargs)
        m.update_decomposition(pid, decomposition("new"))
        return p

    monkeypatch.setattr(m, "add_candidates", interleave)
    result = tools.synthesize_strategy("project")
    assert result["stage"] == "STRATIFIED"
    assert result["candidates_count"] == 3
    assert result["selected_candidate"] is not None
    assert m.get_project("project").candidates == []
    assert_hot_cold(m, tmp_path)


def test_runner_does_not_mark_competing_revision_failed_on_snapshot_conflict(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from supra_agentic import runner

    m = ProjectStateManager(tmp_path)
    bind_tools(monkeypatch, m)
    monkeypatch.setattr(runner, "state_manager", m)
    r = runner.TaskmasterRunner.__new__(runner.TaskmasterRunner)
    r.agent = SimpleNamespace(provider_name="fixture")
    evaluate = tools._run_invariant_evidence
    state = {}

    def interleave(*args):
        evidence = evaluate(*args)
        m.update_decomposition("project", decomposition("integrity"))
        state["disk"] = (tmp_path / "project.json").read_bytes()
        return evidence

    monkeypatch.setattr(tools, "_run_invariant_evidence", interleave)
    with pytest.raises(ValueError, match="snapshot"):
        r.run_golden_path("objective", project_id="project", use_model=False)
    assert (tmp_path / "project.json").read_bytes() == state["disk"]
    p = assert_hot_cold(m, tmp_path)
    assert p.stage == TaskmasterStage.STRUCTURED and p.error_message is None


def test_http_post_snapshot_conflict_is_409_not_failed_revision(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from supra_agentic import runner, service

    m = ProjectStateManager(tmp_path)
    bind_tools(monkeypatch, m)
    monkeypatch.setattr(runner, "state_manager", m)
    monkeypatch.setattr(service, "state_manager", m)
    monkeypatch.setenv("SUPRA_API_TOKEN", "f52-test-token")
    # Real runner; only provider initialization replaced (inference disabled).
    real_runner = runner.TaskmasterRunner.__new__(runner.TaskmasterRunner)
    real_runner.agent = SimpleNamespace(provider_name="fixture")
    monkeypatch.setattr(service, "TaskmasterRunner", lambda **kwargs: real_runner)
    evaluate = tools._run_invariant_evidence
    saved = {}

    def interleave(*args):
        evidence = evaluate(*args)
        m.update_decomposition("project", decomposition("integrity"))
        saved["disk"] = (tmp_path / "project.json").read_bytes()
        return evidence

    monkeypatch.setattr(tools, "_run_invariant_evidence", interleave)
    with TestClient(service.app, headers={"Authorization": "Bearer f52-test-token"}) as client:
        response = client.post(
            "/api/v1/projects",
            json={"project_id": "project", "objective": "fixture", "use_model": False},
        )
        assert response.status_code == 409, response.text
        assert "snapshot" in response.json()["detail"]
        assert (tmp_path / "project.json").read_bytes() == saved["disk"]
        read = client.get("/api/v1/projects/project?artifact_only=true")
        assert read.status_code == 200
        assert read.json()["stage"] == "STRUCTURED"
        assert read.json()["posture"]["error_message"] is None


@pytest.mark.parametrize("operation", ["candidates", "verification", "attempt", "completion"])
def test_snapshot_compare_runs_inside_same_manager_write_lock(tmp_path, monkeypatch, operation):
    m, _, payload = prepared(tmp_path)
    _, token = m.get_project_snapshot("project")
    require = m._require_snapshot
    observations = []

    def check(*args, **kwargs):
        # A separate thread makes a nonblocking lock probe. No scheduler timing
        # or wall-clock delay is needed to know if the writer holds the lock.
        def probe():
            acquired = m._lock.acquire(blocking=False)
            observations.append(acquired)
            if acquired:
                m._lock.release()

        worker = threading.Thread(target=probe)
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
        return require(*args, **kwargs)

    monkeypatch.setattr(m, "_require_snapshot", check)
    if operation == "candidates":
        m.add_candidates("project", [candidate()], expected_snapshot=token)
    elif operation == "verification":
        m.record_verification("project", bound_report(m), expected_snapshot=token)
    elif operation == "attempt":
        m.issue_restricted_execution_attempt("project", expected_snapshot=token)
    else:
        m.complete_project("project", payload, expected_snapshot=token)
    assert observations == [False]
    assert_hot_cold(m, tmp_path)
