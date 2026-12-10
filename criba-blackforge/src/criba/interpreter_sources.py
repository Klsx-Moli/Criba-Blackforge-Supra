"""Read-only discovery for Shadow interpreter choices.

Never read Hermes/OpenCode auth stores, launch a provider, or send prompts.
A catalog entry is NOT evidence of free pricing, active auth, or inference.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if TYPE_CHECKING:
    from .opencode_catalog import OpenCodeModel

_URLS = {
    "hermes": "http://127.0.0.1:8645/v1/models",
    "opencode": "http://127.0.0.1:4096/provider",
    "ollama": "http://127.0.0.1:11434/api/tags",
}
_OPENCODE_V2 = {
    "opencode-v2-providers": "http://127.0.0.1:4096/api/provider",
    "opencode-v2-models": "http://127.0.0.1:4096/api/model",
}
_OPENROUTER_CATALOG_URL = "https://openrouter.ai/api/v1/models"
_OPENROUTER_ID = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*:free", re.ASCII)
_LIMIT = 1024 * 1024
_OPENCODE_LIMIT = 4 * _LIMIT
_MAX_MODELS = 500


@dataclass(frozen=True)
class ModelChoice:
    source: str
    model_id: str
    provider: str = ""
    connected_reported: bool = False
    zero_price_reported: bool = False


@dataclass(frozen=True)
class SourceCatalog:
    source: str
    models: tuple[ModelChoice, ...]
    note: str


class _LegacyRouteMissing(ValueError):
    """The loopback server returned its HTML frontend, not the legacy route."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, request: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str,
    ) -> None:
        return None


def _strict_json(raw: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result

    def invalid_constant(value: str) -> Any:
        raise ValueError("invalid JSON constant")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=Decimal,
                      parse_constant=invalid_constant)


def _get_local_json(source: str) -> Any:
    """Only pinned loopback URLs; never honor HTTP proxies or redirects."""
    url = (_URLS | _OPENCODE_V2)[source]
    limit = _OPENCODE_LIMIT if source.startswith("opencode") else _LIMIT
    return _read_catalog_json(url, limit, legacy_html=source == "opencode")


def _read_catalog_json(url: str, limit: int, *, legacy_html: bool = False) -> Any:
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(Request(url, method="GET",
                             headers={"Accept": "application/json"}), timeout=3) as response:
        if response.status != 200:
            raise ValueError("local service returned a non-success status")
        if legacy_html and getattr(response, "headers", {}).get(
            "Content-Type", ""
        ).lower().startswith("text/html"):
            raise _LegacyRouteMissing()
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("local catalog exceeds safety limit")
    try:
        return _strict_json(body)
    except (InvalidOperation, RecursionError):
        raise ValueError("local catalog has invalid numbers or nesting") from None


def _name(value: Any) -> str:
    if (not isinstance(value, str) or not 0 < len(value) <= 240
            or value != value.strip() or not value.isprintable()
            or "<" in value or ">" in value or "&" in value):
        return ""
    return value


def _zero_price_reported(entry: dict[str, Any]) -> bool:
    """Accept an explicit zero-only tariff, not aliases, guesses or missing prices."""
    pricing = entry.get("pricing")
    if not isinstance(pricing, dict) or not {"prompt", "completion"} <= pricing.keys():
        return False

    def explicit_zero(value: Any) -> bool:
        if type(value) is int or isinstance(value, Decimal):
            return value == 0
        return isinstance(value, str) and re.fullmatch(r"0+(?:\.0+)?", value) is not None

    if not all(explicit_zero(value) for value in pricing.values()):
        return False
    architecture = entry.get("architecture")
    if isinstance(architecture, dict) and "output_modalities" in architecture:
        outputs = architecture["output_modalities"]
        if not isinstance(outputs, list) or "text" not in outputs:
            return False
    endpoints = entry.get("endpoints")
    return endpoints is None or (
        isinstance(endpoints, list) and any(
            x in {"/api/v1/chat/completions", "/v1/chat/completions"}
            for x in endpoints if isinstance(x, str)
        )
    )


def _read_opencode() -> tuple[OpenCodeModel, ...]:
    from .opencode_catalog import parse_opencode_legacy, parse_opencode_v2

    try:
        legacy = _get_local_json("opencode")
    except HTTPError as exc:
        # A missing legacy route is not an authentication failure. Never retry
        # through a different API after credentials, redirects or service errors.
        if exc.code not in {404, 405, 410}:
            raise
    except _LegacyRouteMissing:
        pass
    else:
        return parse_opencode_legacy(legacy)
    providers = _get_local_json("opencode-v2-providers")
    models = _get_local_json("opencode-v2-models")
    return parse_opencode_v2(providers, models)


