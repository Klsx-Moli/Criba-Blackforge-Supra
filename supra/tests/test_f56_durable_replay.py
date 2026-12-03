"""Durable read/replay boundaries; synthetic fixture, no real provider calls."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from supra_agentic import runner, service, tools
from supra_agentic.state import (
    DuplicateProjectError,
    ProjectStateManager,
    StaleProjectSnapshotError,
)
from test_f55_durable_write_cas import _candidate, _decomposition

PID = "project"


def _bind(monkeypatch, manager):
    for module in (service, runner, tools):
        monkeypatch.setattr(module, "state_manager", manager)
    monkeypatch.setenv("SUPRA_API_TOKEN", "f52-test-token")
    monkeypatch.setenv("SUPRA_USE_MODEL", "false")


def _request(project_id=PID):
    dossier = {
        "dossier_id": "fixture-dossier",
        "candidate_id": "fixture-candidate",
        "claim_id": "fixture-claim",
        "protocol_version": "sha256:" + "a" * 64,
        "mechanism_version": "sha256:" + "b" * 64,
        "problema": "fixture problem",
        "hipotesis": "fixture hypothesis",
        "mecanismo": "fixture mechanism",
        "estado": "SUPRA_EJECUCION_PENDIENTE",
        "prueba_discriminante": {
            k: "fixture " + k
            for k in (
                "afirmacion_decisiva",
                "alternativa_explicativa",
                "intervencion_prueba",
                "observable",
                "resultado_favorable_mecanismo",
                "resultado_favorable_alternativa",
                "regla_decision",
                "condicion_fracaso",
            )
        },
    }
    return {
        "objective": "fixture objective",
        "project_id": project_id,
        "use_model": False,
        "criba_dossier": dossier,
        "criba_integration_version": "criba-supra/1",
        "criba_payload_fingerprint": service._criba_payload_fingerprint(
            service.CribaDossierRequest.model_validate(dossier)
        ),
    }


def _seed(tmp_path, monkeypatch, *, stage="COMPLETED", pid=PID):
    manager = ProjectStateManager(tmp_path)
    _bind(monkeypatch, manager)
    req = service.CreateProjectRequest.model_validate(_request(pid))
    receipt = service._criba_dossier_receipt(
        req.criba_dossier,
        integration_version=req.criba_integration_version,
        payload_fingerprint=req.criba_payload_fingerprint,
        request_fingerprint=service._criba_request_fingerprint(req),
    )
    manager.create_project(req.objective, pid, criba_dossier_receipt=receipt)
    manager.update_decomposition(pid, _decomposition())
    manager.add_candidates(pid, [_candidate()])
    if stage == "COMPLETED":
        tools.verify_solution(pid)
        tools.restricted_python_executor(pid, fuzz_iterations=1)
        tools.record_checkpoint(pid, "title", "summary")
    elif stage == "BLOCKED":
        manager.block_project(pid, "fixture blocked")
    elif stage == "FAILED":
        manager.fail_project(pid, "fixture failure")
    assert manager.get_project(pid).stage.value == stage
    return manager


def _client():
    return TestClient(service.app, headers={"Authorization": "Bearer f52-test-token"})


def _forbid_runner(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("replay must be resolved before runner construction")

    monkeypatch.setattr(service, "TaskmasterRunner", forbidden)


@pytest.mark.parametrize("stage,status", [("COMPLETED", 200), ("BLOCKED", 200), ("FAILED", 500)])
def test_exact_durable_replay_hot_and_cold_never_rewrites(tmp_path, monkeypatch, stage, status):
    manager = _seed(tmp_path, monkeypatch, stage=stage)
    _forbid_runner(monkeypatch)
    path = tmp_path / f"{PID}.json"
    raw = path.read_bytes()
    with _client() as client:
        hot = client.post("/api/v1/projects", json=_request())
        assert hot.status_code == status, hot.text
        assert hot.json()["idempotent_replay"] is True
        assert hot.json()["stage"] == stage
        fresh = ProjectStateManager(tmp_path)
        _bind(monkeypatch, fresh)
        cold = client.post("/api/v1/projects", json=_request())
        assert cold.status_code == status, cold.text
        assert cold.json() == hot.json()
        assert path.read_bytes() == raw
        assert fresh._projects == {}  # replay did not silently cache or rebase
        assert fresh._write_bases == {}
        assert manager.get_project(PID).stage.value == stage


@pytest.mark.parametrize(
    "change,expected",
    [("revision", 409), ("deleted", 409), ("corrupt", 500), ("identity", 500), ("duplicate", 500)],
)
def test_replay_never_serves_cached_terminal_when_artifact_unavailable(
    tmp_path, monkeypatch, change, expected
):
    manager = _seed(tmp_path, monkeypatch)
    _forbid_runner(monkeypatch)
    path = tmp_path / f"{PID}.json"
    original = path.read_bytes()
    if change == "revision":
        ProjectStateManager(tmp_path).add_candidates(PID, [_candidate("new")])
    elif change == "deleted":
        path.unlink()
    elif change == "corrupt":
        path.write_bytes(b"not-json")
    elif change == "duplicate":
        path.write_bytes(b'{"objective":"duplicate",' + original[1:])
    else:
        data = json.loads(original)
        data["project_id"] = "foreign"
        path.write_text(json.dumps(data), encoding="utf-8")
    raw = path.read_bytes() if path.exists() else None
    old_base = manager._write_bases[PID]
    with _client() as client:
        response = client.post("/api/v1/projects", json=_request())
        assert response.status_code == expected, response.text
        assert not response.json().get("idempotent_replay", False)
        diag = client.get(f"/api/v1/projects/{PID}")
        assert diag.status_code == 200
        assert diag.json()["status_source"] == "IN_PROCESS_MEMORY_CACHE"
        assert diag.json()["persisted_artifact_status"] != "MATCHES_CACHE"
        if change == "revision":
            _bind(monkeypatch, ProjectStateManager(tmp_path))
            cold = client.post("/api/v1/projects", json=_request())
            assert cold.status_code == 409  # actual newer nonterminal state
    assert manager._write_bases[PID] == old_base
    assert (path.read_bytes() if path.exists() else None) == raw


@pytest.mark.parametrize(
    "path", ["/api/v1/export/dossier/project", "/api/v1/export/dossier/html/project"]
)
@pytest.mark.parametrize("change,expected", [("revision", 409), ("deleted", 409), ("corrupt", 500)])
def test_export_refuses_stale_or_missing_artifact_but_diagnostic_get_remains(
    tmp_path, monkeypatch, path, change, expected
):
    _seed(tmp_path, monkeypatch)
    artifact = tmp_path / f"{PID}.json"
    with _client() as client:
        assert client.get(path).status_code == 200
        if change == "revision":
            ProjectStateManager(tmp_path).add_candidates(PID, [_candidate("new")])
        elif change == "deleted":
            artifact.unlink()
        else:
            artifact.write_bytes(b"not-json")
        raw = artifact.read_bytes() if artifact.exists() else None
        assert client.get(path).status_code == expected
        assert client.get(f"/api/v1/projects/{PID}").status_code == 200
        assert (artifact.read_bytes() if artifact.exists() else None) == raw


def test_duplicate_race_after_preflight_rechecks_disk(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch)
    path = tmp_path / f"{PID}.json"
    # Deliberately simulate a preflight that saw a missing ID before creation;
    # the duplicate handler must not replay a different, stale cached state.
    monkeypatch.setattr(service, "_idempotent_replay_response", lambda req: None)

    class RacingRunner:
        def __init__(self, **kwargs):
            pass

        def run_golden_path(self, **kwargs):
            ProjectStateManager(tmp_path).add_candidates(PID, [_candidate("winner")])
            raise DuplicateProjectError("fixture duplicate race")

    monkeypatch.setattr(service, "TaskmasterRunner", RacingRunner)
    with _client() as client:
        response = client.post("/api/v1/projects", json=_request())
        assert response.status_code == 409, response.text
    assert manager.get_project(PID).stage.value == "COMPLETED"
    assert ProjectStateManager(tmp_path).get_project(PID).selected_candidate.hypothesis == "winner"
    assert json.loads(path.read_bytes())["selected_candidate"]["hypothesis"] == "winner"


@pytest.mark.parametrize("url", ["/api/v1/examples/quick-run", "/api/v1/demo/quick-run"])
def test_quick_run_duplicate_cannot_replay_stale_snapshot(tmp_path, monkeypatch, url):
    pid = "example-quick-run"
    manager = _seed(tmp_path, monkeypatch, pid=pid, stage="BLOCKED")

    def duplicate(**kwargs):
        raise DuplicateProjectError("fixture duplicate")

    monkeypatch.setattr(service, "taskmaster_runner", SimpleNamespace(run_golden_path=duplicate))
    ProjectStateManager(tmp_path).add_candidates(pid, [_candidate("new")])
    with _client() as client:
        assert client.post(url).status_code == 409
    assert manager.get_project(pid).stage.value == "BLOCKED"


def test_list_reports_divergence_without_evicting_or_rebasing(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch)
    manager.create_project("healthy", "healthy")
    base = manager._write_bases[PID]
    ProjectStateManager(tmp_path).add_candidates(PID, [_candidate("new")])
    with _client() as client:
        body = client.get("/api/v1/projects").json()
    assert {p["project_id"] for p in body["projects"]} == {PID, "healthy"}
    assert body["storage_errors"] == [
        {
            "project_id": PID,
            "error": "PERSISTED_ARTIFACT_DIVERGES_FROM_CACHE",
            "kind": "DIVERGES_FROM_CACHE",
        }
    ]
    assert manager._write_bases[PID] == base
    with pytest.raises(StaleProjectSnapshotError):
        manager.block_project(PID, "stale")


def test_durable_read_of_cold_missing_id_permits_creation(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    _bind(monkeypatch, manager)
    real_runner = runner.TaskmasterRunner.__new__(runner.TaskmasterRunner)
    real_runner.agent = SimpleNamespace(provider_name="fixture")
    monkeypatch.setattr(service, "TaskmasterRunner", lambda **kwargs: real_runner)
    with _client() as client:
        first = client.post("/api/v1/projects", json=_request())
        assert first.status_code == 201, first.text
        receipt = first.json()["posture"]["criba_dossier_receipt"]
        assert receipt["execution_status"] == "NOT_EXECUTED"
        assert receipt["scientific_status"] == "NOT_VALIDATED"
        raw = (tmp_path / f"{PID}.json").read_bytes()
        _forbid_runner(monkeypatch)
        again = client.post("/api/v1/projects", json=_request())
        assert again.status_code == 200, again.text
        assert again.json()["idempotent_replay"] is True
        different = dict(_request(), objective="changed objective")
        assert client.post("/api/v1/projects", json=different).status_code == 409
        assert (tmp_path / f"{PID}.json").read_bytes() == raw


def test_durable_read_is_detached_and_does_not_change_base(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch)
    raw = (tmp_path / f"{PID}.json").read_bytes()
    base = manager._write_bases[PID]
    result = manager.get_project_for_durable_read(PID)
    result.objective = "changed caller copy"
    assert manager.get_project(PID).objective == "fixture objective"
    assert manager._write_bases[PID] == base
    assert (tmp_path / f"{PID}.json").read_bytes() == raw


@pytest.mark.parametrize(
    "source,artifact",
    [
        ("IN_PROCESS_MEMORY_CACHE", "VERIFIED_FROM_ARTIFACT"),
        ("PERSISTED_STATE", "MATCHES_CACHE"),
        ("PERSISTED_STATE", "UNVERIFIABLE"),
    ],
)
def test_durable_read_checks_both_provenance_channels(tmp_path, monkeypatch, source, artifact):
    manager = _seed(tmp_path, monkeypatch)
    posture = manager.get_project(PID)
    monkeypatch.setattr(
        manager, "get_project_with_provenance", lambda *a, **k: (posture, source, artifact, None)
    )
    with pytest.raises(StaleProjectSnapshotError):
        manager.get_project_for_durable_read(PID)


def test_listing_dangling_symlink_is_one_unreadable_error(tmp_path, monkeypatch):
    manager = _seed(tmp_path, monkeypatch)
    path = tmp_path / f"{PID}.json"
    path.unlink()
    try:
        path.symlink_to(tmp_path / "absent.bin")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable in this environment")
    _, errors = manager.list_projects_with_errors()
    assert len(errors) == 1
    assert errors[0]["project_id"] == PID
    assert errors[0]["kind"] == "UNREADABLE"


def test_durable_exports_and_replay_still_require_authorization(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    _forbid_runner(monkeypatch)
    with TestClient(service.app) as client:
        assert client.post("/api/v1/projects", json=_request()).status_code == 401
        assert client.get("/api/v1/export/dossier/project").status_code == 401
        assert client.get("/api/v1/export/dossier/html/project").status_code == 401


@pytest.mark.parametrize(
    "change,kind",
    [
        ("revision", "DIVERGES_FROM_CACHE"),
        ("deleted", "MISSING_ARTIFACT"),
        ("corrupt", "CORRUPT_JSON"),
        ("none", None),
    ],
)
def test_mcp_listing_preserves_storage_diagnostics(tmp_path, monkeypatch, change, kind):
    from supra_agentic import mcp_handler

    manager = _seed(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_handler, "state_manager", manager)
    manager.create_project("healthy", "healthy")
    path = tmp_path / f"{PID}.json"
    if change == "revision":
        ProjectStateManager(tmp_path).add_candidates(PID, [_candidate("new")])
    elif change == "deleted":
        path.unlink()
    elif change == "corrupt":
        path.write_bytes(b"not-json")
    response = mcp_handler.handle_mcp_jsonrpc_request(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "resources/read",
            "params": {"uri": "supra://state/active-projects"},
        }
    )
    body = json.loads(response["result"]["contents"][0]["text"])
    assert body["active_count"] == 2
    assert {p["project_id"] for p in body["projects"]} == {PID, "healthy"}
    assert [e["kind"] for e in body["storage_errors"]] == ([kind] if kind else [])
