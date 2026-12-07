"""Exports distinguish an absent assessment from a measured zero."""
import pytest
from fastapi.testclient import TestClient

from supra_agentic import service
from supra_agentic.models import StrategyCandidate
from supra_agentic.state import ProjectStateManager


@pytest.mark.parametrize("measured", [False, True])
def test_export_scores_preserve_absence_and_real_zero(tmp_path, monkeypatch, measured):
    store = ProjectStateManager(tmp_path)
    store.create_project("Objective for an isolated export", "fixture")
    if measured:
        store.add_candidates("fixture", [
            StrategyCandidate(candidate_id="option", pathway_name="Option",
                              paradigm_type="CONSERVATIVE", hypothesis="Neutral",
                              feasibility_score=0.0, divergence_score=0.0),
        ])
    # Use a second state manager to exercise the durable read rather than a live fixture object.
    monkeypatch.setattr(service, "state_manager", ProjectStateManager(tmp_path))
    monkeypatch.setenv("SUPRA_API_TOKEN", "test-token")
    with TestClient(service.app, headers={"Authorization": "Bearer test-token"}) as client:
        md = client.get("/api/v1/export/dossier/fixture")
        html = client.get("/api/v1/export/dossier/html/fixture")
    assert md.status_code == html.status_code == 200
    assert md.json()["project_id"] == "fixture"
    label = "0.00" if measured else "NOT_EVALUATED"
    assert f"**Feasibility:** {label} | **Divergence:** {label}" in md.json()["markdown_dossier"]
    assert f"<strong>Feasibility:</strong> {label} | <strong>Divergence:</strong> {label}" in html.text
    assert "**Scope:** `NOT_EVALUATED`" in md.json()["markdown_dossier"]
    assert "NOT_VALIDATED" in md.json()["markdown_dossier"] and "NOT_VALIDATED" in html.text
