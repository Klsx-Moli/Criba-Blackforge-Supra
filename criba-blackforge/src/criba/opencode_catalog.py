"""Pure readers of advertised OpenCode model identities, not execution adapters.

V1: https://github.com/anomalyco/opencode/blob/dev/services/site/src/docs/v1/content/server.mdx
V2: https://github.com/anomalyco/opencode/blob/dev/packages/protocol/src/groups/model.ts
Response wrappers and identities are defined in packages/schema/src/location.ts and model.ts.
The caller owns HTTP, response byte limits and duplicate JSON-key rejection.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

_MAX_PROVIDERS = 512
_MAX_ROWS_EXAMINED = 12000
_MAX_MODELS_RETURNED = 500
_MAX_ID = 240
_PROVIDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*", re.ASCII)
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+/-]*", re.ASCII)


@dataclass(frozen=True)
class OpenCodeModel:
    provider: str
    model: str
    name: str
    connected: bool
    zero_price_reported: bool = False

    @property
    def reference(self) -> str:
        return f"{self.provider}/{self.model}"


def _identifier(value: object, pattern: re.Pattern[str]) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= _MAX_ID
        or pattern.fullmatch(value) is None
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError("Identificador de catálogo OpenCode inválido.")
    return value


def _display_name(value: object, model: str) -> str:
    if (
        isinstance(value, str)
        and 1 <= len(value) <= _MAX_ID
        and value.isprintable()
        and value == value.strip()
        and not any(mark in value for mark in "<>&")
    ):
        return value
    return model


def _free_catalog_price(provider: str, model: str, raw: object, *, v2: bool) -> bool:
    # V1 can synthesize zeros when the upstream source omits the price.
    # Require an advertised Console free identity as well as a zero cost record.
    if provider != "opencode" or not (model.endswith("-free") or model == "big-pickle"):
        return False

    def zero(value: object) -> bool:
        return (type(value) in {int, float} or isinstance(value, Decimal)) and value == 0

    def rate(tier: object) -> bool:
        if not isinstance(tier, dict) or not {"input", "output"} <= tier.keys():
            return False
        cache = tier.get("cache")
        if v2 and (not isinstance(cache, dict) or set(cache) != {"read", "write"}):
            return False
        for key, value in tier.items():
            if key == "tier" and v2:
                if (not isinstance(value, dict) or value.get("type") != "context"
                        or type(value.get("size")) is not int or value["size"] < 1):
                    return False
            elif key == "cache":
                if not isinstance(value, dict) or not value or not all(
                    k in {"read", "write"} and zero(v) for k, v in value.items()
                ):
                    return False
            elif not zero(value):
                return False
        return True

    if v2:
        return (
            isinstance(raw, list) and 0 < len(raw) <= 64
            and all(rate(tier) for tier in raw)
            and any("tier" not in tier for tier in raw)
        )
    return rate(raw)


def _prioritize_free(rows: list[OpenCodeModel]) -> tuple[OpenCodeModel, ...]:
    return tuple(sorted(rows, key=lambda row: not row.zero_price_reported)[:_MAX_MODELS_RETURNED])


def parse_opencode_legacy(payload: object) -> tuple[OpenCodeModel, ...]:
    """Parse v1 GET /provider. Use model keys and treat connected as reported only."""
    if not isinstance(payload, dict):
        raise ValueError("OpenCode v1: respuesta de proveedores inválida.")
    providers = payload.get("all")
    reported = payload.get("connected", [])
    if (
        not isinstance(providers, list)
        or not isinstance(reported, list)
        or len(providers) > _MAX_PROVIDERS
        or len(reported) > _MAX_PROVIDERS
    ):
        raise ValueError("OpenCode v1: listas all/connected inválidas o demasiado grandes.")

    connected = {_identifier(item, _PROVIDER_ID) for item in reported}
    seen_providers: set[str] = set()
    rows: list[OpenCodeModel] = []
    examined = 0
    for provider in providers:
        if not isinstance(provider, dict) or not isinstance(models := provider.get("models"), dict):
            raise ValueError("OpenCode v1: mapa de modelos inválido.")
        pid = _identifier(provider.get("id"), _PROVIDER_ID)
        if pid in seen_providers:
            raise ValueError("OpenCode v1: proveedor duplicado.")
        seen_providers.add(pid)
        examined += len(models)
        if examined > _MAX_ROWS_EXAMINED:
            raise ValueError("OpenCode v1: demasiados modelos.")
        for key, record in models.items():
            mid = _identifier(key, _MODEL_ID)
            if not isinstance(record, dict):
                raise ValueError("OpenCode v1: registro de modelo inválido.")
            rows.append(
                OpenCodeModel(
                    pid, mid, _display_name(record.get("name"), mid), pid in connected,
                    _free_catalog_price(pid, mid, record.get("cost"), v2=False),
                )
            )
    return _prioritize_free(rows)


def _located_list(payload: object, maximum: int) -> tuple[str, list[object]]:
    if not isinstance(payload, dict) or not isinstance(location := payload.get("location"), dict):
        raise ValueError("OpenCode v2: respuesta sin ubicación.")
    location_dir = location.get("directory")
    data = payload.get("data")
    if (
        not isinstance(location_dir, str)
        or not 1 <= len(location_dir) <= 4096
        or not location_dir.isprintable()
        or not (location_dir.startswith(("/", "\\\\")) or re.match(r"[A-Za-z]:[\\/]", location_dir))
        or not isinstance(data, list)
        or len(data) > maximum
    ):
        raise ValueError("OpenCode v2: ubicación o lista inválidas.")
    # Location is compared as opaque metadata, never resolved or touched on disk.
    return location_dir, data


def parse_opencode_v2(
    providers_payload: object,
    models_payload: object,
) -> tuple[OpenCodeModel, ...]:
    """Join v2 GET /api/provider and /api/model for the same location.

    The provider API has no legacy connection marker; active/enabled never
    proves authentication, real availability or a tariff. Use Model.Info.id
    (alias) and providerID, never the upstream modelID as the choice identity.
    """
    provider_dir, providers = _located_list(providers_payload, _MAX_PROVIDERS)
    model_dir, models = _located_list(models_payload, _MAX_ROWS_EXAMINED)
    if provider_dir != model_dir:
        raise ValueError("OpenCode v2: respuestas de ubicaciones distintas.")

    activation_by_id: dict[str, str] = {}
    for provider in providers:
        if not isinstance(provider, dict):
            raise ValueError("OpenCode v2: proveedor inválido.")
        pid = _identifier(provider.get("id"), _PROVIDER_ID)
        activation = provider.get("activation")
        if (
            pid in activation_by_id
            or not isinstance(activation, str)
            or activation not in {"auto", "enabled", "disabled"}
        ):
            raise ValueError("OpenCode v2: proveedor duplicado o activación inválida.")
        activation_by_id[pid] = activation

    seen: set[tuple[str, str]] = set()
    rows: list[OpenCodeModel] = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(enabled := model.get("enabled"), bool):
            raise ValueError("OpenCode v2: modelo o estado enabled inválido.")
        pid = _identifier(model.get("providerID"), _PROVIDER_ID)
        mid = _identifier(model.get("id"), _MODEL_ID)
        if (pid, mid) in seen:
            raise ValueError("OpenCode v2: modelo duplicado.")
        seen.add((pid, mid))
        kind = model.get("type", "chat")
        if not isinstance(kind, str):
            raise ValueError("OpenCode v2: tipo de modelo inválido.")
        if not enabled or kind != "chat" or activation_by_id.get(pid) in {None, "disabled"}:
            continue
        rows.append(OpenCodeModel(
            pid, mid, _display_name(model.get("name"), mid), False,
            _free_catalog_price(pid, mid, model.get("cost"), v2=True),
        ))
    return _prioritize_free(rows)
