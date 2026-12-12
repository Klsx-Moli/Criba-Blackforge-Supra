"""Verify manual TRIZ preparation inside a built Windows Shadow executable."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from verify_shadow_bundle_journey import _file_sha256, _launch, _require_exe_digest


def verify_receipt(receipt: dict[str, Any]) -> None:
    rendered = receipt.get("rendered")
    if (
        receipt.get("mode") != "techniques"
        or receipt.get("status") != "BUNDLED_TECHNIQUES_OBSERVED"
        or type(receipt.get("actual_exit_code")) is not int
        or receipt["actual_exit_code"] != 0
        or receipt.get("invalid_message") != "Error: los parámetros deben ser un objeto JSON"
        or not isinstance(rendered, dict)
        or rendered.get("technique") != "T057"
        or rendered.get("operator") != "criba.intelligence.invention.triz.prepare_declared_tradeoff"
    ):
        raise RuntimeError("Frozen TRIZ receipt did not record the real T057 interaction")
    rows = rendered.get("results")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RuntimeError("Frozen T057 JSON has no single tradeoff")
    row = rows[0]
    prompts = row.get("prompts")
    if (
        row.get("input_status") != "USER_DECLARED_UNVERIFIED"
        or row.get("selection_source") != "CALLER"
        or row.get("validation") != "NOT_VERIFIED"
        or row.get("matrix_available") is not False
        or row.get("improve") != "Reducir peso" or row.get("protect") != "Conservar rigidez"
        or not isinstance(prompts, list) or len(prompts) != 2
        or any(not isinstance(p, dict) for p in prompts)
        or [p.get("number") for p in prompts] != [23, 3]
        or any(not isinstance(p.get("prompt"), str)
               or "Reducir peso" not in p["prompt"]
               or "Conservar rigidez" not in p["prompt"] for p in prompts)
        or prompts[0]["prompt"] == prompts[1]["prompt"]
    ):
        raise RuntimeError("Frozen T057 altered the manual tradeoff or its limits")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--artifacts", type=Path, default=Path("bundle-verification"))
    args = parser.parse_args(argv)
    result: dict[str, Any] = {"status": "BUNDLED_TECHNIQUES_FAIL"}
    try:
        if os.name != "nt" or args.exe.name.lower() != "cribashadow.exe" or not args.exe.is_file():
            raise RuntimeError("T057 packaged acceptance needs a built Windows CribaShadow.exe")
        digest = _file_sha256(args.exe)
        with tempfile.TemporaryDirectory(prefix="criba-shadow-release-") as temp:
            home = Path(temp) / "isolated-state"
            try:
                receipt = _launch(args.exe, home, "techniques", timeout_s=50)
                verify_receipt(receipt)
                _require_exe_digest(args.exe, digest)
            finally:
                source = home / "bundle-verification" / "techniques-report.json"
                if source.is_file():
                    args.artifacts.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, args.artifacts / source.name)
        result = {
            "status": "BUNDLED_TECHNIQUES_PASS", "exe_sha256": digest,
            "technique": "T057", "contradiction_mining": "NOT_EXECUTED",
            "desktop_human_visual_review": "NOT_VERIFIED",
        }
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    args.artifacts.mkdir(parents=True, exist_ok=True)
    (args.artifacts / "bundle-techniques-result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "BUNDLED_TECHNIQUES_PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
