"""Real state, persisted delivery integrity and strict readback regressions."""

import hashlib
import json
from copy import deepcopy

import pytest
from supra_agentic.models import TaskmasterStage
from supra_agentic.state import ProjectStateManager
from test_f51_candidate_authority import candidate, decomposition, execution, report, seeded


def sign(payload):
    data = deepcopy(payload)
    data["audit_sha256"] = hashlib.sha256(
        json.dumps(data, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    return data


def valid_hash(data):
    data = deepcopy(data)
    digest = data.pop("audit_sha256", None)
    return (
        isinstance(digest, str)
        and digest
        == hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
    )


def prepared(tmp_path):
    manager, cand, attempt, gen = seeded(tmp_path, completed=False)
    manager.record_restricted_execution("project", execution(cand, attempt, gen))
    payload = sign(
        {
            "workflow_status": "COMPLETED",
            "title": "Entrega ñ",
            "verification_verdict": "PASS",
            "restricted_execution_status": "BOUND_PASS",
            "restricted_execution_identity_bound": True,
            "derived_execution_state_revalidated": True,
            "scientific_status": "NOT_VALIDATED",
            "details": {"items": [1, True, "€"]},
        }
    )
    return manager, cand, payload


def assert_hot_cold(manager, tmp_path):
    p = manager.get_project("project")
    hot, source, status, err = manager.get_project_with_provenance("project", artifact_only=True)
    assert (source, status, err) == ("PERSISTED_STATE", "VERIFIED_FROM_ARTIFACT", None)
    assert hot.model_dump() == p.model_dump()
    assert manager.get_project_with_provenance("project")[2] == "MATCHES_CACHE"
    cold = ProjectStateManager(tmp_path)
    q = cold.get_project("project")
    assert q.model_dump() == p.model_dump()
    assert (
        cold.get_project_with_provenance("project", artifact_only=True)[2]
        == "VERIFIED_FROM_ARTIFACT"
    )
    return q


def test_legacy_shaped_completion_with_missing_derived_field_is_readable(tmp_path):
    manager, _, payload = prepared(tmp_path)
    payload.pop("derived_execution_state_revalidated")
    payload.pop("audit_sha256")
    payload = sign(payload)
    p = manager.complete_project("project", payload)
    assert p.stage == TaskmasterStage.COMPLETED
    q = assert_hot_cold(manager, tmp_path)
    assert q.final_output_original == payload and valid_hash(q.final_output_original)
    assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"
    assert "audit_sha256" not in q.final_output


def test_new_canonical_completion_retains_exact_hash(tmp_path):
    manager, _, payload = prepared(tmp_path)
    p = manager.complete_project("project", payload)
    assert p.final_output == payload
    assert p.final_output_original == payload
    assert p.final_output_integrity_status == "MATCHES_ORIGINAL"
    q = assert_hot_cold(manager, tmp_path)
    assert valid_hash(q.final_output)
    assert q.final_output == payload
    payload["details"]["items"].append("caller mutation")
    assert valid_hash(p.final_output_original)
    assert valid_hash(p.final_output)
    assert_hot_cold(manager, tmp_path)


@pytest.mark.parametrize(
    "transition",
    ["candidate", "decomposition", "attempt", "verification", "block", "fail", "new_pass"],
)
def test_transition_preserves_original_but_never_reuses_hash_for_changed_view(tmp_path, transition):
    manager, cand, payload = prepared(tmp_path)
    manager.complete_project("project", payload)
    if transition == "candidate":
        manager.add_candidates("project", [candidate(hypothesis="new")])
    elif transition == "decomposition":
        manager.update_decomposition("project", decomposition("integrity"))
    elif transition == "attempt":
        manager.issue_restricted_execution_attempt("project")
    elif transition == "verification":
        manager.record_verification("project", report().model_copy(update={"verdict": "FAIL"}))
    elif transition == "block":
        manager.block_project("project", "blocked")
    elif transition == "fail":
        manager.fail_project("project", "failed")
    else:
        a, g = manager.issue_restricted_execution_attempt("project")
        manager.record_restricted_execution("project", execution(cand, a, g))
    q = assert_hot_cold(manager, tmp_path)
    assert q.final_output_original == payload and valid_hash(q.final_output_original)
    assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"
    if transition == "block":
        assert q.final_output is None
    else:
        assert q.final_output["workflow_status"] == "EVIDENCE_INVALIDATED"
        assert "audit_sha256" not in q.final_output


def test_legacy_reload_captures_original_before_revalidation(tmp_path):
    manager, _, payload = prepared(tmp_path)
    payload.pop("derived_execution_state_revalidated")
    payload.pop("audit_sha256")
    payload = sign(payload)
    manager.complete_project("project", payload)
    path = tmp_path / "project.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["final_output"] = payload
    raw.pop("final_output_original", None)
    raw.pop("final_output_integrity_status", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    before = path.read_bytes()
    cold = ProjectStateManager(tmp_path)
    q = cold.get_project("project")
    assert q.final_output_original == payload and valid_hash(q.final_output_original)
    assert "audit_sha256" not in q.final_output
    assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"
    assert (
        cold.get_project_with_provenance("project", artifact_only=True)[2]
        == "VERIFIED_FROM_ARTIFACT"
    )
    assert path.read_bytes() == before  # read-only migration


@pytest.mark.parametrize("field", ["final_output_original", "final_output"])
def test_real_divergence_not_normalized_away(tmp_path, field):
    manager, _, payload = prepared(tmp_path)
    manager.complete_project("project", payload)
    path = tmp_path / "project.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[field]["title"] = "tampered"
    assert valid_hash(raw["final_output_original"]) is (field == "final_output")
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert (
        manager.get_project_with_provenance("project", artifact_only=True)[2]
        == "DIVERGES_FROM_CACHE"
    )
    q = ProjectStateManager(tmp_path).get_project("project")
    assert "audit_sha256" not in q.final_output
    if field == "final_output_original":
        assert q.final_output_integrity_status == "ORIGINAL_HASH_MISMATCH"
    else:
        assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"


@pytest.mark.parametrize("digest", ["f" * 64, "", None, True])
def test_invalid_hash_at_completion_rolls_back(tmp_path, digest):
    manager, _, payload = prepared(tmp_path)
    p = manager.get_project("project")
    before = p.model_dump()
    disk = (tmp_path / "project.json").read_bytes()
    payload["audit_sha256"] = digest
    with pytest.raises(ValueError, match="audit_sha256"):
        manager.complete_project("project", payload)
    assert p.model_dump() == before
    assert (tmp_path / "project.json").read_bytes() == disk


def test_corrupted_legacy_hash_never_fabricates_replacement(tmp_path):
    manager, _, payload = prepared(tmp_path)
    manager.complete_project("project", payload)
    path = tmp_path / "project.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    payload["title"] = "legacy changed"
    raw["final_output"] = payload
    raw.pop("final_output_original", None)
    raw.pop("final_output_integrity_status", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    q = ProjectStateManager(tmp_path).get_project("project")
    assert q.final_output_original == payload
    assert q.final_output_integrity_status == "ORIGINAL_HASH_MISMATCH"
    assert "audit_sha256" not in q.final_output


def test_failed_persist_preserves_signed_delivery_and_view(tmp_path, monkeypatch):
    manager, _, payload = prepared(tmp_path)
    p = manager.complete_project("project", payload)
    before = p.model_dump()
    disk = (tmp_path / "project.json").read_bytes()

    def fail(_):
        raise OSError("injected")

    monkeypatch.setattr(manager, "_persist_project", fail)
    with pytest.raises(OSError, match="injected"):
        manager.add_candidates("project", [candidate("new")])
    assert p.model_dump() == before
    assert (tmp_path / "project.json").read_bytes() == disk
    assert_hot_cold(manager, tmp_path)


def test_producer_checkpoint_returns_exact_persisted_delivery(tmp_path, monkeypatch):
    from supra_agentic import tools

    manager, _, _ = prepared(tmp_path)
    monkeypatch.setattr(tools, "state_manager", manager)
    result = tools.record_checkpoint(
        "project", "Entrega Ω", "resumen", provider_metadata={"text": "例"}
    )
    delivery = result["final_deliverable"]
    assert valid_hash(delivery)
    assert delivery["derived_execution_state_revalidated"] is True
    assert delivery["scientific_status"] == "NOT_VALIDATED"
    p = assert_hot_cold(manager, tmp_path)
    assert delivery == p.final_output == p.final_output_original
    assert p.final_output_integrity_status == "MATCHES_ORIGINAL"


def test_producer_nonfinite_metadata_cannot_create_checksum(tmp_path, monkeypatch):
    from supra_agentic import tools

    manager, _, _ = prepared(tmp_path)
    monkeypatch.setattr(tools, "state_manager", manager)
    before = manager.get_project("project").model_dump()
    with pytest.raises(ValueError):
        tools.record_checkpoint(
            "project", "title", "summary", provider_metadata={"value": float("nan")}
        )
    assert manager.get_project("project").model_dump() == before


def test_corrupted_derived_view_cannot_regain_hash_during_reload(tmp_path):
    manager, _, payload = prepared(tmp_path)
    manager.complete_project("project", payload)
    path = tmp_path / "project.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["final_output"]["restricted_execution_status"] = "BOUND_FAIL"
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert (
        manager.get_project_with_provenance("project", artifact_only=True)[2]
        == "DIVERGES_FROM_CACHE"
    )
    q = ProjectStateManager(tmp_path).get_project("project")
    assert q.final_output["restricted_execution_status"] == "BOUND_PASS"
    assert "audit_sha256" not in q.final_output
    assert q.final_output_original == payload
    assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"


def test_alternate_valid_digest_does_not_replace_original(tmp_path):
    manager, _, payload = prepared(tmp_path)
    manager.complete_project("project", payload)
    path = tmp_path / "project.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["final_output"]["title"] = "different valid content"
    raw["final_output"].pop("audit_sha256")
    raw["final_output"] = sign(raw["final_output"])
    assert valid_hash(raw["final_output"])
    path.write_text(json.dumps(raw), encoding="utf-8")
    q = ProjectStateManager(tmp_path).get_project("project")
    assert "audit_sha256" not in q.final_output
    assert q.final_output_original == payload
    assert q.final_output_integrity_status == "VIEW_DIFFERS_FROM_ORIGINAL"


def test_unsigned_legacy_completion_preserves_opaque_document(tmp_path):
    manager, _, _ = prepared(tmp_path)
    document = {"deliverable": "legacy opaque document", "audit_hash": "legacy field"}
    p = manager.complete_project("project", document)
    q = assert_hot_cold(manager, tmp_path)
    assert q.final_output == document
    raw = json.loads((tmp_path / "project.json").read_text())
    assert "final_output_original" not in raw
    assert "final_output_integrity_status" not in raw
    assert q.final_output_original is None
    assert q.final_output_integrity_status == "UNSIGNED"
    assert p.final_output == q.final_output


def test_producer_return_does_not_alias_persisted_payload(tmp_path, monkeypatch):
    from supra_agentic import tools

    manager, _, _ = prepared(tmp_path)
    monkeypatch.setattr(tools, "state_manager", manager)
    result = tools.record_checkpoint(
        "project", "title", "summary", provider_metadata={"items": [1]}
    )
    result["final_deliverable"]["model_assistance"]["items"].append("changed")
    p = assert_hot_cold(manager, tmp_path)
    assert p.final_output["model_assistance"]["items"] == [1]
    assert valid_hash(p.final_output)


def test_no_delivery_keeps_legacy_artifact_schema(tmp_path):
    manager = ProjectStateManager(tmp_path)
    manager.create_project("objective", "project")
    for stage in ("received", "blocked"):
        if stage == "blocked":
            manager.block_project("project", "no delivery")
        raw = json.loads((tmp_path / "project.json").read_text())
        assert "final_output_original" not in raw
        assert "final_output_integrity_status" not in raw
        p = assert_hot_cold(manager, tmp_path)
        assert p.final_output_integrity_status == "ABSENT"


def test_original_snapshot_does_not_alias_live_view(tmp_path):
    manager, _, payload = prepared(tmp_path)
    p = manager.complete_project("project", payload)
    p.final_output["details"]["items"].append("external mutation")
    assert p.final_output_original == payload
    assert valid_hash(p.final_output_original)
    assert (
        manager.get_project_with_provenance("project", artifact_only=True)[2]
        == "DIVERGES_FROM_CACHE"
    )


def test_producer_rejects_snapshot_when_execution_finishes_between_snapshot_and_commit(
    tmp_path, monkeypatch
):
    """F53: the previous F52 interleaving must now reject the stale delivery."""
    from supra_agentic import tools

    manager, cand, attempt, generation = seeded(tmp_path, completed=False)
    monkeypatch.setattr(tools, "state_manager", manager)
    complete = manager.complete_project

    def finish_execution_then_complete(pid, payload, **kwargs):
        manager.record_restricted_execution(pid, execution(cand, attempt, generation))
        return complete(pid, payload, **kwargs)

    monkeypatch.setattr(manager, "complete_project", finish_execution_then_complete)
    with pytest.raises(ValueError, match="snapshot"):
        tools.record_checkpoint("project", "title", "summary")
    p = assert_hot_cold(manager, tmp_path)
    assert p.stage == TaskmasterStage.RESTRICTED_EXECUTION_VERIFIED
    assert p.final_output is None and p.final_output_original is None
    # Fresh retry must describe the actual current evidence and retain its hash.
    monkeypatch.setattr(manager, "complete_project", complete)
    delivery = tools.record_checkpoint("project", "title", "summary")["final_deliverable"]
    assert delivery["restricted_execution_status"] == "BOUND_PASS"
    assert valid_hash(delivery)
    assert assert_hot_cold(manager, tmp_path).final_output == delivery


def test_digest_bearing_tuple_is_normalized_to_json_without_changing_digest(tmp_path):
    manager, _, payload = prepared(tmp_path)
    payload.pop("audit_sha256")
    payload["details"]["items"] = (1, 2)
    payload = sign(payload)
    manager.complete_project("project", payload)
    q = assert_hot_cold(manager, tmp_path)
    assert q.final_output_original["details"]["items"] == [1, 2]
    assert q.final_output["audit_sha256"] == payload["audit_sha256"]
    assert valid_hash(q.final_output)


def test_digest_that_changes_under_json_key_normalization_is_rejected(tmp_path):
    manager, _, payload = prepared(tmp_path)
    payload.pop("audit_sha256")
    payload["details"] = {2: "two", 10: "ten"}
    payload = sign(payload)
    p = manager.get_project("project")
    before = p.model_dump()
    disk = (tmp_path / "project.json").read_bytes()
    with pytest.raises(ValueError, match="canonical JSON"):
        manager.complete_project("project", payload)
    assert p.model_dump() == before
    assert (tmp_path / "project.json").read_bytes() == disk
