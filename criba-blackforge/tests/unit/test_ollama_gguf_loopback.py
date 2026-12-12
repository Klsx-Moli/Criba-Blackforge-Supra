"""Real sockets to an ephemeral fake server; not Ollama or model execution."""

from __future__ import annotations

import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from criba import ollama_gguf_import as importer


@pytest.mark.parametrize("existing_blob", (False, True))
def test_import_uses_only_expected_loopback_routes_and_sends_exact_bytes(
    tmp_path,
    monkeypatch,
    existing_blob,
):
    raw = b"GGUF" + b"\0" * (2 * 1024 * 1024 + 39)
    path = tmp_path / "En USB y con Ñ.GGUF"
    path.write_bytes(raw)
    model = "criba-local:import-fixture"
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    blob_path = "/api/blobs/" + digest
    state = {"ready": False, "blob": existing_blob}
    requests = []

    class LocalFixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def record(self):
            assert "Authorization" not in self.headers
            requests.append((self.command, self.path))

        def respond(self, status, value=None, *, write=True):
            encoded = json.dumps(value).encode() if value is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            if write:
                self.wfile.write(encoded)

        def do_GET(self):
            self.record()
            if self.path == "/api/version":
                self.respond(200, {"version": "0.15.0"})
                return
            if self.path != "/api/tags":
                self.respond(404)
                return
            self.respond(
                200, {"models": [{"name": model, "model": model}] if state["ready"] else []}
            )

        def do_HEAD(self):
            self.record()
            self.respond(200 if self.path == blob_path and state["blob"] else 404, write=False)

        def do_POST(self):
            self.record()
            assert "Transfer-Encoding" not in self.headers
            size = int(self.headers["Content-Length"])
            body = self.rfile.read(size)
            if self.path == blob_path:
                assert size == len(raw) and body == raw
                state["blob"] = True
                self.respond(201)
            elif self.path == "/api/create":
                assert state["blob"] and json.loads(body) == {
                    "model": model,
                    "files": {"model.gguf": digest},
                    "stream": False,
                }
                state["ready"] = True
                self.respond(200, {"status": "success"})
            else:
                self.respond(404)

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalFixture) as server:
        monkeypatch.setattr(importer, "_PORT", server.server_port)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            assert importer.import_gguf(path, model) == model
        finally:
            server.shutdown()
            worker.join(timeout=3)
    assert requests == [("GET", "/api/version"), ("GET", "/api/tags"), ("HEAD", blob_path)] + (
        [] if existing_blob else [("POST", blob_path)]
    ) + [("GET", "/api/tags"), ("POST", "/api/create"), ("GET", "/api/tags")]
    assert path.read_bytes() == raw
