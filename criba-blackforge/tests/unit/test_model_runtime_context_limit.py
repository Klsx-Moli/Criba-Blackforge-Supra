"""Loopback context handling preserves deterministic candidates and IDs."""

from __future__ import annotations

import json
from io import BytesIO
from urllib.error import HTTPError

import pytest
from criba import model_runtime as runtime
from criba.model_config import ModelProfile, ModelSettings


def _context_error():
    body = {"error": {
        "message": (
            "request (3064 tokens) exceeds the available context size "
            "(2048 tokens), try increasing it"
        ),
        "type": "exceed_context_size_error",
        "code": 400,
    }}
    return HTTPError(
        "http://127.0.0.1:8080/v1/chat/completions",
        400, "Bad Request", {}, BytesIO(json.dumps(body).encode()),
    )


def test_local_context_rejection_retains_counts_and_actionable_message(monkeypatch):
    class Opener:
        def open(self, *_args, **_kwargs):
            raise _context_error()

    monkeypatch.setattr(runtime, "build_opener", lambda *_args: Opener())
    with pytest.raises(runtime.LocalContextLimitError) as found:
        runtime._http_json("http://127.0.0.1:8080/v1/chat/completions", payload={})
    assert found.value.requested == 3064
    assert found.value.available == 2048
    assert "Contexto" in str(found.value)
    assert "2048" in str(found.value)
    assert "http://" not in str(found.value)


def test_confirmed_context_rejection_retries_only_top_two_with_original_ids(monkeypatch):
    profile = ModelProfile(context_size=2048, max_output_tokens=2400)
    settings = ModelSettings(enabled=True, active_profile_id=profile.id, profiles=[profile])
    originals = [{"title": f"Idea {n}", "score": n} for n in range(12)]
    requests = []

    def synthesize(query, ideas, snapshot, **kwargs):
        requests.append((
            len(ideas), snapshot.max_output_tokens, kwargs["start_index"],
            kwargs.get("perform_review", True),
        ))
        if len(requests) == 1:
            raise runtime.LocalContextLimitError(requested=3064, available=2048)
        return runtime.SemanticBatch(ideas=[
            runtime.SemanticIdea(candidate_id=f"C{n:02}", title="Propuesta",
                                 description="Descripcion concreta",
                                 mechanism="Prueba", experiment="Piloto")
            for n in range(1, len(ideas) + 1)
        ])

    monkeypatch.setattr(runtime, "_synthesize", synthesize)
    actual, meta = runtime.enhance_ideas_with_model(
        "Reducir el embalaje escolar", originals, product="CRIBA", settings=settings,
    )
    assert requests == [(12, 2400, 1, True), (2, 682, 1, False)]
    assert profile.max_output_tokens == 2400
    assert meta["status"] == "partial"
    assert meta["enhanced_count"] == 2
    assert meta["deterministic_remainder"] == 10
    assert meta["context_limit"] == {"requested_tokens": 3064, "available_tokens": 2048}
    assert "Contexto" in meta["error"]
    assert [row["score"] for row in actual] == list(range(12))
    assert actual[2:] == originals[2:]
    assert "semantic_source" not in originals[0]


@pytest.mark.parametrize("reason", ["context", "transport"])
def test_failed_retry_or_unclassified_error_keeps_deterministic_candidates(monkeypatch, reason):
    profile = ModelProfile(context_size=2048)
    settings = ModelSettings(enabled=True, active_profile_id=profile.id, profiles=[profile])
    originals = [{"id": f"I{n}", "title": f"Idea {n}"} for n in range(5)]
    requests = []

    def synthesize(_query, ideas, _snapshot, **_kwargs):
        requests.append(len(ideas))
        if reason == "context":
            raise runtime.LocalContextLimitError(requested=3064, available=2048)
        raise runtime.ModelRuntimeError("transport timeout")

    monkeypatch.setattr(runtime, "_synthesize", synthesize)
    actual, meta = runtime.enhance_ideas_with_model(
        "Reducir el embalaje escolar", originals, product="CRIBA", settings=settings,
    )
    assert requests == ([5, 2] if reason == "context" else [5])
    assert meta["status"] == "fallback"
    assert actual == originals


@pytest.mark.parametrize(
    ("code", "path", "error_type", "message"),
    [
        (403, "/v1/chat/completions", "exceed_context_size_error", None),
        (400, "/v1/models", "exceed_context_size_error", None),
        (400, "/v1/chat/completions", "invalid_request_error", None),
        (400, "/v1/chat/completions", "exceed_context_size_error", "No context"),
        (400, "/v1/chat/completions", "exceed_context_size_error",
         "request (1024 tokens) exceeds the available context size (2048 tokens)"),
    ],
)
def test_unrelated_http_errors_never_trigger_context_retry(code, path, error_type, message):
    body = {"error": {
        "type": error_type,
        "message": message or (
            "request (3072 tokens) exceeds the available context size (2048 tokens)"
        ),
    }}
    assert runtime._local_context_error(code, path, json.dumps(body)) is None
