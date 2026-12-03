"""Binding is current coverage telemetry, never authenticity or scientific validation."""

import json
from copy import deepcopy

import pytest
from supra_agentic import tools
from supra_agentic.models import TaskmasterStage, VerificationReport
from supra_agentic.state import ProjectStateManager
from test_f51_candidate_authority import candidate, decomposition


def start(tmp_path, monkeypatch, pid="project"):
    m = ProjectStateManager(tmp_path)
    monkeypatch.setattr(tools, "state_manager", m)
    m.create_project("objective", pid)
    m.update_decomposition(pid, decomposition())
    m.add_candidates(pid, [candidate()])
    return m


def evaluate(pid="project"):
    result = tools.verify_solution(pid)["report"]
    assert result["verdict"] == "PASS"
    return VerificationReport.model_validate(result)


def finalize(pid="project"):
    tools.restricted_python_executor(pid, fuzz_iterations=1)
    return tools.record_checkpoint(pid, "Title", "Summary")["final_deliverable"]


@pytest.mark.parametrize(
    "revision", ["same-id", "identical", "aba", "invariants", "objective", "other-project"]
)
@pytest.mark.parametrize("fresh_token", [False, True])
def test_old_report_never_recovers_authority(tmp_path, monkeypatch, revision, fresh_token):
    m = start(tmp_path, monkeypatch)
    old = evaluate()
    pid = "project"
    if revision == "same-id":
        changed = candidate(hypothesis="no safeguards")
        changed.action_plan = ["none"]
        m.add_candidates(pid, [changed])
    elif revision == "identical":
        m.add_candidates(pid, [candidate()])
    elif revision == "aba":
        m.add_candidates(pid, [candidate("other")])
        m.add_candidates(pid, [candidate()])
    elif revision == "invariants":
        m.update_decomposition(pid, decomposition("integrity"))
        m.add_candidates(pid, [candidate()])
    elif revision == "objective":
        m.get_project(pid).objective = "new objective"
        m._persist_project(pid)
    elif revision == "other-project":
        pid = "other"
        m.create_project("objective", pid)
        m.update_decomposition(pid, decomposition())
        m.add_candidates(pid, [candidate()])
    before = (tmp_path / f"{pid}.json").read_bytes()
    kwargs = {"expected_snapshot": m.get_project_snapshot(pid)[1]} if fresh_token else {}
    with pytest.raises(ValueError):
        m.record_verification(pid, old, **kwargs)
    assert (tmp_path / f"{pid}.json").read_bytes() == before
    tools.restricted_python_executor(pid, fuzz_iterations=1)
    with pytest.raises(ValueError, match="completion gate"):
        tools.record_checkpoint(pid, "title", "summary")


@pytest.mark.parametrize("verdict", ["PASS", "CONDITIONAL_PASS"])
def test_unbound_positive_with_fresh_snapshot_rejected(tmp_path, monkeypatch, verdict):
    m = start(tmp_path, monkeypatch)
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification(
            "project",
            VerificationReport(candidate_id="candidate", verdict=verdict),
            expected_snapshot=m.get_project_snapshot("project")[1],
        )
    assert (tmp_path / "project.json").read_bytes() == before


def test_fresh_bound_report_and_delivery_survive_restart(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch)
    report = evaluate()
    delivery = finalize()
    assert report.verification_binding["version"] == "supra-verification-binding/1"
    assert delivery["verification_verdict"] == "PASS"
    raw = (tmp_path / "project.json").read_bytes()
    cold = ProjectStateManager(tmp_path)
    p = cold.get_project("project")
    assert p.stage is TaskmasterStage.COMPLETED
    assert p.verification == report
    assert p.final_output == delivery
    assert (
        cold.get_project_with_provenance("project", artifact_only=True)[2]
        == "VERIFIED_FROM_ARTIFACT"
    )
    assert raw == (tmp_path / "project.json").read_bytes()


