"""Candidate revision revokes current coverage and execution accreditation."""

from __future__ import annotations

import pytest
from supra_agentic.models import (
    RESTRICTED_EXECUTION_SEMANTICS_VERSION,
    RestrictedExecutionResult,
    StrategyCandidate,
    StructuredDecomposition,
    TaskmasterStage,
    VerificationReport,
    bind_verification_report,
    candidate_execution_identity,
    current_authoritative_execution,
)
from supra_agentic.state import ProjectStateManager


def candidate(pid="candidate", *, selected=False, score=0.5, hypothesis="rollback"):
    return StrategyCandidate(
        candidate_id=pid,
        pathway_name=pid,
        paradigm_type="CONSERVATIVE",
        hypothesis=hypothesis,
        action_plan=["rollback"],
        is_selected=selected,
        feasibility_score=score,
        divergence_score=score,
    )


def decomposition(invariant="rollback"):
    return StructuredDecomposition(
        domain="fixture", core_objective="objective", invariants=[invariant]
    )


def report(pid="candidate"):
    return VerificationReport(candidate_id=pid, verdict="PASS")


def bound_report(manager, pid="project", incoming=None):
    """Explicit synthetic report for state-machine tests, not scientific evidence."""
    return bind_verification_report(
        manager.get_project_snapshot(pid)[0], incoming if incoming is not None else report()
    )


def execution(cand, attempt, generation):
    return RestrictedExecutionResult(
        **candidate_execution_identity(cand),
        attempt_id=attempt,
        attempt_generation=generation,
        protocol_version="sha256:" + "a" * 64,
        execution_semantics_version=RESTRICTED_EXECUTION_SEMANTICS_VERSION,
        action_type="RESTRICTED_CODE_RUN",
        passed=True,
        output_log="fixture",
        duration_ms=1.0,
    )


def seeded(tmp_path, *, completed=True):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("objective", "project")
    manager.update_decomposition("project", decomposition())
    cand = candidate()
    manager.add_candidates("project", [cand])
    manager.record_verification("project", bound_report(manager))
    attempt, generation = manager.issue_restricted_execution_attempt("project")
    if completed:
        manager.record_restricted_execution("project", execution(cand, attempt, generation))
        manager.complete_project("project", {"workflow_status": "COMPLETED", "title": "historical"})
    return manager, cand, attempt, generation


def assert_revoked(manager, generation):
    p = manager.get_project("project")
    assert p.verification is None
    assert p.restricted_execution_attempt_id is None
    assert p.restricted_execution_generation == generation
    assert current_authoritative_execution(p) is None
    assert not any(r.identity_bound for r in p.restricted_execution_results)
    if p.final_output is not None:
        assert p.final_output["workflow_status"] == "EVIDENCE_INVALIDATED"
        assert p.final_output["verification_verdict"] == "NOT_EVALUATED"
        assert p.final_output["restricted_execution_identity_bound"] is False
        assert p.final_output["title"] == "historical"
    with pytest.raises(ValueError, match="completion gate"):
        manager.complete_project("project", {})
    return p


@pytest.mark.parametrize(
    "revision", ["same", "same-id-different", "different", "empty", "unselected", "decomposition"]
)
def test_context_revision_revokes_authority_and_survives_restart(tmp_path, revision):
    manager, cand, _, generation = seeded(tmp_path)
    if revision == "decomposition":
        manager.update_decomposition("project", decomposition("integrity"))
    elif revision == "empty":
        manager.add_candidates("project", [])
    elif revision == "unselected":
        manager.add_candidates("project", [candidate(selected=True)], select_best=False)
    elif revision == "same-id-different":
        manager.add_candidates("project", [candidate(hypothesis="no safeguard")])
    elif revision == "different":
        manager.add_candidates("project", [candidate("other")])
    else:
        manager.add_candidates("project", [cand])
    p = assert_revoked(manager, generation)
    assert len(p.restricted_execution_results) == 1
    assert p.restricted_execution_results[0].passed is True  # historical observation survives
    if revision in {"empty", "unselected", "decomposition"}:
        assert p.selected_candidate is None
        assert not any(c.is_selected for c in p.candidates)
    if revision == "decomposition":
        assert p.candidates == []
        assert p.stage is TaskmasterStage.STRUCTURED
    reloaded = ProjectStateManager(tmp_path)
    assert assert_revoked(reloaded, generation).model_dump() == p.model_dump()
    assert ProjectStateManager(tmp_path).get_project("project").model_dump() == p.model_dump()


