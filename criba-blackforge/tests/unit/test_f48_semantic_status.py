"""Preserve the runtime's actual semantic outcome, never infer success from return."""
from copy import deepcopy

import pytest

pytest.importorskip("PySide6")
from criba import model_runtime  # noqa: E402
from criba.ui.actions import _enhance_packet_async  # noqa: E402


@pytest.mark.parametrize("status", ["disabled", "empty", "partial", "fallback", "ok"])
def test_worker_preserves_runtime_metadata(monkeypatch, status):
    metadata = {"status": status, "candidate_count": 1,
                "enhanced_count": 1 if status == "ok" else 0}
    if status in ("partial", "fallback"):
        metadata["error"] = "synthetic failure"
    original = [{"id": "C01", "score": 0.25}]
    packet = {"original_query": "fixture", "innovation": {"ideas": deepcopy(original)},
              "semantic_generation": {"status": "pending"}}
    def fake_enhance(_query, ideas, **_kwargs):
        return ideas, deepcopy(metadata)
    monkeypatch.setattr(model_runtime, "enhance_ideas_with_model", fake_enhance)
    _enhance_packet_async(packet)
    assert packet["semantic_generation"] == metadata
    assert packet["innovation"]["ideas"] == original


@pytest.mark.parametrize("metadata", [None, {}, {"status": "pending"}, {"status": "UNKNOWN"},
                                       {"status": []}, "ok"])
def test_malformed_runtime_status_cannot_be_success(monkeypatch, metadata):
    def fake(packet):
        packet["semantic_generation"] = metadata
    monkeypatch.setattr(model_runtime, "enhance_criba_packet", fake)
    packet = {"semantic_generation": {"status": "pending"}}
    _enhance_packet_async(packet)
    assert packet["semantic_generation"]["status"] == "fallback"


def test_unexpected_exception_does_not_preserve_stale_success(monkeypatch):
    def fail(_packet):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(model_runtime, "enhance_criba_packet", fail)
    packet = {"semantic_generation": {"status": "ok", "enhanced_count": 99}}
    _enhance_packet_async(packet)
    assert packet["semantic_generation"] == {"status": "fallback", "error": "synthetic failure"}


def test_noop_runtime_on_missing_innovation_never_reports_ok():
    packet = {"semantic_generation": {"status": "pending"}}
    _enhance_packet_async(packet)
    assert packet["semantic_generation"]["status"] == "fallback"
