"""Probe on real Qt source widgets; not a claim of Windows EXE execution."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def observed_receipt(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("triz-qt-receipt")
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield _drive_profile(tmp_path, monkeypatch)


def _drive_profile(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication

    root = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.syspath_prepend(str(root / "shadow_ui"))
    monkeypatch.syspath_prepend(str(root / "scripts"))
    from shadow_bundle_probe import drive_triz_sidebar
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    win = ShadowWindow(database=str(tmp_path / "criba.sqlite3"))
    win.show()
    try:
        # Only the Windows process-exit envelope is synthetic. The receipt is
        # read from a real open modal after its own buttons and dispatcher ran.
        receipt = drive_triz_sidebar(win) | {
            "mode": "techniques", "status": "BUNDLED_TECHNIQUES_OBSERVED",
            "actual_exit_code": 0,
        }
        return receipt
    finally:
        win.close()
        app.processEvents()


def test_real_sidebar_result_and_independent_receipt_gate(observed_receipt):
    from verify_shadow_bundle_techniques import verify_receipt

    receipt = observed_receipt
    verify_receipt(receipt)
    for key, bad in [
        ("actual_exit_code", False), ("actual_exit_code", 1),
        ("invalid_message", "stale"), ("mode", "sources"), ("status", "PASS"),
    ]:
        with pytest.raises(RuntimeError):
            verify_receipt(receipt | {key: bad})
    for key, bad in [
        ("matrix_available", 0), ("validation", "PASS"),
        ("selection_source", "MATRIX"), ("protect", "wrong"),
    ]:
        modified = copy.deepcopy(receipt)
        modified["rendered"]["results"][0][key] = bad
        with pytest.raises(RuntimeError):
            verify_receipt(modified)
    modified = copy.deepcopy(receipt)
    modified["rendered"]["results"][0]["prompts"].reverse()
    with pytest.raises(RuntimeError):
        verify_receipt(modified)


@pytest.mark.parametrize("mutate_binary", [False, True])
def test_verifier_accepts_only_same_executable_bytes(
    observed_receipt, tmp_path, monkeypatch, mutate_binary,
):
    from types import SimpleNamespace

    import verify_shadow_bundle_techniques as gate

    monkeypatch.setattr(gate, "os", SimpleNamespace(name="nt"))
    fake = tmp_path / "CribaShadow.exe"
    fake.write_bytes(b"synthetic inert test bytes")
    output = tmp_path / "reports"
    calls = []

    def stub(exe, home, mode, *, timeout_s):
        calls.append((exe, home.name, mode, timeout_s))
        if mutate_binary:
            exe.write_bytes(b"changed inert bytes")
        return observed_receipt

    monkeypatch.setattr(gate, "_launch", stub)
    code = gate.main([str(fake), "--artifacts", str(output)])
    result = json.loads((output / "bundle-techniques-result.json").read_text())
    assert calls == [(fake, "isolated-state", "techniques", 50)]
    if mutate_binary:
        assert code == 2 and result["status"] == "BUNDLED_TECHNIQUES_FAIL"
    else:
        assert code == 0 and result["status"] == "BUNDLED_TECHNIQUES_PASS"
        assert result["contradiction_mining"] == "NOT_EXECUTED"