@pytest.mark.parametrize(
    "tamper",
    [
        "legacy",
        "revision",
        "version",
        "report",
        "context",
        "candidate",
        "duplicate",
        "invariants",
        "project",
        "objective",
    ],
)
def test_parseable_persisted_corruption_or_legacy_never_accredits_completion(
    tmp_path, monkeypatch, tamper
):
    start(tmp_path, monkeypatch)
    evaluate()
    delivery = finalize()
    path = tmp_path / "project.json"
    data = json.loads(path.read_bytes())
    if tamper == "legacy":
        data["verification"].pop("verification_binding", None)
        data.pop("candidate_revision", None)
    elif tamper == "revision":
        data["candidate_revision"] = "revision-" + "a" * 32
    elif tamper == "version":
        data["verification"]["verification_binding"]["version"] = "future"
    elif tamper == "report":
        data["verification"]["rationale"] = "different observed report"
    elif tamper == "context":
        data["verification"]["verification_binding"]["context_sha256"] = "sha256:" + "a" * 64
    elif tamper == "candidate":
        for c in [data["selected_candidate"], data["candidates"][0]]:
            c["feasibility_score"] = 0.1
    elif tamper == "duplicate":
        data["candidates"].append(deepcopy(data["candidates"][0]))
    elif tamper == "invariants":
        data["decomposition"]["invariants"] = ["integrity"]
    elif tamper == "project":
        data["objective"] = "different project semantics"
    elif tamper == "objective":
        data["decomposition"]["core_objective"] = "different problem"
    path.write_text(json.dumps(data), encoding="utf8")
    raw = path.read_bytes()
    cold = ProjectStateManager(tmp_path)
    p = cold.get_project("project")
    assert p.stage is not TaskmasterStage.COMPLETED
    assert p.verification is None
    assert (
        p.verification_observation.model_dump()
        == VerificationReport.model_validate(data["verification"]).model_dump()
    )
    assert p.final_output["workflow_status"] == "EVIDENCE_INVALIDATED"
    assert p.final_output["verification_verdict"] == "NOT_EVALUATED"
    assert "audit_sha256" not in p.final_output
    assert p.final_output_original == delivery
    # The migration projection is deterministic and read-only.
    assert (
        cold.get_project_with_provenance("project", artifact_only=True)[2]
        == "VERIFIED_FROM_ARTIFACT"
    )
    assert raw == path.read_bytes()
    with pytest.raises(ValueError, match="completion gate"):
        cold.complete_project("project", {})


def test_legacy_requires_fresh_real_evaluation_not_migration_recertification(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch)
    old = evaluate()
    finalize()
    path = tmp_path / "project.json"
    data = json.loads(path.read_bytes())
    data["verification"].pop("verification_binding", None)
    data.pop("candidate_revision", None)
    path.write_text(json.dumps(data), encoding="utf8")
    cold = ProjectStateManager(tmp_path)
    monkeypatch.setattr(tools, "state_manager", cold)
    assert cold.get_project("project").verification is None
    evaluate()
    finalize()
    reopened = ProjectStateManager(tmp_path).get_project("project")
    assert reopened.stage is TaskmasterStage.COMPLETED
    assert reopened.verification_observation.report_id == old.report_id


def test_report_mutation_cannot_be_replayed_with_fresh_token(tmp_path, monkeypatch):
    m = start(tmp_path, monkeypatch)
    r = evaluate()
    r.rationale = "altered"
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification("project", r, expected_snapshot=m.get_project_snapshot("project")[1])
    assert (tmp_path / "project.json").read_bytes() == before


def test_current_exact_report_replay_is_read_only(tmp_path, monkeypatch):
    m = start(tmp_path, monkeypatch)
    r = evaluate()
    finalize()
    before = (tmp_path / "project.json").read_bytes()
    p = m.record_verification("project", r, expected_snapshot=m.get_project_snapshot("project")[1])
    assert p.stage is TaskmasterStage.COMPLETED
    assert (tmp_path / "project.json").read_bytes() == before


