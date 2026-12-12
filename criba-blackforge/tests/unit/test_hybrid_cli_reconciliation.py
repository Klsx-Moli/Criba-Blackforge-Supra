from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from criba import cli, hybrid, model_config, model_runtime


@pytest.mark.parametrize("error,expected", [(None, 0), ("pipeline failed", 3)])
def test_hybrid_cli_passes_database_reasoning_and_status(
    monkeypatch, tmp_path, capsys, error, expected
):
    db = tmp_path / "intended.sqlite3"
    calls = []

    def fake(packet, **kwargs):
        calls.append((packet, kwargs))
        return hybrid.HybridResult(error=error)

    monkeypatch.setattr(hybrid, "run_hybrid", fake)
    status = cli.main([
        "--database", str(db), "hybrid", "--query", "Organizar una biblioteca",
        "--reasoning", "deep",
    ])
    sent, kwargs = calls[0]
    assert sent["original_query"] == "Organizar una biblioteca"
    assert kwargs["storage"].path == db
    assert kwargs["reasoning"] == "deep"
    assert kwargs["enhance_semantics"] is False
    assert status == expected
    assert json.loads(capsys.readouterr().out)["error"] == error


@pytest.mark.parametrize("override,effective", [(None, "fast"), ("deep", "deep")])
def test_synthesis_honors_reasoning_without_mutating_the_profile(
    monkeypatch, tmp_path, override, effective
):
    profile = model_config.ModelProfile(reasoning="fast")
    settings = SimpleNamespace(enabled=True, active_profile=lambda: profile)
    seen = []
    monkeypatch.setattr(model_config, "load_model_settings", lambda: settings)
    monkeypatch.setattr(model_runtime, "ensure_profile_available", lambda p, **kw: seen.append(p.reasoning))
    monkeypatch.setattr(model_runtime, "_generate_once", lambda p, *_: (
        seen.append(p.reasoning) or '{"executive_summary":"Known","next_seeds":[]}'
    ))
    result = hybrid.HybridResult(final_recommendation="Organizar una biblioteca")
    orchestrator = hybrid.HybridOrchestrator(
        storage=hybrid.Storage(tmp_path / "offline.sqlite3"), reasoning=override,
    )
    orchestrator._enhance_with_model(result)
    assert seen == [effective, effective]
    assert profile.reasoning == "fast"
    assert result.semantic_metadata["status"] == "ok"
