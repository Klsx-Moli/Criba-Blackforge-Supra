"""The offline comparator must ignore fresh IDs, not invalid authority."""

import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest
from supra_agentic.models import ProjectPosture, verification_binding_matches


def load_probe():
    path = Path(__file__).resolve().parents[1] / "scripts" / "anti_goodhart_g3_probe.py"
    spec = importlib.util.spec_from_file_location("f60_g3_probe", path)
    assert spec and spec.loader
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


@pytest.mark.parametrize("field", ["report_sha256", "context_sha256", "generation", "version"])
def test_invalid_binding_changes_semantic_comparison(tmp_path, field):
    probe = load_probe()
    first, _ = probe._run_d("Design a bounded deterministic service", tmp_path, "a")
    second, _ = probe._run_d("Design a bounded deterministic service", tmp_path, "b")
    parsed = ProjectPosture.model_validate(first)
    assert parsed.verification is not None
    assert verification_binding_matches(parsed, parsed.verification)
    expected = probe._normalized_public(first)
    assert expected == probe._normalized_public(second)
    altered = deepcopy(second)
    altered["verification"]["verification_binding"][field] = "invalid"
    assert probe._normalized_public(altered) != expected
    assert probe._normalized_public(second) == expected


def test_changed_revision_cannot_hide_stale_report(tmp_path):
    probe = load_probe()
    first, _ = probe._run_d("Design a bounded deterministic service", tmp_path, "a")
    changed = deepcopy(first)
    changed["candidate_revision"] = "revision-" + "0" * 32
    assert probe._normalized_public(first) != probe._normalized_public(changed)
