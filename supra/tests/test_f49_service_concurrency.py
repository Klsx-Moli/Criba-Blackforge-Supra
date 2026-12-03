"""Real ASGI POST boundary with a controlled preflight race; no provider I/O."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

from fastapi.testclient import TestClient
from supra_agentic import runner as runner_module
from supra_agentic import service
from supra_agentic.runner import TaskmasterRunner
from supra_agentic.state import ProjectStateManager


def test_two_posts_passing_preflight_still_consume_only_one_inference(tmp_path, monkeypatch):
    manager = ProjectStateManager(tmp_path)
    monkeypatch.setattr(service, "state_manager", manager)
    monkeypatch.setattr(runner_module, "state_manager", manager)
    for key in ("SUPRA_API_TOKEN", "SUPRA_REQUIRE_AUTH", "K_SERVICE"):
        monkeypatch.delenv(key, raising=False)
    preflight_race = Barrier(2, timeout=10)
    calls = []

    def generate(prompt):
        calls.append(prompt)
        return SimpleNamespace(model="fixture", text="fixture", tool_calls=[])

    def construct(**_kwargs):
        # This constructor is called AFTER replay preflight, which must
        # therefore have returned no existing project in both requests.
        preflight_race.wait()
        runner = TaskmasterRunner.__new__(TaskmasterRunner)
        runner.agent = SimpleNamespace(provider_name="fixture")
        runner.generate = generate
        return runner

    def stop(**_kwargs):
        raise RuntimeError("synthetic stop before deterministic stages")

    monkeypatch.setattr(service, "TaskmasterRunner", construct)
    monkeypatch.setattr(runner_module, "decompose_objective", stop)

    def request(objective):
        with TestClient(service.app) as client:
            return client.post(
                "/api/v1/projects",
                json={
                    "objective": objective,
                    "project_id": "same",
                    "use_model": True,
                },
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(request, ["first objective", "second objective"]))
    assert sorted(r.status_code for r in responses) == [409, 500]
    assert len(calls) == 1
    assert manager.get_project("same").objective == calls[0]
