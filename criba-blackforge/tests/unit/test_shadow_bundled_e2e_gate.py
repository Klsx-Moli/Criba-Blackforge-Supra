"""Contract: a Qt startup, stale artifact or synthetic proposal cannot pass M2/M3."""
from copy import deepcopy
import hashlib
import struct
import zlib
from types import SimpleNamespace

import pytest


def test_deterministic_bundle_probe_does_not_call_the_cloud_generate_button(monkeypatch):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_bundle_probe import BundleProbe

    calls = []
    window = SimpleNamespace(problem="")
    window.header = SimpleNamespace(problem_input=SimpleNamespace(
        setText=lambda value: setattr(window, "problem", value),
        returnPressed=SimpleNamespace(emit=lambda: None)))
    window.topcards = SimpleNamespace(btn_gen=SimpleNamespace(
        isEnabled=lambda: True, click=lambda: pytest.fail("cloud button is not a deterministic probe")))
    monkeypatch.setattr("criba.ui.actions.on_generar", lambda win: calls.append(win))
    probe = SimpleNamespace(window=window, mode="journey", screenshot=lambda _kind: None,
                            timer=SimpleNamespace(start=lambda: None),
                            fail=lambda error: pytest.fail(str(error)))
    BundleProbe.begin(probe)
    assert calls == [window]


from scripts.verify_shadow_bundle_journey import summarize


def _image(path, payload):
    path.write_bytes(payload)
    return {"sampled_distinct_colors": 31, "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(), "width": 900, "height": 600}


def _valid(tmp_path):
    # Genuine PNG bytes, solely a synthetic fixture for receipt validation.
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    width, height = 900, 600
    row = bytes(i % 256 for i in range(width * 3))
    raw = b"".join(b"\0" + bytes((value + y) % 256 for value in row) for y in range(height))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))
    common = {
        "project_id": "astram2a1b2c3d4e5",
        "http_get_status": 200, "artifact_exists": True,
        "receipt_execution_status": "NOT_EXECUTED",
        "receipt_scientific_status": "NOT_VALIDATED",
        "actual_exit_code": 0,
        "status_in_viewport": True, "side_status_in_viewport": True,
        "ui_status_visible": True, "supra_tab_visible": True,
        "artifact_read_contract": "supra-artifact-read/1",
        "provenance_source": "PERSISTED_STATE", "artifact_sha256": "b" * 64,
    }
    journey = dict(common, status="BUNDLED_JOURNEY_PASS", mode="journey")
    restore = dict(common, status="BUNDLED_RESTORE_PASS", mode="restore")
    for phase, report, kinds in (("journey", journey, ("initial", "generated", "supra")),
                                  ("restore", restore, ("initial", "restored"))):
        for kind in kinds:
            report[f"image_{kind}"] = _image(tmp_path / f"shadow-{phase}-{kind}.png", png)
    return journey, restore


def test_two_process_bundle_journey_produces_only_technical_pass(tmp_path):
    a, b = _valid(tmp_path)
    verdict = summarize(a, b, artifact_dir=tmp_path, artifact_sha256="b" * 64)
    assert verdict["status"] == "BUNDLED_E2E_PASS"
    assert verdict["desktop_human_visual_review"] == "NOT_VERIFIED"
    assert verdict["scientific_advantage"] == "NOT_ESTABLISHED"
    assert verdict["external_llm_baseline"] == "NOT_EXECUTED"


@pytest.mark.parametrize("mutation", [
    "first_missing", "second_missing", "id_forged", "http_bad",
    "no_disk", "execution_forged", "science_forged", "image_missing",
    "image_blank", "no_id", "first_crashed", "second_crashed"
])
def test_mutation_cannot_make_bundle_gate_pass(mutation, tmp_path):
    a, b = deepcopy(_valid(tmp_path))
    if mutation == "first_missing":
        a["status"] = "STARTUP_SMOKE_PASS"
    elif mutation == "second_missing":
        b["status"] = "NOT_EXECUTED"
    elif mutation == "id_forged":
        b["project_id"] = "astram2-different"
    elif mutation == "http_bad":
        a["http_get_status"] = 500
    elif mutation == "no_disk":
        b["artifact_exists"] = False
    elif mutation == "execution_forged":
        a["receipt_execution_status"] = "EXECUTED"
    elif mutation == "science_forged":
        b["receipt_scientific_status"] = "VALIDATED"
    elif mutation == "image_missing":
        del b["image_restored"]
    elif mutation == "image_blank":
        a["image_generated"]["sampled_distinct_colors"] = 1
    elif mutation == "no_id":
        a["project_id"] = b["project_id"] = ""
    elif mutation == "first_crashed":
        a["actual_exit_code"] = 3
    elif mutation == "second_crashed":
        b["actual_exit_code"] = 2
    verdict = summarize(a, b, artifact_dir=tmp_path, artifact_sha256="b" * 64)
    assert verdict["status"] == "BUNDLED_E2E_FAIL"


def test_restart_provenance_accepts_only_honest_sources():
    from pathlib import Path
    import sys

    shadow = Path(__file__).resolve().parents[2] / "shadow_ui"
    if str(shadow) not in sys.path:
        sys.path.insert(0, str(shadow))
    from shadow_bundle_probe import restored_provenance_is_honest

    prefix = "Resultado PREVIO recuperado mediante GET de "
    assert restored_provenance_is_honest(
        prefix + "la caché del proceso SUPRA (copia durable sin verificar)"
        + " · copia durable verificada contra la caché"
    )
    assert restored_provenance_is_honest(
        prefix + "el estado persistido · copia durable verificada desde el artefacto"
    )
    for invalid in (
        prefix + "la caché del proceso SUPRA · copia durable AUSENTE",
        prefix + "el estado persistido · copia durable verificada contra la caché",
        prefix + "la caché del proceso SUPRA · copia durable verificada desde el artefacto",
        "Copia recuperada sin GET",
    ):
        assert not restored_provenance_is_honest(invalid)
