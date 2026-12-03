"""Strict GET must work hot and after restart, with real persisted delivery."""

import json

from fastapi.testclient import TestClient
from supra_agentic import service, tools
from supra_agentic.state import ProjectStateManager
from test_f52_delivery_integrity import prepared, valid_hash


def test_completed_strict_http_read_hot_cold_and_tampered(tmp_path, monkeypatch):
    manager, _, _ = prepared(tmp_path)
    monkeypatch.setattr(service, "state_manager", manager)
    monkeypatch.setattr(tools, "state_manager", manager)
    monkeypatch.setenv("SUPRA_API_TOKEN", "f52-test-token")
    issued = tools.record_checkpoint("project", "Title", "Summary")["final_deliverable"]
    path = tmp_path / "project.json"
    raw = path.read_bytes()
    url = "/api/v1/projects/project?artifact_only=true"
    with TestClient(service.app, headers={"Authorization": "Bearer f52-test-token"}) as client:
        response = client.get(url)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["artifact_read_contract"] == "supra-artifact-read/1"
        assert payload["status_source"] == "PERSISTED_STATE"
        assert payload["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
        assert payload["completion_status"] == "COMPLETED"
        assert payload["secure_sandbox_status"] == "RESTRICTED_BOUND_PASS_NOT_ISOLATED"
        assert payload["scientific_status"] == "NOT_VALIDATED"
        assert payload["posture"]["final_output"] == issued
        assert valid_hash(payload["posture"]["final_output"])
        cold = ProjectStateManager(tmp_path)
        monkeypatch.setattr(service, "state_manager", cold)
        assert client.get(url).json() == payload
        client.get("/api/v1/projects/project")  # populate cold cache
        assert client.get(url).json() == payload
        assert path.read_bytes() == raw
        data = json.loads(raw)
        data["final_output"]["title"] = "tampered"
        path.write_text(json.dumps(data), encoding="utf-8")
        assert client.get(url).status_code == 409