@pytest.mark.parametrize("replacement", ["pass", "fail", "revision"])
def test_prior_generation_cannot_be_replayed_on_same_context(tmp_path, monkeypatch, replacement):
    m = start(tmp_path, monkeypatch)
    old = evaluate()
    if replacement == "pass":
        evaluate()
    elif replacement == "fail":
        m.record_verification(
            "project", VerificationReport(candidate_id="candidate", verdict="FAIL")
        )
    else:
        m.add_candidates("project", [candidate()])
        evaluate()
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification(
            "project", old, expected_snapshot=m.get_project_snapshot("project")[1]
        )
    assert before == (tmp_path / "project.json").read_bytes()


@pytest.mark.parametrize("generation", [True, False, 0, -1, 2, "1", None, 2**53])
def test_malformed_or_wrong_generation_rejected_without_write(tmp_path, monkeypatch, generation):
    m = start(tmp_path, monkeypatch)
    old = evaluate()
    old.verification_binding["generation"] = generation
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification("project", old)
    assert before == (tmp_path / "project.json").read_bytes()


def test_rebinding_previously_bound_report_is_forbidden(tmp_path, monkeypatch):
    from supra_agentic.models import bind_verification_report

    m = start(tmp_path, monkeypatch)
    old = evaluate()
    m.add_candidates("project", [candidate()])
    with pytest.raises(ValueError, match="rebound"):
        bind_verification_report(m.get_project_snapshot("project")[0], old)


def test_generation_rollback_after_failed_persist(tmp_path, monkeypatch):
    m = start(tmp_path, monkeypatch)
    r = evaluate()
    before = m.get_project("project").model_dump()
    raw = (tmp_path / "project.json").read_bytes()

    def fail(_):
        raise OSError("injected")

    with monkeypatch.context() as mp:
        mp.setattr(m, "_persist_project", fail)
        with pytest.raises(OSError):
            evaluate()
    assert m.get_project("project").model_dump() == before
    assert raw == (tmp_path / "project.json").read_bytes()
    new = evaluate()
    assert new.verification_binding["generation"] == r.verification_binding["generation"] + 1


def test_generation_tampering_invalidates_report_on_cold_load(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch)
    evaluate()
    finalize()
    path = tmp_path / "project.json"
    data = json.loads(path.read_bytes())
    data["verification_generation"] += 1
    path.write_text(json.dumps(data), encoding="utf8")
    cold = ProjectStateManager(tmp_path)
    p = cold.get_project("project")
    assert p.verification is None
    assert p.stage is not TaskmasterStage.COMPLETED
    assert (
        cold.get_project_with_provenance("project", artifact_only=True)[2]
        == "VERIFIED_FROM_ARTIFACT"
    )


def test_original_delivery_commits_report_binding_and_generation(tmp_path, monkeypatch):
    from supra_agentic.models import delivery_hash_matches

    m = start(tmp_path, monkeypatch)
    r = evaluate()
    delivery = finalize()
    provenance = delivery["evidence_provenance"]
    assert provenance["verification_report_id"] == r.report_id
    assert provenance["verification_binding"] == r.verification_binding
    assert provenance["transformation"] == "record_checkpoint_payload_v3"
    assert delivery_hash_matches(delivery)
    new = evaluate()
    p = m.get_project("project")
    assert new.verification_binding["generation"] == r.verification_binding["generation"] + 1
    assert p.stage is not TaskmasterStage.COMPLETED
    assert (
        p.final_output_original["evidence_provenance"]["verification_binding"]
        == r.verification_binding
    )
    assert "audit_sha256" not in p.final_output


def test_completion_gate_rechecks_live_bound_report_not_only_verdict(tmp_path, monkeypatch):
    m = start(tmp_path, monkeypatch)
    evaluate()
    tools.restricted_python_executor("project", fuzz_iterations=1)
    m.get_project("project").verification.rationale = "tampered live object"
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError, match="completion gate"):
        m.complete_project("project", {})
    assert (tmp_path / "project.json").read_bytes() == before