def _openrouter_free_rows(payload: Any) -> tuple[ModelChoice, ...]:
    records = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(records, list) or len(records) > 5000:
        raise ValueError("OpenRouter: catálogo de modelos inválido.")
    pricing: dict[str, bool] = {}
    for entry in records:
        if not isinstance(entry, dict):
            continue
        model = _name(entry.get("id"))
        if model != "openrouter/free" and _OPENROUTER_ID.fullmatch(model) is None:
            continue
        architecture = entry.get("architecture")
        outputs = architecture.get("output_modalities") if isinstance(architecture, dict) else None
        text = isinstance(outputs, list) and "text" in outputs
        pricing[model] = pricing.get(model, True) and text and _zero_price_reported(entry)
    return tuple(
        ModelChoice("openrouter", model, zero_price_reported=True)
        for model, verified in pricing.items() if verified
    )[:_MAX_MODELS]


def discover_models(source: str) -> SourceCatalog:
    """Explicit GET-only refresh; never verify subscription or authenticate accounts."""
    if not isinstance(source, str) or source not in {*_URLS, "openrouter"}:
        raise ValueError("unsupported interpreter source")
    if source == "openrouter" and os.environ.get(
        "CRIBA_CATALOG_OFFLINE", ""
    ).lower() in {"1", "true", "yes", "on"}:
        raise ValueError("CATALOG_OFFLINE: el catálogo web está desactivado.")
    try:
        if source == "openrouter":
            payload = _read_catalog_json(_OPENROUTER_CATALOG_URL, 4 * _LIMIT)
        else:
            payload = _read_opencode() if source == "opencode" else _get_local_json(source)
    except HTTPError as exc:
        # Emit a status code only; upstream errors and URLs may contain secrets.
        status = f"CATALOG_HTTP_{exc.code}"
        raise ValueError(f"{status}: el servicio rechazó el catálogo.") from None
    except (OSError, URLError, ValueError, UnicodeError):
        if source == "openrouter":
            raise ValueError("OpenRouter: no se pudo leer el catálogo público.") from None
        raise ValueError(
            "Servicio local no disponible o catálogo inválido. "
            "Hermes: hermes proxy start; OpenCode: opencode serve; "
            "Ollama: inicia Ollama. No se han leído credenciales."
        ) from None
    if source == "openrouter":
        return SourceCatalog(
            source, _openrouter_free_rows(payload),
            "OpenRouter · catálogo público de variantes gratuitas; "
            "acceso y cuota no comprobados.",
        )
    if source != "opencode" and not isinstance(payload, dict):
        raise ValueError("El catálogo local no es un objeto JSON.")
    models: list[ModelChoice] = []
    seen: set[tuple[str, str]] = set()

    def add(model: Any, provider: str = "", connected: bool = False,
            zero_price: bool = False) -> None:
        name = _name(model)
        origin = _name(provider)
        if not name or len(models) >= _MAX_MODELS or (origin, name) in seen:
            return
        seen.add((origin, name))
        models.append(ModelChoice(source, name, origin, connected, zero_price))

    if source == "hermes":
        entries = payload.get("data")
        if not isinstance(entries, list):
            raise ValueError("Hermes proxy: /v1/models sin lista data.")
        # Contradictory duplicates must not enter the zero-price view.
        rates: dict[str, bool] = {}
        for entry in entries:
            if isinstance(entry, dict) and (model := _name(entry.get("id"))):
                rate = _zero_price_reported(entry)
                rates[model] = rates.get(model, True) and rate
        # Zero-price rows must not disappear behind the full-catalog cap.
        for model, rate in sorted(rates.items(), key=lambda item: not item[1]):
            add(model, zero_price=rate)
        note = (
            "Hermes proxy · catálogo observado; OAuth sigue en Hermes. "
            "Precio y acceso NO verificados."
        )
    elif source == "ollama":
        entries = payload.get("models")
        if not isinstance(entries, list):
            raise ValueError("Ollama: /api/tags sin lista models.")
        for entry in entries[:_MAX_MODELS * 2]:
            if isinstance(entry, dict):
                add(entry.get("name") or entry.get("model"))
        note = "Ollama local · modelos anunciados; la aceptación del banco sigue obligatoria."
    else:
        for entry in payload:
            if _name(entry.provider):
                add(entry.model, entry.provider, entry.connected is True, entry.zero_price_reported)
        note = (
            "OpenCode · catálogo y conexión reportada solamente. "
            "CRIBA aún no tiene adaptador seguro para ejecutar sesiones OpenCode."
        )
    return SourceCatalog(source, tuple(models), note)
