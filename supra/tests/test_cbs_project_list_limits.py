"""A bound private LIST response is not a storage-scan limit."""
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from supra_agentic.service import app, state_manager


@pytest.fixture
def local_read(monkeypatch):
    for name in ("K_SERVICE", "SUPRA_API_TOKEN", "SUPRA_REQUIRE_AUTH"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(("query", "limit"), [("", 20), ("?limit=1", 1), ("?limit=50", 50)])
def test_valid_limit_preserves_storage_diagnostics(local_read, query, limit):
    project = Mock()
    project.model_dump.return_value = {"id": "p"}
    errors = [{"error": "diagnostic", "project_id": "p_bad"}]
    with patch.object(state_manager, "list_projects_with_errors",
                      return_value=([project], errors)) as listing:
        response = TestClient(app).get(f"/api/v1/projects{query}")
    assert response.status_code == 200
    assert response.json() == {
        "status": "success", "count": 1, "projects": [{"id": "p"}],
        "storage_errors": errors,
    }
    listing.assert_called_once_with(limit=limit)


@pytest.mark.parametrize("value", ["", "0", "-1", "51", "999", "1.5", "no", "１２"])
def test_invalid_limit_never_reads_project_state(local_read, value):
    with patch.object(state_manager, "list_projects_with_errors") as listing:
        response = TestClient(app).get("/api/v1/projects", params={"limit": value})
    assert response.status_code == 422
    listing.assert_not_called()


def test_private_read_authority_precedes_malformed_limit(local_read, monkeypatch):
    monkeypatch.setenv("SUPRA_API_TOKEN", "local-test-value")
    with patch.object(state_manager, "list_projects_with_errors") as listing:
        response = TestClient(app).get("/api/v1/projects?limit=invalid")
    assert response.status_code == 401
    listing.assert_not_called()


def test_repeated_limit_is_ambiguous(local_read):
    with patch.object(state_manager, "list_projects_with_errors") as listing:
        response = TestClient(app).get("/api/v1/projects?limit=1&limit=2")
    assert response.status_code == 422
    listing.assert_not_called()


def test_openapi_still_exposes_numeric_bound_for_clients():
    schema = app.openapi()["paths"]["/api/v1/projects"]["get"]["parameters"][0]["schema"]
    assert schema == {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}
