"""F62: local model transport and fail-closed type gate."""

from __future__ import annotations

import json
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from criba import model_runtime
from criba.integrations.supra_client import SupraClient, SupraClientConfig
from criba.model_config import ModelProfile

from scripts import check_mypy_baseline as gate


@contextmanager
def _http_server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    b'{"status":"healthy","service":"supra","version":"1"}'
                    if self.path == "/health"
                    else b'{"ok": true}'
                )

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", seen
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)


@pytest.fixture
def server():
    with _http_server() as running:
        yield running


def test_local_runtime_rejects_redirect_before_second_request(server):
    url, seen = server
    with pytest.raises(model_runtime.ModelRuntimeError):
        model_runtime._http_json(url + "/redirect")
    assert seen == ["/redirect"]


def test_local_runtime_does_not_use_environment_proxy(server, monkeypatch):
    url, seen = server
    # Separate loopback destinations; a proxy must never receive local model traffic.
    monkeypatch.setenv("http_proxy", url)
    monkeypatch.setenv("HTTP_PROXY", url)
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("NO_PROXY", "")
    with _http_server() as (target, target_seen):
        assert model_runtime._http_json(target + "/models") == {"ok": True}
        assert target_seen == ["/models"]
    assert seen == []


def test_transport_rejects_non_http_before_open(tmp_path):
    f = tmp_path / "not-a-model.json"
    f.write_text(json.dumps({"ok": True}))
    with pytest.raises(model_runtime.ModelRuntimeError):
        model_runtime._http_json(f.as_uri())


@pytest.mark.parametrize(
    "endpoint", ["http://127.0.0.1:0", "http://[bad", "http://127.0.0.1:65536"]
)
def test_invalid_endpoint_is_runtime_error(endpoint):
    with pytest.raises(model_runtime.ModelRuntimeError):
        model_runtime._local_endpoint(ModelProfile(endpoint=endpoint))


@pytest.mark.parametrize(
    "output",
    [
        "mypy: error: invalid configuration\n",
        "src/criba/a.py:1:2: error: bad type  [assignment]\nFound 1 error in 1 file\n",
        "Found 1 error in 1 file (checked 1 source file)\n",
        "",
    ],
)
def test_type_gate_cannot_pass_unparsed_failure(monkeypatch, output):
    monkeypatch.setattr(
        gate.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, output)
    )
    assert gate.main() != 0


def test_type_gate_preserves_clean_exit(monkeypatch):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a, 0, "Success: no issues found in 1 source file\n"
        ),
    )
    assert gate.main() == 0


@pytest.mark.parametrize("extra, expected", [("", 0), ("mypy: error: another failure\n", 1)])
def test_type_gate_only_allows_accounted_legacy_debt(monkeypatch, tmp_path, extra, expected):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "fingerprints": [
                    {
                        "path": "src/criba/a.py",
                        "code": "assignment",
                        "message": "bad type",
                        "count": 1,
                    },
                ]
            }
        )
    )
    monkeypatch.setattr(gate, "BASELINE", baseline)
    output = "src/criba/a.py:1:2: error: bad type  [assignment]\n" + extra
    output += "Found 1 error in 1 file (checked 1 source file)\n"
    monkeypatch.setattr(
        gate.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, output)
    )
    assert gate.main() == expected


def test_local_supra_health_bypasses_proxy_and_keeps_real_destination(server, monkeypatch):
    proxy, proxy_seen = server
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("NO_PROXY", "")
    with _http_server() as (target, target_seen):
        with SupraClient(SupraClientConfig(endpoint=target, timeout=2)) as client:
            assert client.health().service == "supra"
        assert target_seen == ["/health"]
    assert proxy_seen == []
