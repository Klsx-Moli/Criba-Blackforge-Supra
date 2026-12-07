from __future__ import annotations

from decimal import Decimal

import pytest
from criba import interpreter_sources as sources
from criba.opencode_catalog import parse_opencode_legacy, parse_opencode_v2


def test_opencode_legacy_does_not_confuse_unknown_or_other_provider_with_free():
    zero = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    payload = {"all": [
        {"id": "opencode", "models": {
            "example-free": {"cost": zero},
            "big-pickle": {"cost": zero},
            "zero-but-not-a-free-console-id": {"cost": zero},
            "unknown-free": {},
            "paid-free": {"cost": {"input": 0, "output": 0, "cache_write": 2}},
            "invalid-free": {"cost": {"input": False, "output": 0}},
        }},
        {"id": "elsewhere", "models": {"example-free": {"cost": zero}}},
    ]}
    rows = parse_opencode_legacy(payload)
    assert [row.reference for row in rows if row.zero_price_reported] == [
        "opencode/example-free", "opencode/big-pickle",
    ]


def test_opencode_v2_requires_every_context_tier_zero_and_safe_alias():
    provider = {"location": {"directory": "/demo"}, "data": [
        {"id": "opencode", "activation": "enabled"},
    ]}
    free = {"input": 0, "output": Decimal("0"), "cache": {"read": 0, "write": 0}}
    models = {"location": {"directory": "/demo"}, "data": [
        {"id": "real-free", "modelID": "actual-upstream", "enabled": True,
         "providerID": "opencode", "cost": [free]},
        {"id": "unknown-free", "enabled": True, "providerID": "opencode", "cost": []},
        {"id": "paid-tier-free", "enabled": True, "providerID": "opencode",
         "cost": [free, free | {"output": 1, "tier": {"type": "context", "size": 20}}]},
        {"id": "without-base-free", "enabled": True, "providerID": "opencode",
         "cost": [free | {"tier": {"type": "context", "size": 20}}]},
        {"id": "unknown-cache-free", "enabled": True, "providerID": "opencode",
         "cost": [free | {"cache": {"read": 0}}]},
        {"id": "disabled-free", "enabled": False, "providerID": "opencode", "cost": [free]},
    ]}
    rows = parse_opencode_v2(provider, models)
    assert [row.reference for row in rows if row.zero_price_reported] == ["opencode/real-free"]


def _text(id_, pricing=None):
    return {"id": id_,
            "pricing": {"prompt": "0", "completion": "0"} if pricing is None else pricing,
            "architecture": {"output_modalities": ["text"]}}


def test_openrouter_accepts_only_zero_explicit_text_variants_and_rejects_conflicts(monkeypatch):
    rows = [
        _text("demo/reliable:free"), _text("openrouter/free"),
        _text("demo/zero-no-variant"),
        _text("demo/request-fee:free", {"prompt": "0", "completion": "0", "request": "0.001"}),
        _text("demo/incomplete:free", {"prompt": "0"}),
        _text("demo/contradiction:free"),
        _text("demo/contradiction:free", {"prompt": "0.1", "completion": "0"}),
        _text("demo/nontext:free") | {"architecture": {"output_modalities": ["image"]}},
        _text("../bad:free"),
    ]
    seen = []

    def fixture(url, limit):
        seen.append((url, limit))
        return {"data": rows}

    monkeypatch.delenv("CRIBA_CATALOG_OFFLINE", raising=False)
    monkeypatch.setattr(sources, "_read_catalog_json", fixture)
    result = sources.discover_models("openrouter")
    assert [row.model_id for row in result.models] == ["demo/reliable:free", "openrouter/free"]
    assert seen == [("https://openrouter.ai/api/v1/models", 4 * 1024 * 1024)]


def test_openrouter_offline_never_calls_network(monkeypatch):
    monkeypatch.setenv("CRIBA_CATALOG_OFFLINE", "1")
    monkeypatch.setattr(sources, "build_opener", lambda *_: pytest.fail("network"))
    with pytest.raises(ValueError, match="CATALOG_OFFLINE"):
        sources.discover_models("openrouter")


def test_openrouter_public_get_does_not_send_key_body_proxy_or_redirect(monkeypatch):
    monkeypatch.delenv("CRIBA_CATALOG_OFFLINE", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "never-send-this")
    monkeypatch.setenv("CRIBA_EXTERNAL_API_KEY", "or-this")
    monkeypatch.setenv("HTTPS_PROXY", "http://example.invalid:9999")

    class Fixture:
        status = 200
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self, cap):
            assert cap == 4 * 1024 * 1024 + 1
            return b'{"data":[]}'

        def open(self, request, timeout):
            assert request.full_url == "https://openrouter.ai/api/v1/models"
            assert request.get_method() == "GET" and request.data is None
            assert request.header_items() == [("Accept", "application/json")]
            assert timeout == 3
            return self

    def opener(proxy, redirects):
        assert proxy.proxies == {}
        redirect = redirects.redirect_request(None, None, 307, "", {}, "https://example.invalid")
        assert redirect is None
        return Fixture()

    monkeypatch.setattr(sources, "build_opener", opener)
    assert not sources.discover_models("openrouter").models
