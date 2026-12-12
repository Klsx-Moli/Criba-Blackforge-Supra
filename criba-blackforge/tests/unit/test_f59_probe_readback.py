"""Exercise the probe's real Python readback logic without claiming Qt execution."""
from __future__ import annotations

import ast
import hashlib
import http.client
import json
import os
import re
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any

import pytest

PROJECT = "astram2a1b2c3d4e5"
PATH = Path(__file__).resolve().parents[2] / "shadow_ui/shadow_bundle_probe.py"


@pytest.fixture
def probe_code():
    # The complete module requires Qt. These functions only use Python and
    # the explicit UI protocol. Extract their actual bodies, not rewrites.
    tree = ast.parse(PATH.read_text(encoding="utf-8"), filename=str(PATH))
    reader = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_read_project")
    probe = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                 and node.name == "BundleProbe")
    validator = next(node for node in probe.body if isinstance(node, ast.FunctionDef)
                     and node.name == "validate_project")
    module = ast.Module(body=[reader, validator], type_ignores=[])
    namespace = {"Any": Any, "urllib": urllib, "http": http, "json": json, "hashlib": hashlib,
                 "os": os, "re": re}
    exec(compile(module, str(PATH), "exec"), namespace)
    return namespace


@pytest.fixture
def endpoint(monkeypatch):
    receipt = {"receipt_scope": "PLANNED_DISCRIMINANT_PROTOCOL_ONLY",
               "execution_status": "NOT_EXECUTED", "scientific_status": "NOT_VALIDATED",
               "criba_dossier_id": "fixture", "criba_candidate_id": "synthetic"}
    payload = {"project_id": PROJECT, "artifact_read_contract": "supra-artifact-read/1",
               "status_source": "PERSISTED_STATE",
               "persisted_artifact_status": "VERIFIED_FROM_ARTIFACT",
               "persisted_artifact_error_kind": None,
               "posture": {"project_id": PROJECT, "criba_dossier_receipt": receipt}}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            if payload.get("fixture_redirect") and self.path != "/unexpected":
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    addr = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("SUPRA_ENDPOINT", addr)
    try:
        yield addr, payload, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize(
    "bad", [None, "top_id", "posture_id", "contract", "cache", "diverges", "error"]
)
def test_strict_http_identity_and_durability(probe_code, endpoint, bad):
    addr, payload, calls = endpoint
    if bad == "top_id":
        payload["project_id"] = "foreign"
    elif bad == "posture_id":
        payload["posture"]["project_id"] = "foreign"
    elif bad == "contract":
        payload.pop("artifact_read_contract")
    elif bad == "cache":
        payload["status_source"] = "IN_PROCESS_MEMORY_CACHE"
    elif bad == "diverges":
        payload["persisted_artifact_status"] = "DIVERGES_FROM_CACHE"
    elif bad == "error":
        payload["persisted_artifact_error_kind"] = "INCOMPATIBLE_SCHEMA"
    if bad is None:
        assert probe_code["_read_project"](addr, PROJECT) == payload
    else:
        with pytest.raises(RuntimeError, match="requested durable artifact"):
            probe_code["_read_project"](addr, PROJECT)
    assert calls == [f"/api/v1/projects/{PROJECT}?artifact_only=true"]


@pytest.mark.parametrize(
    "bad", [None, "identity", "receipt", "changed", "missing", "outside", "hidden_tab", "side"]
)
def test_probe_file_binding_and_presentation_protocol(probe_code, endpoint, tmp_path, bad):
    _, payload, _ = endpoint
    store = tmp_path / "supra_state"
    store.mkdir()
    path = store / f"{PROJECT}.json"
    raw = json.loads(json.dumps(payload["posture"]))
    if bad == "identity":
        raw["project_id"] = "other"
    if bad == "receipt":
        raw["criba_dossier_receipt"]["criba_dossier_id"] = "other"
    if bad != "missing":
        path.write_text(json.dumps(raw), encoding="utf-8")
    if bad == "changed":
        original = probe_code["_read_project"]

        def change_during_read(*args):
            result = original(*args)
            path.write_bytes(path.read_bytes() + b"\n")
            return result

        probe_code["_read_project"] = change_during_read
    output = SimpleNamespace(isVisibleTo=lambda _win: True)
    tabs = SimpleNamespace(indexOf=lambda _output: 3, isTabVisible=lambda _i: bad != "hidden_tab",
                           currentWidget=lambda: output)
    title, side = object(), SimpleNamespace(text=lambda: "SUPRA actual: blocked · NOT_VALIDATED")
    win = SimpleNamespace(
        refs={"ideaTitle": title, "ideaEstadoChip": SimpleNamespace(isVisibleTo=lambda _win: True)},
        candidates=SimpleNamespace(output_tabs=tabs, supra_output=output),
        candidates_scroll=object(), right_panel_scroll=object(),
        right_panel=SimpleNamespace(supra_result_status=side),
    )
    # Deliberately synthetic geometry. Real QRect measurements are a separate Qt gate.
    def measure(_scroll, label):
        visible = not (bad == "outside" and label is title or bad == "side" and label is side)
        return {"center_visible": visible}

    probe = SimpleNamespace(home=tmp_path, window=win, report={}, viewport_measurement=measure)
    if bad is None:
        probe_code["validate_project"](probe, PROJECT, restoring=False)
        assert probe.report["artifact_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert probe.report["status_in_viewport"] and probe.report["side_status_in_viewport"]
    else:
        with pytest.raises(RuntimeError):
            probe_code["validate_project"](probe, PROJECT, restoring=False)
        if bad in {"outside", "side", "hidden_tab"}:
            assert "center_geometry" in probe.report and "side_geometry" in probe.report


def test_readback_rejects_redirect_before_contacting_second_path(probe_code, endpoint):
    addr, payload, calls = endpoint
    payload["fixture_redirect"] = True
    with pytest.raises(RuntimeError):
        probe_code["_read_project"](addr, PROJECT)
    assert calls == [f"/api/v1/projects/{PROJECT}?artifact_only=true"]


def test_readback_rejects_bad_project_path_before_contact(probe_code, endpoint):
    addr, _, calls = endpoint
    with pytest.raises(RuntimeError):
        probe_code["_read_project"](addr, "../other")
    assert calls == []


def test_readback_rejects_endpoint_with_path_before_contact(probe_code, endpoint):
    addr, _, calls = endpoint
    with pytest.raises(RuntimeError):
        probe_code["_read_project"](addr + "/wrong", PROJECT)
    assert calls == []
