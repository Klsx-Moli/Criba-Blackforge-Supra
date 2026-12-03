"""F50: scope must survive retries, direct tool calls and malformed arguments."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from supra_agentic import runner as runner_module
from supra_agentic import tools as tools_module
from supra_agentic.runner import TaskmasterRunner
from supra_agentic.state import ProjectStateManager


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    monkeypatch.setattr(runner_module, "state_manager", manager)
    monkeypatch.setattr(tools_module, "state_manager", manager)
    return manager


def structured(manager):
    p = manager.create_project("Scope sentinel", project_id="scope")
    tools_module.decompose_objective(p.project_id, objective=p.objective)
    return p.project_id


@pytest.mark.parametrize("history", [False, True])
def test_feedback_without_disruptive_permission_is_read_only(isolated, tmp_path, history):
    pid = structured(isolated)
    tools_module.synthesize_strategy(pid, allow_disruptive=history)
    path = tmp_path / f"{pid}.json"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="disruptive"):
        tools_module.synthesize_strategy(pid, allow_disruptive=False, error_feedback="retry")
    assert path.read_bytes() == before


@pytest.mark.parametrize("value", ["false", "true", 0, 1, None, []])
def test_tool_requires_boolean_scope(isolated, tmp_path, value):
    pid = structured(isolated)
    path = tmp_path / f"{pid}.json"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="allow_disruptive"):
        tools_module.synthesize_strategy(pid, allow_disruptive=value)
    assert path.read_bytes() == before


@pytest.mark.parametrize("value", ["false", 0, None])
def test_runner_rejects_invalid_scope_before_reserving(isolated, tmp_path, monkeypatch, value):
    runner = TaskmasterRunner.__new__(TaskmasterRunner)
    runner.agent = SimpleNamespace(provider_name="fixture")
    monkeypatch.setattr(runner, "generate", lambda *_a, **_k: pytest.fail("unexpected inference"))
    with pytest.raises(ValueError, match="allow_disruptive"):
        runner.run_golden_path(
            "fixture", project_id="invalid", use_model=False, allow_disruptive=value
        )
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("failure", ["passed", "identity_bound"])
def test_runner_retry_does_not_expand_scope(isolated, monkeypatch, allowed, failure):
    runner = TaskmasterRunner.__new__(TaskmasterRunner)
    runner.agent = SimpleNamespace(provider_name="fixture")
    monkeypatch.setattr(runner, "generate", lambda *_a, **_k: pytest.fail("unexpected inference"))
    # Run actual synthesis; isolate verification/execution so retry is forced.
    original = tools_module.synthesize_strategy
    seen = []
    attempts = []

    def synth(**kwargs):
        attempts.append(kwargs["allow_disruptive"])
        result = original(**kwargs)
        seen.append(
            (
                kwargs["allow_disruptive"],
                kwargs.get("error_feedback"),
                [c["paradigm_type"] for c in result["candidates"]],
            )
        )
        return result

    calls = []

    def restricted(**_kwargs):
        calls.append(1)
        result = {"passed": True, "identity_bound": True, "output_log": "forced failure"}
        if len(calls) == 1:
            result[failure] = False
        return {"restricted_execution_result": result}

    monkeypatch.setattr(runner_module, "synthesize_strategy", synth)
    monkeypatch.setattr(runner_module, "verify_solution", lambda **_kw: None)
    monkeypatch.setattr(runner_module, "restricted_python_executor", restricted)
    p = runner.run_golden_path(
        "fixture", project_id="retry", use_model=False, allow_disruptive=allowed, max_retries=2
    )
    assert len(calls) == (2 if allowed else 1)
    assert len(seen) == (2 if allowed else 1)
    assert attempts == [allowed] * (2 if allowed else 1)
    assert all(flag is allowed for flag, _, _ in seen)
    if allowed:
        assert seen[1][1] == "forced failure"
        assert "DISRUPTIVE" in seen[1][2]
        # Verification stub never establishes PASS, so success must not be claimed.
        assert p.stage.value == "BLOCKED"
    else:
        assert all("DISRUPTIVE" not in types for _, _, types in seen)
        assert all(c.paradigm_type != "DISRUPTIVE" for c in p.candidates)
        assert p.stage.value == "FAILED"


def test_no_feedback_and_false_replaces_legacy_disruptive_candidates(isolated):
    pid = structured(isolated)
    tools_module.synthesize_strategy(pid, allow_disruptive=True)
    result = tools_module.synthesize_strategy(pid, allow_disruptive=False)
    assert {c["paradigm_type"] for c in result["candidates"]} == {"CONSERVATIVE", "ORTHOGONAL"}
    assert result["self_correction_applied"] is False


def test_true_feedback_preserves_real_disruptive_label(isolated):
    pid = structured(isolated)
    tools_module.synthesize_strategy(pid, allow_disruptive=True)
    result = tools_module.synthesize_strategy(pid, allow_disruptive=True, error_feedback="retry")
    assert result["candidates"][0]["paradigm_type"] == "DISRUPTIVE"
    assert result["self_correction_applied"] is True
