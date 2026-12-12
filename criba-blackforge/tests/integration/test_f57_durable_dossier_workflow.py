"""F57: recovered local dossiers require explicit durable readback.

Uses the real CRIBA client and workflow with an in-memory local dossier store
and httpx.MockTransport. No provider, GUI, or user's profile is accessed.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace

import httpx
import pytest

from criba.dossier_workflow import Bindings, DossierWorkflow, WorkflowError
from criba.integrations.supra_client import SupraClient, SupraClientConfig, _dossier_payload_fingerprint

PID = "workflow-fixture"
DOSSIER = {
    "dossier_id": "fixture-dossier", "candidate_id": "fixture-candidate",
    "claim_id": "fixture-claim", "mechanism_version": "sha256:" + "a" * 64,
    "protocol_version": "sha256:" + "b" * 64,
    "estado": "SUPRA_EJECUCION_PENDIENTE", "problema": "fixture problem",
    "hipotesis": "fixture hypothesis", "mecanismo": "fixture mechanism",
}
RECEIPT = {
    "receipt_scope": "PLANNED_DISCRIMINANT_PROTOCOL_ONLY", "execution_status": "NOT_EXECUTED",
    "scientific_status": "NOT_VALIDATED", "integration_version": "criba-supra/1",
    "payload_fingerprint": _dossier_payload_fingerprint(DOSSIER),
    "criba_dossier_id": DOSSIER["dossier_id"], "criba_candidate_id": DOSSIER["candidate_id"],
    **{k: DOSSIER[k] for k in ("claim_id", "mechanism_version", "protocol_version")},
}


def _payload(**changes):
    return {
        "status": "blocked", "completion_status": "BLOCKED", "workflow_status": "BLOCKED",
        "verification_status": "FAIL", "scientific_status": "NOT_VALIDATED",
        "stage": "BLOCKED", "project_id": PID, "status_source": "PERSISTED_STATE",
        "persisted_artifact_status": "VERIFIED_FROM_ARTIFACT", "persisted_artifact_error_kind": None,
        "artifact_read_contract": "supra-artifact-read/1",
        "posture": {"project_id": PID, "stage": "BLOCKED", "criba_dossier_receipt": copy.deepcopy(RECEIPT)},
        **changes,
    }


def _bindings(loads):
    def load(identifier):
        loads.append(identifier)
        return copy.deepcopy(DOSSIER) if identifier == DOSSIER["dossier_id"] else None
    return Bindings(
        prepare=lambda *_args: copy.deepcopy(DOSSIER), save=lambda _: None,
        load=load, fingerprint=_dossier_payload_fingerprint,
        objective=lambda _: "fixture objective", project_id=SupraClient.validate_project_id,
    )


def _client(requests, *, strict=None, listing=None, ordinary=None):
    def handler(request):
        requests.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy", "service": "supra", "version": "test"})
        if request.url.path == "/api/v1/projects":
            return httpx.Response(200, json=listing)
        assert request.url.path == f"/api/v1/projects/{PID}"
        if request.url.params.get("artifact_only") == "true":
            return httpx.Response(strict[0], json=strict[1]) if strict else httpx.Response(200, json=_payload())
        return httpx.Response(200, json=ordinary if ordinary is not None else _payload())
    return SupraClient(SupraClientConfig(endpoint="http://fixture.invalid"), transport=httpx.MockTransport(handler))


def test_recover_and_export_use_strict_read_not_memory_projection():
    requests, loads = [], []
    with _client(requests, ordinary=_payload(status_source="IN_PROCESS_MEMORY_CACHE", persisted_artifact_status="MATCHES_CACHE")) as client:
        workflow = DossierWorkflow(client, bindings=_bindings(loads))
        assert workflow.recover(PID).dossier == DOSSIER
        package = workflow.export_bundle(PID)
        assert package["dossier"] == DOSSIER
        assert package["snapshot_is_live_authority_after_import"] is False
        assert package["remote_snapshot"]["status_source"] == "PERSISTED_STATE"
    reads = [r for r in requests if r[1] == f"/api/v1/projects/{PID}"]
    assert reads == [("GET", f"/api/v1/projects/{PID}", {"artifact_only": "true"})] * 2
    assert loads == [DOSSIER["dossier_id"]] * 2


@pytest.mark.parametrize("status", [404, 409, 500])
@pytest.mark.parametrize("operation", ["recover", "export_bundle"])
def test_strict_read_failure_never_falls_back_to_cached_success(status, operation):
    requests, loads = [], []
    with _client(requests, strict=(status, {"detail": "fixture durable failure"})) as client:
        workflow = DossierWorkflow(client, bindings=_bindings(loads))
        with pytest.raises(WorkflowError, match="SUPRA_READ_FAILED") as exc:
            getattr(workflow, operation)(PID)
        assert exc.value.diagnostics()["http_status"] == status
    assert loads == []
    assert requests[-1] == ("GET", f"/api/v1/projects/{PID}", {"artifact_only": "true"})
    assert len(requests) == 2


@pytest.mark.parametrize("marker", [None, "supra-artifact-read/0", ""])
def test_strict_read_requires_acknowledgement(marker):
    requests, loads = [], []
    with _client(requests, strict=(200, _payload(artifact_read_contract=marker))) as client:
        with pytest.raises(WorkflowError, match="SUPRA_READ_FAILED"):
            DossierWorkflow(client, bindings=_bindings(loads)).recover(PID)
    assert not loads


@pytest.mark.parametrize("source,artifact,kind", [
    ("IN_PROCESS_MEMORY_CACHE", "MATCHES_CACHE", None),
    ("IN_PROCESS_MEMORY_CACHE", "DIVERGES_FROM_CACHE", None),
    ("IN_PROCESS_MEMORY_CACHE", "MISSING", None),
    ("IN_PROCESS_MEMORY_CACHE", "UNVERIFIABLE", "CORRUPT_JSON"),
    ("PERSISTED_STATE", "UNVERIFIABLE", "INCOMPATIBLE_SCHEMA"),
    ("PERSISTED_STATE", "VERIFIED_FROM_ARTIFACT", "CORRUPT_JSON"),
    (None, "VERIFIED_FROM_ARTIFACT", None),
    ("PERSISTED_STATE", None, None),
    (None, None, None),
])
def test_direct_binding_never_reads_local_history_without_durable_provenance(source, artifact, kind):
    loads = []
    workflow = DossierWorkflow(bindings=_bindings(loads))
    local, code, _ = workflow.bind_local(_payload(status_source=source, persisted_artifact_status=artifact, persisted_artifact_error_kind=kind))
    assert local is None and code == "REMOTE_DURABILITY_UNCONFIRMED"
    assert loads == []


@pytest.mark.parametrize("changes", [{"status_source": "IN_PROCESS_MEMORY_CACHE", "persisted_artifact_status": "MATCHES_CACHE"}, {"persisted_artifact_error_kind": "CORRUPT_JSON"}, {"status_source": None}])
def test_legacy_adapter_must_explicitly_return_durable_provenance(changes):
    loads = []
    adapter = SimpleNamespace(config=SimpleNamespace(endpoint="http://legacy.invalid"), health=lambda: {"status": "healthy"}, get_project=lambda _: _payload(**changes))
    with pytest.raises(WorkflowError, match="REMOTE_DURABILITY_UNCONFIRMED"):
        DossierWorkflow(adapter, bindings=_bindings(loads)).recover(PID)
    assert not loads


def test_legacy_adapter_verified_read_remains_compatible():
    loads = []
    adapter = SimpleNamespace(config=SimpleNamespace(endpoint="http://legacy.invalid"), health=lambda: {"status": "healthy"}, get_project=lambda _: _payload())
    assert DossierWorkflow(adapter, bindings=_bindings(loads)).recover(PID).dossier == DOSSIER


@pytest.mark.parametrize("errors", [[{"project_id": "damaged", "error": "CORRUPT_JSON"}], None, {}, "", False])
@pytest.mark.parametrize("projects", [[], [{"project_id": PID}]])
def test_latest_does_not_hide_storage_errors_or_invalid_diagnostics(errors, projects):
    requests, loads = [], []
    listing = {"status": "success", "count": len(projects), "projects": projects, "storage_errors": errors}
    with _client(requests, listing=listing) as client:
        with pytest.raises(WorkflowError, match="LIST_STORAGE_UNCONFIRMED"):
            DossierWorkflow(client, bindings=_bindings(loads)).recover_latest()
    assert loads == []
    assert [r[1] for r in requests] == ["/health", "/api/v1/projects"]


@pytest.mark.parametrize("projects", [[], [{"project_id": PID}]])
def test_missing_list_storage_diagnostics_is_not_a_healthy_listing(projects):
    requests, loads = [], []
    with _client(requests, listing={"status": "success", "count": len(projects), "projects": projects}) as client:
        with pytest.raises(WorkflowError, match="LIST_STORAGE_UNCONFIRMED"):
            DossierWorkflow(client, bindings=_bindings(loads)).recover_latest()
    assert loads == []


@pytest.mark.parametrize("projects", [[], [{"project_id": PID}]])
def test_healthy_latest_listing_remains_functional(projects):
    requests, loads = [], []
    with _client(requests, listing={"status": "success", "count": len(projects), "projects": projects, "storage_errors": []}) as client:
        result = DossierWorkflow(client, bindings=_bindings(loads)).recover_latest()
    assert result.project_id == (PID if projects else None)
    assert result.dossier == (DOSSIER if projects else None)


@pytest.mark.parametrize("receipt,expected", [({**RECEIPT, "criba_dossier_id": ""}, "RECEIPT_IDENTITY_INVALID"), ({**RECEIPT, "execution_status": "EXECUTED"}, "RECEIPT_SCOPE_MISMATCH"), ({**RECEIPT, "payload_fingerprint": "sha256:" + "f" * 64}, "PAYLOAD_MISMATCH")])
def test_existing_receipt_boundaries_remain(receipt, expected):
    loads = []
    payload = _payload()
    payload["posture"]["criba_dossier_receipt"] = receipt
    local, code, _ = DossierWorkflow(bindings=_bindings(loads)).bind_local(payload)
    assert local is None and code == expected
