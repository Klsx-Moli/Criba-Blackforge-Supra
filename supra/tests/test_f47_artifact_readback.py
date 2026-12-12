"""F47: explicit disk reads preserve normal cache semantics and authority."""

import json

import pytest
from fastapi.testclient import TestClient
from supra_agentic import service
from supra_agentic.state import ProjectStateManager


@pytest.fixture
def stored(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    monkeypatch.setattr(service, "state_manager", manager)
    monkeypatch.setenv("SUPRA_API_TOKEN", "f47-synthetic-token")
    posture = manager.create_project("Check durable read semantics", "f47-project")
    with TestClient(service.app, headers={"Authorization": "Bearer f47-synthetic-token"}) as client:
        yield manager, posture, tmp_path / "f47-project.json", client


def test_artifact_read_is_real_and_does_not_change_cache(stored):
    manager, posture, path, client = stored
    raw = path.read_bytes()
    normal = client.get("/api/v1/projects/f47-project").json()
    assert "artifact_read_contract" not in normal
    assert normal["status_source"] == "IN_PROCESS_MEMORY_CACHE"
    assert normal["persisted_artifact_status"] == "MATCHES_CACHE"
    for _ in range(3):
        strict = client.get("/api/v1/projects/f47-project", params={"artifact_only": "true"})
        assert strict.status_code == 200, strict.text
        assert strict.json()["artifact_read_contract"] == "supra-artifact-read/1"
        assert strict.json()["status_source"] == "PERSISTED_STATE"
        assert strict.json()["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
        assert strict.json()["posture"] == normal["posture"]
    assert manager._projects["f47-project"] is posture
    assert path.read_bytes() == raw
    assert (
        client.get("/api/v1/projects/f47-project").json()["status_source"]
        == "IN_PROCESS_MEMORY_CACHE"
    )


@pytest.mark.parametrize(
    "damage,status", [("missing", 404), ("corrupt", 500), ("divergent", 409), ("foreign", 500)]
)
def test_artifact_read_rejects_invalid_disk_even_with_healthy_cache(stored, damage, status):
    manager, posture, path, client = stored
    if damage == "missing":
        path.unlink()
    elif damage == "corrupt":
        path.write_text("{", encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        if damage == "divergent":
            data["objective"] = "Different valid objective"
        else:
            data["project_id"] = "foreign-project"
        path.write_text(json.dumps(data), encoding="utf-8")
    response = client.get("/api/v1/projects/f47-project", params={"artifact_only": "true"})
    assert response.status_code == status, response.text
    assert manager._projects["f47-project"] is posture
    assert (
        client.get("/api/v1/projects/f47-project").json()["status_source"]
        == "IN_PROCESS_MEMORY_CACHE"
    )


def test_cold_artifact_read_does_not_populate_cache(stored):
    manager, _, _, client = stored
    manager._projects.clear()
    response = client.get("/api/v1/projects/f47-project", params={"artifact_only": "true"})
    assert response.status_code == 200
    assert response.json()["status_source"] == "PERSISTED_STATE"
    assert not manager._projects


@pytest.mark.parametrize(
    "tail",
    [
        ', "objective": "Check durable read semantics"}',
        ', "unknown": NaN}',
        ', "unknown": 1e999}',
    ],
)
def test_cold_artifact_rejects_ambiguous_json(stored, tail):
    manager, _, path, client = stored
    raw = path.read_text(encoding="utf-8").rstrip()
    path.write_text(raw[:-1] + tail, encoding="utf-8")
    manager._projects.clear()
    response = client.get("/api/v1/projects/f47-project", params={"artifact_only": "true"})
    assert response.status_code == 500
    assert response.json()["kind"] == "CORRUPT_JSON"
    assert not manager._projects


def test_artifact_read_keeps_existing_auth_boundary(stored):
    _, _, _, client = stored
    response = client.get(
        "/api/v1/projects/f47-project?artifact_only=true", headers={"Authorization": "Bearer wrong"}
    )
    assert response.status_code == 401