def test_aba_does_not_restore_authority_and_new_attempt_is_valid(tmp_path):
    manager, original, _, generation = seeded(tmp_path)
    manager.add_candidates("project", [candidate("other")])
    manager.add_candidates("project", [original])
    assert_revoked(manager, generation)
    manager.record_verification("project", bound_report(manager))
    with pytest.raises(ValueError, match="completion gate"):
        manager.complete_project("project", {})
    attempt, new_generation = manager.issue_restricted_execution_attempt("project")
    assert new_generation == generation + 1
    manager.record_restricted_execution("project", execution(original, attempt, new_generation))
    p = manager.complete_project("project", {"workflow_status": "COMPLETED"})
    assert p.stage is TaskmasterStage.COMPLETED
    loaded = ProjectStateManager(tmp_path).get_project("project")
    assert loaded.stage is TaskmasterStage.COMPLETED
    assert not loaded.restricted_execution_results[0].identity_bound
    assert current_authoritative_execution(loaded).identity_bound


def test_late_old_attempt_is_historical_after_revision(tmp_path):
    manager, cand, attempt, generation = seeded(tmp_path, completed=False)
    manager.add_candidates("project", [cand])
    manager.record_restricted_execution("project", execution(cand, attempt, generation))
    assert_revoked(manager, generation)
    assert_revoked(ProjectStateManager(tmp_path), generation)


def test_selected_flags_are_derived_not_caller_authority(tmp_path):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("objective", "project")
    first = candidate("first", selected=True, score=0.1)
    second = candidate("second", selected=False, score=0.9)
    p = manager.add_candidates("project", [first, second])
    assert p.selected_candidate.candidate_id == "second"
    assert [c.is_selected for c in p.candidates] == [False, True]
    assert first.is_selected and not second.is_selected
    second.hypothesis = "mutated outside state manager"
    assert p.selected_candidate.hypothesis == "rollback"
    assert (
        ProjectStateManager(tmp_path).get_project("project").selected_candidate.hypothesis
        == "rollback"
    )


def test_pass_without_unique_selected_candidate_is_rejected(tmp_path):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("objective", "project")
    with pytest.raises(ValueError, match="verification PASS"):
        manager.record_verification("project", report())
    p = manager.add_candidates("project", [candidate()])
    p.candidates = []  # parseable in-memory drift, no actual selected member
    with pytest.raises(ValueError, match="verification PASS"):
        manager.record_verification("project", report())


def test_caller_owned_report_and_decomposition_are_not_live_aliases(tmp_path):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("objective", "project")
    decomp = decomposition()
    manager.update_decomposition("project", decomp)
    manager.add_candidates("project", [candidate()])
    incoming = bound_report(manager)
    manager.record_verification("project", incoming)
    decomp.invariants.append("late mutation")
    incoming.verdict = "FAIL"
    p = manager.get_project("project")
    assert p.decomposition.invariants == ["rollback"]
    assert p.verification.verdict == "PASS"


@pytest.mark.parametrize("revision", ["candidates", "decomposition"])
def test_failed_revision_rolls_back_disk_and_memory(tmp_path, monkeypatch, revision):
    manager, _, _, _ = seeded(tmp_path)
    p = manager.get_project("project")
    before = p.model_dump()
    disk = (tmp_path / "project.json").read_bytes()
    incoming = candidate("new")

    def fail(_pid):
        raise OSError("injected write failure")

    monkeypatch.setattr(manager, "_persist_project", fail)
    with pytest.raises(OSError, match="injected write failure"):
        if revision == "candidates":
            manager.add_candidates("project", [incoming])
        else:
            manager.update_decomposition("project", decomposition("new"))
    assert p.model_dump() == before
    assert not incoming.is_selected
    assert (tmp_path / "project.json").read_bytes() == disk
    assert ProjectStateManager(tmp_path).get_project("project").stage is TaskmasterStage.COMPLETED


def test_revoked_none_is_stable_on_repeated_load(tmp_path):
    manager, _, _, generation = seeded(tmp_path)
    p = manager.get_project("project")
    # A deliberately revoked attempt is absence, not malformed authority.
    p.restricted_execution_attempt_id = None
    p.verification = None
    p.stage = TaskmasterStage.STRATIFIED
    p.final_output = None
    p.restricted_execution_results[0].identity_bound = False
    manager._persist_project("project")
    restored = ProjectStateManager(tmp_path).get_project("project")
    assert restored.restricted_execution_generation == generation
    assert restored.model_dump() == p.model_dump()
