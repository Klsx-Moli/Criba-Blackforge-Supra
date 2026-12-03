"""Startup smoke validates its own modest contract, not GUI acceptance."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_shadow_windows.py"
spec = importlib.util.spec_from_file_location("f60_smoke_under_test", SCRIPT)
assert spec is not None and spec.loader is not None
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

TRACE = ["main:entered", "lock:True", "paths:wired", "supra:ready", "qt:application",
         "qt:window-created", "qt:window-shown visible=True minimized=False winid=42",
         "qt:restore-started"]


@pytest.mark.parametrize("missing", range(len(TRACE)))
def test_every_phase_required(missing):
    assert smoke.assess_startup_trace(TRACE[:missing] + TRACE[missing+1:], True)["status"] == "STARTUP_SMOKE_FAIL"


@pytest.mark.parametrize("bad", ["qt:window-shown visible=True minimized=False winid=0",
                                "qt:window-shown visible=True minimized=False winid=-1",
                                "qt:window-shown visible=TrueXYZ minimized=False winid=42",
                                "qt:window-shown visible=True minimized=FalseXYZ winid=42",
                                "qt:window-shown visible=True minimized=False",
                                "qt:window-shown visible=True minimized=False winid=nan"])
def test_window_receipt_has_exact_flags_and_positive_id(bad):
    trace = TRACE[:6] + [bad] + TRACE[7:]
    assert smoke.assess_startup_trace(trace, True)["status"] == "STARTUP_SMOKE_FAIL"


@pytest.mark.parametrize("trace", [TRACE[::-1], TRACE[:1] + ["lock:False"] + TRACE[1:],
                                   TRACE + TRACE, TRACE[:2] + TRACE[3:5] + [TRACE[2]] + TRACE[5:]])
def test_incoherent_or_multiple_startups_rejected(trace):
    assert smoke.assess_startup_trace(trace, True)["status"] == "STARTUP_SMOKE_FAIL"


def test_success_remains_smoke_only():
    result = smoke.assess_startup_trace(TRACE, True)
    assert result["status"] == "STARTUP_SMOKE_PASS"
    assert result["desktop_visual_acceptance"] == result["exe_functional_end_to_end_acceptance"] == "NOT_VERIFIED"
    assert smoke.assess_startup_trace(TRACE, False)["status"] == "STARTUP_SMOKE_FAIL"


@pytest.mark.parametrize("after", ["ok", "error", "duplicate", "exit", "missing"])
def test_survival_reobserves_trace_error_and_isolates_probe(tmp_path, monkeypatch, after):
    from types import SimpleNamespace
    exe = tmp_path / "CribaShadow.exe"
    exe.touch()
    observed = {}
    class Process:
        code = None
        def poll(self):
            return self.code
        def terminate(self):
            self.code = 0
        def wait(self, timeout):
            return self.code
        def kill(self):
            self.code = 1
    process = Process()
    def launch(_args, *, cwd, env):
        observed.update(env=env)
        home = Path(env["CRIBASHADOW_HOME"])
        path = home / "logs" / "launcher-startup.log"
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(TRACE), encoding="utf-8")
        observed["path"] = path
        return process
    def sleep(seconds):
        assert seconds == 1.0
        path = observed["path"]
        if after == "error":
            path.with_name("launcher-error.log").write_text("fatal dialog", encoding="utf-8")
        elif after == "duplicate":
            path.write_text("\n".join(TRACE + TRACE), encoding="utf-8")
        elif after == "exit":
            process.code = 3
        elif after == "missing":
            path.unlink()
    monkeypatch.setattr(smoke, "os", SimpleNamespace(name="nt", environ={
        "CRIBASHADOW_HOME": "real-profile", "SUPRA_ENDPOINT": "external", "QT_QPA_PLATFORM": "offscreen",
        "CRIBASHADOW_BUNDLE_PROBE": "journey"}))
    monkeypatch.setattr(smoke.subprocess, "Popen", launch)
    monkeypatch.setattr(smoke, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=sleep))
    report = smoke.smoke(exe)
    env = observed["env"]
    assert env["CRIBASHADOW_HOME"] != "real-profile"
    assert not {"SUPRA_ENDPOINT", "QT_QPA_PLATFORM", "CRIBASHADOW_BUNDLE_PROBE"} & env.keys()
    assert report["status"] == ("STARTUP_SMOKE_PASS" if after == "ok" else "STARTUP_SMOKE_FAIL")
    assert report["launcher_error_observed"] == (after == "error")
    assert report["desktop_visual_acceptance"] == "NOT_VERIFIED"
