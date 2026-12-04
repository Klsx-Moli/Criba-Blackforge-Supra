"""Only informative absolute GGUF metadata can contradict the selected path."""
from pathlib import Path
from typing import Any

import pytest
from criba import model_runtime as runtime
from criba.model_config import ModelProfile


def profile(path: Path) -> ModelProfile:
    return ModelProfile(
        id="local", name="Local fixture", model="shared-alias",
        backend="llama_cpp", endpoint="http://127.0.0.1:8080", gguf_path=str(path),
    )


def stub(monkeypatch: pytest.MonkeyPatch, metadata: Any) -> list[str]:
    calls: list[str] = []

    def request(url: str, *, timeout: float = 2.0) -> dict[str, Any]:
        calls.append(url)
        if url.endswith("/v1/models"):
            return {"data": [{"id": "shared-alias"}]}
        assert url == "http://127.0.0.1:8080/props"
        assert timeout <= 1.0
        if isinstance(metadata, Exception):
            raise metadata
        return {"model_path": metadata}

    monkeypatch.setattr(runtime, "_http_json", request)
    return calls


def test_explicit_connection_check_warns_about_a_different_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    expected, advertised = tmp_path / "chosen.gguf", tmp_path / "other.gguf"
    calls = stub(monkeypatch, str(advertised))
    result = runtime.test_model_profile(profile(expected), start=False)
    assert "ruta distinta" in result and "GGUF no verificado" in result
    assert str(expected) not in result
    assert str(advertised) not in result
    assert len(calls) == 2


def test_normal_runtime_does_not_make_an_extra_metadata_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls = stub(monkeypatch, str(tmp_path / "other.gguf"))
    runtime.ensure_profile_available(profile(tmp_path / "chosen.gguf"), start=False)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "kind", ["relative", "missing", "server-does-not-expose-props", "match", "unc", "not-a-path"],
)
def test_noncontradictory_metadata_preserves_alias_only_label(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str,
) -> None:
    expected = tmp_path / "chosen.gguf"
    meta = {
        "relative": "../m/other.gguf", "missing": None, "match": str(expected),
        "unc": r"\\server\share\other.gguf", "not-a-path": {"path": "wrong"},
        "server-does-not-expose-props": runtime.ModelRuntimeError("unsupported"),
    }[kind]
    calls = stub(monkeypatch, meta)
    result = runtime.test_model_profile(profile(expected), start=False)
    assert "GGUF no verificado" in result
    assert "ruta distinta" not in result
    assert len(calls) == 2


def test_ollama_does_not_query_llama_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls: list[str] = []

    def request(url: str, *, timeout: float = 2.0) -> dict[str, Any]:
        calls.append(url)
        assert url.endswith("/api/tags")
        return {"models": [{"name": "shared-alias:latest"}]}

    monkeypatch.setattr(runtime, "_http_json", request)
    selected = profile(tmp_path / "chosen.gguf")
    selected.backend = "ollama"
    runtime.test_model_profile(selected, start=False)
    assert len(calls) == 1


def test_wrong_alias_does_not_query_props(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls: list[str] = []

    def request(url: str, *, timeout: float = 2.0) -> dict[str, Any]:
        calls.append(url)
        assert url.endswith("/v1/models")
        return {"data": [{"id": "wrong-alias"}]}

    monkeypatch.setattr(runtime, "_http_json", request)
    with pytest.raises(runtime.ModelRuntimeError, match="wrong-alias"):
        runtime.test_model_profile(profile(tmp_path / "chosen.gguf"), start=False)
    assert len(calls) == 1


@pytest.mark.parametrize("parser_error", [ValueError, RecursionError])
def test_unreadable_optional_metadata_does_not_invalidate_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, parser_error: type[Exception],
) -> None:
    from io import BytesIO

    selected = profile(tmp_path / "chosen.gguf")

    class Opener:
        def open(self, request: Any, *, timeout: float) -> BytesIO:
            if request.full_url.endswith("/v1/models"):
                return BytesIO(b'{"data":[{"id":"shared-alias"}]}')
            assert request.full_url == "http://127.0.0.1:8080/props"
            return BytesIO(b'{}')

    decode = runtime.json.loads

    def parse(raw: str) -> Any:
        if raw == "{}":
            raise parser_error("metadata parser limit")
        return decode(raw)

    monkeypatch.setattr(runtime, "build_opener", lambda *_handlers: Opener())
    monkeypatch.setattr(runtime.json, "loads", parse)
    result = runtime.test_model_profile(selected, start=False)
    assert "solo alias comprobado; GGUF no verificado" in result