def test_cold_legacy_http_read_distinguishes_observation_and_current_verdict(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from supra_agentic import service

    start(tmp_path, monkeypatch)
    r = evaluate()
    delivery = finalize()
    path = tmp_path / "project.json"
    raw = json.loads(path.read_bytes())
    raw["verification"].pop("verification_binding")
    raw.pop("candidate_revision")
    raw.pop("verification_generation")
    path.write_text(json.dumps(raw), encoding="utf8")
    before = path.read_bytes()
    cold = ProjectStateManager(tmp_path)
    monkeypatch.setattr(service, "state_manager", cold)
    with TestClient(service.app, headers={"Authorization": "Bearer f52-test-token"}) as c:
        url = "/api/v1/projects/project?artifact_only=true"
        got = c.get(url)
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["completion_status"] == "NOT_COMPLETED"
        assert body["verification_status"] == "NOT_EVALUATED"
        assert body["scientific_status"] == "NOT_VALIDATED"
        assert body["posture"]["verification"] is None
        assert body["posture"]["verification_observation"]["report_id"] == r.report_id
        assert body["posture"]["final_output_original"] == delivery
        assert body["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
        c.get("/api/v1/projects/project")
        assert c.get(url).json() == body
    assert path.read_bytes() == before


@pytest.mark.parametrize("value", ["", "revision-123", "revision-" + "A" * 32])
def test_malformed_candidate_revision_cannot_accredit_report(tmp_path, monkeypatch, value):
    start(tmp_path, monkeypatch)
    evaluate()
    finalize()
    path = tmp_path / "project.json"
    data = json.loads(path.read_bytes())
    data["candidate_revision"] = value
    path.write_text(json.dumps(data), encoding="utf8")
    p = ProjectStateManager(tmp_path).get_project("project")
    assert p.stage is not TaskmasterStage.COMPLETED and p.verification is None


def test_new_report_generation_exhaustion_is_read_only(tmp_path, monkeypatch):
    from supra_agentic.models import MAX_SAFE_ATTEMPT_GENERATION

    m = start(tmp_path, monkeypatch)
    m.get_project("project").verification_generation = MAX_SAFE_ATTEMPT_GENERATION
    m._persist_project("project")
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        tools.verify_solution("project")
    assert before == (tmp_path / "project.json").read_bytes()


def test_legacy_invalidated_report_cannot_regain_authority_after_persist(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch)
    evaluate()
    finalize()
    path = tmp_path / "project.json"
    data = json.loads(path.read_bytes())
    data["verification"].pop("verification_binding")
    data.pop("candidate_revision")
    data.pop("verification_generation")
    path.write_text(json.dumps(data), encoding="utf8")
    cold = ProjectStateManager(tmp_path)
    p = cold.get_project("project")
    before = p.verification_observation.model_dump()
    cold._persist_project("project")
    again = ProjectStateManager(tmp_path).get_project("project")
    assert again.verification_observation.model_dump() == before
    assert again.verification is None and again.stage is not TaskmasterStage.COMPLETED
    assert again.model_dump() == p.model_dump()


def test_uncommitted_actual_report_is_invalidated_by_identical_revision(tmp_path, monkeypatch):
    m = start(tmp_path, monkeypatch)
    captured = []

    def defer(pid, r, **kwargs):
        captured.append(r.model_copy(deep=True))
        raise RuntimeError("deferred commit")

    with monkeypatch.context() as mp:
        mp.setattr(m, "record_verification", defer)
        with pytest.raises(RuntimeError, match="deferred commit"):
            tools.verify_solution("project")
    old = captured[0]
    assert old.verdict == "PASS"
    m.add_candidates("project", [candidate()])
    raw = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification(
            "project", old, expected_snapshot=m.get_project_snapshot("project")[1]
        )
    assert raw == (tmp_path / "project.json").read_bytes()


def test_boolean_generation_never_folds_with_integer_on_disk(tmp_path, monkeypatch):
    start(tmp_path, monkeypatch)
    evaluate()
    finalize()
    path = tmp_path / "project.json"
    raw = json.loads(path.read_bytes())
    assert raw["verification_generation"] == 1
    raw["verification"]["verification_binding"]["generation"] = True
    path.write_text(json.dumps(raw), encoding="utf8")
    p = ProjectStateManager(tmp_path).get_project("project")
    assert p.verification is None and p.stage is not TaskmasterStage.COMPLETED


def test_nonselected_conditional_pass_is_not_current_authority(tmp_path, monkeypatch):
    from supra_agentic.models import bind_verification_report

    m = start(tmp_path, monkeypatch)
    m.add_candidates("project", [candidate("selected", score=0.9), candidate("other", score=0.1)])
    p, token = m.get_project_snapshot("project")
    r = bind_verification_report(
        p, VerificationReport(candidate_id="other", verdict="CONDITIONAL_PASS")
    )
    before = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError):
        m.record_verification("project", r, expected_snapshot=token)
    assert before == (tmp_path / "project.json").read_bytes()


def test_initial_unverified_posture_avoids_new_persisted_fields(tmp_path):
    m = ProjectStateManager(tmp_path)
    m.create_project("objective", "project")
    raw = json.loads((tmp_path / "project.json").read_bytes())
    assert not {"candidate_revision", "verification_generation", "verification_observation"} & set(
        raw
    )


def test_same_revision_clone_different_project_cannot_replay_uncommitted_report(
    tmp_path, monkeypatch
):
    m = start(tmp_path, monkeypatch)
    captured = []

    def defer(pid, r, **kwargs):
        captured.append(r.model_copy(deep=True))
        raise RuntimeError("defer")

    with monkeypatch.context() as mp:
        mp.setattr(m, "record_verification", defer)
        with pytest.raises(RuntimeError):
            tools.verify_solution("project")
    old = captured[0]
    p = m.get_project_snapshot("project")[0]
    # Simulate cloned persisted content with identical timestamps and revision,
    # not a fresh project whose distinct UUID independently prevents replay.
    data = p.model_dump()
    data["project_id"] = "other"
    path = tmp_path / "other.json"
    path.write_text(json.dumps(data), encoding="utf8")
    raw = path.read_bytes()
    with pytest.raises(ValueError):
        m.record_verification("other", old, expected_snapshot=m.get_project_snapshot("other")[1])
    assert raw == path.read_bytes()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_legacy_negative_observation_must_be_finite_json(tmp_path, monkeypatch, value):
    m = start(tmp_path, monkeypatch)
    before = (tmp_path / "project.json").read_bytes()
    r = VerificationReport(candidate_id="candidate", verdict="FAIL", evidence=[{"value": value}])
    with pytest.raises(ValueError):
        m.record_verification("project", r)
    assert before == (tmp_path / "project.json").read_bytes()


def test_runner_does_not_treat_unbound_live_pass_as_completion_authority(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from supra_agentic import runner

    m = ProjectStateManager(tmp_path)
    monkeypatch.setattr(tools, "state_manager", m)
    monkeypatch.setattr(runner, "state_manager", m)
    decompose = runner.decompose_objective
    monkeypatch.setattr(
        runner, "decompose_objective", lambda **kwargs: decompose(**kwargs, invariants=["rollback"])
    )
    executor = runner.restricted_python_executor

    def tamper(**kwargs):
        result = executor(**kwargs)
        p = m.get_project(kwargs["project_id"])
        assert p.verification and p.verification.verdict == "PASS"
        p.verification.rationale = "tampered after evaluation"
        return result

    monkeypatch.setattr(runner, "restricted_python_executor", tamper)
    obj = runner.TaskmasterRunner.__new__(runner.TaskmasterRunner)
    obj.agent = SimpleNamespace(provider_name="fixture")
    p = obj.run_golden_path("fixture", project_id="project", use_model=False)
    assert p.stage is TaskmasterStage.BLOCKED
    assert p.verification is None
    assert p.verification_observation is not None
    assert "NOT_EVALUATED" in p.checkpoints[-1].evidence_summary
