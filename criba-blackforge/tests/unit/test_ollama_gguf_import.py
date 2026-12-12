"""Fake-HTTP tests. No Ollama service or model is started."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from criba import ollama_gguf_import as importer

_TAG = "criba-local:import-012345"
_CONTENT = b"GGUF" + b"\1" * 100
_DIGEST = "sha256:" + hashlib.sha256(_CONTENT).hexdigest()
_BLOB = "/api/blobs/" + _DIGEST
_VERSION = ("GET", "/api/version", 200, b'{"version":"0.15.0"}')
_EMPTY = ("GET", "/api/tags", 200, b'{"models":[]}')
_CREATED = ("POST", "/api/create", 200, b'{"status":"success"}')
_LISTED = (
    "GET",
    "/api/tags",
    200,
    json.dumps({"models": [{"model": _TAG, "name": _TAG}]}).encode(),
)


class Response:
    def __init__(self, status, data):
        self.status = status
        self.data = data

    def read(self, size):
        assert size == importer._RESPONSE_LIMIT + 1
        return self.data[:size]


@pytest.fixture
def model_path(tmp_path):
    path = tmp_path.resolve() / "Pesos Ñ.GGUF"
    path.write_bytes(_CONTENT)
    return path


@pytest.fixture
def http(monkeypatch):
    script, calls = [], []

    class Connection:
        def __init__(self, host, port, *, timeout):
            assert (host, port) == ("127.0.0.1", 11434)
            assert 0 < timeout <= 120

        def request(self, method, route, *, body, headers):
            if (
                (method, route) == ("GET", "/api/version")
                and script
                and script[0][:2] == ("GET", "/api/tags")
            ):
                assert ("GET", "/api/version") not in calls
                expected_method, expected_route, status, data = _VERSION
            else:
                expected_method, expected_route, status, data = script.pop(0)
            assert (method, route) == (expected_method, expected_route)
            calls.append((method, route))
            assert not ({"Authorization", "Proxy-Authorization"} & headers.keys())
            if callable(data):
                data = data()
            if isinstance(data, OSError):
                raise data
            if (method, route) == ("POST", _BLOB):
                assert headers["Content-Length"] == str(len(_CONTENT))
                chunks = list(body)
                assert max(map(len, chunks)) <= importer._CHUNK
                assert b"".join(chunks) == _CONTENT
            if (method, route) == ("POST", "/api/create"):
                assert json.loads(body) == {
                    "model": _TAG,
                    "files": {"model.gguf": _DIGEST},
                    "stream": False,
                }
            self.response = Response(status, data)

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setattr(importer.http.client, "HTTPConnection", Connection)
    yield script, calls
    assert not script


@pytest.mark.parametrize("blob_status", [200, 404])
def test_exact_tag_verified_upload_only_when_missing(model_path, http, monkeypatch, blob_status):
    script, calls = http
    monkeypatch.setattr(importer, "_CHUNK", 13)
    script.extend([_EMPTY, ("HEAD", _BLOB, blob_status, b"")])
    if blob_status == 404:
        script.append(("POST", _BLOB, 201, b""))
    script.extend([_EMPTY, _CREATED, _LISTED])
    assert importer.import_gguf(model_path, _TAG) == _TAG
    assert calls.count(("POST", _BLOB)) == (blob_status == 404)


@pytest.mark.parametrize(
    "model", ["latest", "host/name:tag", "host:80/name:tag", "n:t\n", "n:t.cloud"]
)
def test_name_policy_does_not_contact_service(model_path, http, model):
    with pytest.raises(importer.OllamaImportError, match="nombre:etiqueta"):
        importer.import_gguf(model_path, model)


@pytest.mark.parametrize(
    "invalid", ["magic", "shard", "dir", "symlink", "relative", "unc", "device"]
)
def test_invalid_file_before_any_traffic(model_path, http, invalid):
    if invalid == "magic":
        model_path.write_bytes(b"FAKE!")
    elif invalid == "shard":
        model_path = model_path.rename(model_path.with_name("weights-00001-of-00002.gguf"))
    elif invalid == "dir":
        model_path = model_path.with_name("folder.gguf")
        model_path.mkdir()
    elif invalid == "symlink":
        target = model_path.with_name("link.gguf")
        try:
            target.symlink_to(model_path)
        except OSError:
            pytest.skip("symlinks not available")
        model_path = target
    else:
        model_path = Path(
            {
                "relative": "weights.gguf",
                "unc": "//server/share/weights.gguf",
                "device": r"\\?\C:\weights.gguf",
            }[invalid]
        )
    with pytest.raises(importer.OllamaImportError):
        importer.import_gguf(model_path, _TAG)


def test_refuses_existing_qualified_tag(model_path, http):
    script, _ = http
    name = "registry.ollama.ai/library/" + _TAG.upper()
    script.append(("GET", "/api/tags", 200, json.dumps({"models": [{"name": name}]}).encode()))
    with pytest.raises(importer.OllamaImportError, match="Ya existe"):
        importer.import_gguf(model_path, _TAG)


def test_checks_collision_again_after_blob(model_path, http):
    script, _ = http
    script.extend([_EMPTY, ("HEAD", _BLOB, 200, b""), _LISTED])
    with pytest.raises(importer.OllamaImportError, match="Ya existe"):
        importer.import_gguf(model_path, _TAG)


def test_redirect_is_not_followed(model_path, http):
    script, _ = http
    script.extend([_EMPTY, ("HEAD", _BLOB, 307, b"")])
    with pytest.raises(importer.OllamaImportError, match="HTTP 307"):
        importer.import_gguf(model_path, _TAG)


def test_malformed_or_oversize_never_enables_creation(model_path, http, monkeypatch):
    script, _ = http
    monkeypatch.setattr(importer, "_RESPONSE_LIMIT", 32)
    script.append(("GET", "/api/tags", 200, b" " * 33))
    with pytest.raises(importer.OllamaImportError, match="límite"):
        importer.import_gguf(model_path, _TAG)


def test_mutation_after_hash_prevents_create_even_if_blob_exists(model_path, http):
    script, _ = http

    def mutate():
        model_path.write_bytes(b"GGUF" + b"\2" * 100)
        return b""

    script.extend([_EMPTY, ("HEAD", _BLOB, 200, mutate)])
    with pytest.raises(importer.OllamaImportError, match="cambió"):
        importer.import_gguf(model_path, _TAG)


@pytest.mark.parametrize("reason", ["missing", "transport_lost", "bad_status", "invalid_json"])
def test_create_uncertainty_never_claims_success_or_retries(model_path, http, reason):
    script, calls = http
    script.extend([_EMPTY, ("HEAD", _BLOB, 200, b""), _EMPTY])
    if reason == "missing":
        script.extend([_CREATED, _EMPTY])
    else:
        status, data = {
            "transport_lost": (200, TimeoutError()),
            "bad_status": (503, b""),
            "invalid_json": (200, b"{bad"),
        }[reason]
        script.append(("POST", "/api/create", status, data))
    with pytest.raises(importer.OllamaImportError, match="pudo haber creado") as error:
        importer.import_gguf(model_path, _TAG)
    assert _TAG in str(error.value)
    assert calls.count(("POST", "/api/create")) == 1


def test_reports_committed_bytes_in_bounded_intervals(model_path, http, monkeypatch):
    script, _ = http
    monkeypatch.setattr(importer, "_CHUNK", 13)
    monkeypatch.setattr(importer, "_PROGRESS_STEP", 39)
    script.extend([_EMPTY, ("HEAD", _BLOB, 404, b""), ("POST", _BLOB, 201, b"")])
    script.extend([_EMPTY, _CREATED, _LISTED])
    updates = []
    assert (
        importer.import_gguf(model_path, _TAG, progress=lambda *args: updates.append(args)) == _TAG
    )
    assert updates == [
        (phase, count, 104) for phase in ("verify", "upload") for count in (0, 39, 78, 104)
    ] + [("create", 0, 0)]


@pytest.mark.parametrize("phase", ["verify", "upload", "reuse", "create"])
def test_cancel_before_dispatch_never_claims_tag_or_rolls_back(
    model_path, http, monkeypatch, phase
):
    script, calls = http
    monkeypatch.setattr(importer, "_CHUNK", 13)
    monkeypatch.setattr(importer, "_PROGRESS_STEP", 26)
    script.append(_EMPTY)
    if phase == "upload":
        script.extend([("HEAD", _BLOB, 404, b""), ("POST", _BLOB, 201, b"")])
    elif phase in ("reuse", "create"):
        script.append(("HEAD", _BLOB, 200, b""))
    if phase == "create":
        script.append(_EMPTY)
    stop = False

    def progress(label, count, _total):
        nonlocal stop
        if label == phase and (count >= 26 or label == "create"):
            stop = True

    with pytest.raises(importer.OllamaImportError, match="Esta solicitud no creó") as error:
        importer.import_gguf(model_path, _TAG, progress=progress, cancelled=lambda: stop)
    assert "blob parcial" in str(error.value)
    assert ("POST", "/api/create") not in calls
    assert all(method != "DELETE" for method, _ in calls)


def test_cancel_detected_after_head_and_before_upload_request(model_path, http):
    script, calls = http
    stop = False

    def after_head():
        nonlocal stop
        stop = True
        return b""

    script.extend([_EMPTY, ("HEAD", _BLOB, 404, after_head)])
    with pytest.raises(importer.OllamaImportError, match="cancelada"):
        importer.import_gguf(model_path, _TAG, cancelled=lambda: stop)
    assert all(method != "POST" for method, _ in calls)


def test_cancel_after_create_dispatch_does_not_override_tag_verification(model_path, http):
    script, _ = http
    stop = False

    def after_dispatch():
        nonlocal stop
        stop = True
        return _CREATED[3]

    script.extend([_EMPTY, ("HEAD", _BLOB, 200, b""), _EMPTY])
    script.extend([("POST", "/api/create", 200, after_dispatch), _LISTED])
    assert importer.import_gguf(model_path, _TAG, cancelled=lambda: stop) == _TAG


@pytest.mark.parametrize(
    ("status", "data"),
    [(404, b"{}"), (307, b""), (200, b'{"version":"not-ollama"}'), (200, b"{}")],
)
def test_incompatible_version_gets_no_tags_or_writes(model_path, http, status, data):
    script, calls = http
    script.append(("GET", "/api/version", status, data))
    with pytest.raises(importer.OllamaImportError, match="versión"):
        importer.import_gguf(model_path, _TAG)
    assert calls == [("GET", "/api/version")]


def test_initial_cancellation_makes_no_http_request(model_path, http):
    with pytest.raises(importer.OllamaImportError, match="cancelada"):
        importer.import_gguf(model_path, _TAG, cancelled=lambda: True)
    assert not http[1]
