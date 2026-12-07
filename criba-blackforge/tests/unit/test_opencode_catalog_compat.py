"""Pure fixtures based on OpenCode v1 docs and current v2 protocol source."""

from __future__ import annotations

import pytest
from criba.opencode_catalog import (
    OpenCodeModel,
    parse_opencode_legacy,
    parse_opencode_v2,
)


def located(data, directory=r"C:\research\criba"):
    return {"location": {"directory": directory}, "data": data}


def test_legacy_key_is_the_identity_and_auth_is_reported_only():
    rows = parse_opencode_legacy(
        {
            "all": [
                {
                    "id": "acme",
                    "models": {
                        "vendor/example:free": {
                            "api": {"id": "upstream-original"},
                            "name": "Ejemplo",
                        }
                    },
                },
                {"id": "other", "models": {"example": {"name": "<b>untrusted</b>"}}},
            ],
            "connected": ["acme"],
            "default": {"acme": "not-an-inventory-row"},
        }
    )
    assert rows == (
        OpenCodeModel("acme", "vendor/example:free", "Ejemplo", True),
        OpenCodeModel("other", "example", "example", False),
    )
    assert rows[0].reference == "acme/vendor/example:free"


@pytest.mark.parametrize(
    "provider_id,model_id",
    [
        ("bad/provider", "valid"),
        ("valid", "bad#variant"),
        ("valid", "../model"),
        ("valid", "x//model"),
        ("valid", "x/.."),
        ("valid", "x/"),
        ("valid", "bad\nmodel"),
        ("valid", "x" * 241),
    ],
)
def test_legacy_rejects_malformed_identifiers(provider_id, model_id):
    with pytest.raises(ValueError, match="Identificador"):
        parse_opencode_legacy({"all": [{"id": provider_id, "models": {model_id: {}}}]})


def test_current_catalog_joins_by_location_and_prefers_alias_not_upstream_id():
    providers = located(
        [
            {"id": "acme", "name": "Acme", "activation": "enabled", "package": "@fixture/provider"},
            {"id": "disabled", "activation": "disabled"},
        ]
    )
    rows = parse_opencode_v2(
        providers,
        located(
            [
                {
                    "providerID": "acme",
                    "id": "my-alias",
                    "modelID": "vendor/upstream",
                    "name": "Fixture",
                    "status": "active",
                    "enabled": True,
                },
                {"providerID": "acme", "id": "image", "type": "image", "enabled": True},
                {"providerID": "acme", "id": "paused", "type": "chat", "enabled": False},
                {"providerID": "not-in-provider-list", "id": "unmapped", "enabled": True},
                {"providerID": "disabled", "id": "inactive", "enabled": True},
            ]
        ),
    )
    assert rows == (OpenCodeModel("acme", "my-alias", "Fixture", False),)


def test_v2_does_not_read_nested_legacy_models_from_provider_payload():
    assert not parse_opencode_v2(
        located([{"id": "acme", "activation": "auto", "models": {"misleading": {}}}]),
        located([]),
    )


def test_location_mismatch_fails_closed():
    with pytest.raises(ValueError, match="ubicaciones distintas"):
        parse_opencode_v2(located([]), located([], "/other"))


@pytest.mark.parametrize(
    "data",
    [
        {"location": {"directory": "/demo"}, "data": {}},
        {"location": {"directory": "relative"}, "data": []},
        {"location": {"directory": "/demo\n"}, "data": []},
        {"data": []},
    ],
)
def test_malformed_v2_wrapper_fails_closed(data):
    with pytest.raises(ValueError, match="ubicación"):
        parse_opencode_v2(located([]), data)


def test_legacy_and_v2_catalogs_reject_duplicate_identities():
    with pytest.raises(ValueError, match="duplicado"):
        parse_opencode_legacy({"all": [{"id": "p", "models": {}}] * 2})
    with pytest.raises(ValueError, match="duplicado"):
        parse_opencode_v2(
            located([{"id": "p", "activation": "enabled"}]),
            located([{"id": "m", "providerID": "p", "enabled": True}] * 2),
        )


def test_parser_never_exposes_over_limit():
    rows = parse_opencode_legacy(
        {
            "all": [{"id": "p", "models": {f"m{n}": {} for n in range(501)}}],
        }
    )
    assert len(rows) == 500
    with pytest.raises(ValueError, match="demasiados"):
        parse_opencode_legacy(
            {
                "all": [{"id": "p", "models": {f"m{n}": {} for n in range(12001)}}],
            }
        )
