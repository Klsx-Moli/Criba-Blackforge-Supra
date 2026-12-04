"""Run a two-process *packaged EXE* GUI->CRIBA->SUPRA->disk->restore acceptance.

Automation operates only on TemporaryDirectory; screenshots come from Qt's
paint buffer and are not evidence of a human-visible interactive desktop.
The two SUPRA phases use the unmodified runtime. A separate sources phase
seeds an isolated SQLite cache and rejects egress without mocking responses.

Windows: python scripts/verify_shadow_bundle_journey.py dist/CribaShadow/CribaShadow.exe \
    --artifacts bundle-verification
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

PHASES = {"journey": "BUNDLED_JOURNEY_PASS", "restore": "BUNDLED_RESTORE_PASS"}
_PROJECT_ID = re.compile(r"astram2(?:[0-9a-f]{10}|-[0-9a-f]{32})")
_SOURCE_FIXTURE_QUERY = "Organizar la rampa de un almacén de prueba."
_SOURCE_FIXTURE_DATE = "2026-10-01T10:00:00Z"
_SOURCE_FIXTURE_TITLE = "Guía sintética de una rampa de almacén"
_SOURCE_FIXTURE_IDS = ("crossref", "github", "google_patents")



def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_exe_digest(path: Path, expected: str) -> None:
    if _file_sha256(path) != expected:
        raise RuntimeError("EXE bytes changed during acceptance")


def _artifact_digest(home: Path, project_id: str) -> str:
    if not isinstance(project_id, str) or _PROJECT_ID.fullmatch(project_id) is None:
        raise ValueError("Invalid acceptance project identity")
    path = home / "supra_state" / f"{project_id}.json"
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Persisted acceptance artifact missing")
    payload = path.read_bytes()
    document = json.loads(payload)
    if not isinstance(document, dict) or document.get("project_id") != project_id:
        raise RuntimeError("Persisted acceptance artifact identity mismatch")
    receipt = document.get("criba_dossier_receipt")
    if (not isinstance(receipt, dict)
            or receipt.get("execution_status") != "NOT_EXECUTED"
            or receipt.get("scientific_status") != "NOT_VALIDATED"):
        raise RuntimeError("Persisted acceptance receipt missing or promoted")
    return hashlib.sha256(payload).hexdigest()


def _image_matches(directory: Path, phase: str, kind: str, metadata: Any) -> bool:
    """Verify the actual PNG, not merely a plausible receipt string."""
    if not isinstance(metadata, dict):
        return False
    try:
        path = directory / f"shadow-{phase}-{kind}.png"
        if path.is_symlink() or not path.is_file():
            return False
        size = path.stat().st_size
        if not 10_000 <= size <= 100 * 1024 * 1024:
            return False
        payload = path.read_bytes()
        if len(payload) != size or len(payload) != metadata.get("bytes"):
            return False
        if payload[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
            return False
        width, height = struct.unpack(">II", payload[16:24])
        digest = hashlib.sha256(payload).hexdigest()
        colors = metadata.get("sampled_distinct_colors")
        return (
            width >= 900 and height >= 600
            and width == metadata.get("width") and height == metadata.get("height")
            and type(colors) is int and colors >= 14
            and digest == metadata.get("sha256")
        )
    except (OSError, struct.error):
        return False


def summarize(
    journey: dict[str, Any], restore: dict[str, Any], *, artifact_dir: Path | None = None,
    artifact_sha256: str | None = None,
) -> dict[str, Any]:
    """Do not promote a success if identity, evidence or either phase is absent."""
    identity = (
        isinstance(journey.get("project_id"), str)
        and _PROJECT_ID.fullmatch(journey["project_id"]) is not None
        and journey["project_id"] == restore.get("project_id")
    )
    success = bool(
        journey.get("status") == PHASES["journey"]
        and restore.get("status") == PHASES["restore"]
        and identity
        and all(type(item.get("actual_exit_code")) is int
                and item["actual_exit_code"] == 0 for item in (journey, restore))
        and journey.get("http_get_status") == restore.get("http_get_status") == 200
        and journey.get("artifact_exists") is True
        and restore.get("artifact_exists") is True
        and journey.get("receipt_execution_status") == restore.get("receipt_execution_status") == "NOT_EXECUTED"
        and journey.get("receipt_scientific_status") == restore.get("receipt_scientific_status") == "NOT_VALIDATED"
        and all(
            item.get("mode") == phase
            and item.get("status_in_viewport") is True
            and item.get("side_status_in_viewport") is True
            and item.get("ui_status_visible") is True
            and item.get("supra_tab_visible") is True
            and item.get("artifact_read_contract") == "supra-artifact-read/1"
            and item.get("provenance_source") == "PERSISTED_STATE"
            for phase, item in (("journey", journey), ("restore", restore))
        )
        and isinstance(journey.get("artifact_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", journey["artifact_sha256"]) is not None
        and journey["artifact_sha256"] == restore.get("artifact_sha256") == artifact_sha256
        and artifact_dir is not None
        and all(
            _image_matches(artifact_dir, phase, key, item.get(f"image_{key}"))
            for phase, item, key in (
                ("journey", journey, "initial"), ("journey", journey, "generated"),
                ("journey", journey, "supra"), ("restore", restore, "initial"),
                ("restore", restore, "restored"),
            )
        )
    )
    return {
        "status": "BUNDLED_E2E_PASS" if success else "BUNDLED_E2E_FAIL",
        "bundle_real_qt_callbacks": bool(success),
        "real_supra_http_readback": bool(success),
        "durable_state_restored_after_full_process_restart": bool(success),
        "project_id": journey.get("project_id") if identity else None,
        "screenshots_source": "QWidget.grab() paint buffer",
        "desktop_human_visual_review": "NOT_VERIFIED",
        "external_llm_baseline": "NOT_EXECUTED",
        "scientific_advantage": "NOT_ESTABLISHED",
        "journey": journey,
        "restore": restore,
    }


def _launch(exe: Path, home: Path, mode: str, *, expected: str = "", timeout_s: float = 185.0) -> dict[str, Any]:
    environment = os.environ.copy()
    environment["CRIBASHADOW_HOME"] = str(home)
    environment["CRIBA_MODEL_CONFIG"] = str(home / "models.json")
    environment["CRIBASHADOW_BUNDLE_PROBE"] = mode
    environment["CRIBASHADOW_EXPECTED_PROJECT_ID"] = expected
    environment.pop("SUPRA_ENDPOINT", None)
    environment.pop("QT_QPA_PLATFORM", None)
    if mode == "sources":
        environment.pop("CRIBA_IIE_EXTRA_SOURCES", None)
    report_path = home / "bundle-verification" / f"{mode}-report.json"
    process = subprocess.Popen(
        [str(exe.resolve())], cwd=str(exe.parent.resolve()), env=environment,
    )
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            exited = process.poll()
            if exited is not None:
                if report_path.is_file():
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    if not isinstance(report, dict):
                        raise ValueError("Probe report is not an object")
                    report["actual_exit_code"] = exited
                    if exited != 0:
                        report["status"] = "BUNDLED_JOURNEY_FAIL"
                    return report
                raise RuntimeError(f"{mode}: EXE exited {exited} without producing a bundle probe report")
            time.sleep(0.3)
        raise TimeoutError(f"{mode}: EXE exceeded {timeout_s}s")
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=12)


def _seed_source_fixture(home: Path) -> None:
    from criba.intelligence.contracts import EvidenceDocument, ProvenanceRecord
    from criba.intelligence.storage.store import IntelligenceStore

    with closing(IntelligenceStore(home / "intelligence.sqlite3")) as store:
        for source in _SOURCE_FIXTURE_IDS:
            doc = EvidenceDocument(
                doc_id=f"bundle-fixture-{source}", source_id=source, kind="paper",
                title=_SOURCE_FIXTURE_TITLE,
                url=f"https://example.test/warehouse/{source}",
                provenance=ProvenanceRecord(source_id=source, retrieved_at=_SOURCE_FIXTURE_DATE),
            )
            # Intentionally omit Wikipedia: the real adapters must not fall through to HTTP.
            store.cache_set(f"src:{source}:q:{_SOURCE_FIXTURE_QUERY}:n:5:[]", [doc.to_dict()], 600)


def _assert_source_fixture(home: Path, receipt: dict[str, Any]) -> None:
    run = receipt.get("run_id")
    if (
        receipt.get("mode") != "sources"
        or receipt.get("status") != "BUNDLED_SOURCES_PASS"
        or type(receipt.get("actual_exit_code")) is not int
        or receipt["actual_exit_code"] != 0
        or receipt.get("visible_partial") is not True
        or receipt.get("transport") != "CACHE_ONLY_WITH_EGRESS_TRIPWIRE"
        or type(receipt.get("transport_attempts")) is not int
        or receipt["transport_attempts"] != 0
        or not isinstance(run, str) or re.fullmatch(r"[a-f0-9]{32}", run) is None
        or not _image_matches(home / "bundle-verification", "sources", "cache-only",
                              receipt.get("image_cache-only"))
    ):
        raise RuntimeError("Frozen sources probe did not attest its actual UI result")
    path = home / "intelligence.sqlite3"
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Frozen sources fixture did not leave evidence on disk")
    # Independent query after complete process exit; the fixture seeds no document rows.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        audits = db.execute(
            "SELECT cache_key, payload FROM intel_cache WHERE cache_key LIKE 'refresh:%'"
        ).fetchall()
        docs = db.execute(
            "SELECT doc_id, source_id, title, provenance FROM intel_documents ORDER BY source_id"
        ).fetchall()
    if len(audits) != 1 or audits[0][0] != f"refresh:{run}":
        raise RuntimeError("Frozen sources UI receipt is not backed by its durable report")
    report = json.loads(audits[0][1])
    if not isinstance(report, dict) or not isinstance(report.get("totals"), dict):
        raise RuntimeError("Frozen sources audit has an invalid shape")
    totals = report["totals"]
    counters = {
        "consultas": 4, "documentos": 3, "nuevos": 3, "modificados": 0,
        "duplicados": 0, "errores": 1, "http_requests": 0,
        "cached_queries": 3, "network_queries": 0,
    }
    sources = report.get("per_source")
    if (
        not isinstance(sources, list) or not all(isinstance(row, dict) for row in sources)
        or report.get("run_id") != run or report.get("queries") != [_SOURCE_FIXTURE_QUERY]
        or report.get("profile") != "general" or report.get("state") != "partial"
        or report.get("report_persisted") is not True or report.get("persisted") is not True
        or report.get("offline") is not True or report.get("network_acquisition") is not False
        or any(type(totals.get(key)) is not int or totals[key] != value
               for key, value in counters.items())
        or len(sources) != 4
        or {row["source_id"] for row in sources} != {*_SOURCE_FIXTURE_IDS, "wikipedia"}
        or any(row["offline_blocked"] is not (row["source_id"] == "wikipedia")
               for row in sources)
    ):
        raise RuntimeError("Durable sources audit did not record the intentional cache miss")
    observed = []
    for doc_id, source, title, raw_provenance in docs:
        provenance = json.loads(raw_provenance)
        if not isinstance(provenance, dict) or provenance.get("source_id") != source:
            raise RuntimeError("Frozen source document lost its provenance")
        observed.append((doc_id, source, title, provenance.get("retrieved_at")))
    if observed != [
        (f"bundle-fixture-{source}", source, _SOURCE_FIXTURE_TITLE, _SOURCE_FIXTURE_DATE)
        for source in _SOURCE_FIXTURE_IDS
    ]:
        raise RuntimeError("Frozen sources refresh did not preserve the expected evidence")


def _verify_frozen_sources(exe: Path, artifacts: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="criba-shadow-release-") as temp:
        home = Path(temp) / "isolated-state"
        _seed_source_fixture(home)
        try:
            receipt = _launch(exe, home, "sources", timeout_s=50)
            _assert_source_fixture(home, receipt)
        finally:
            source = home / "bundle-verification"
            if source.is_dir():
                for path in source.iterdir():
                    if path.is_file() and path.suffix.lower() in {".png", ".json"}:
                        shutil.copy2(path, artifacts / path.name)
    return {
        "status": receipt["status"], "durable_evidence_verified": True,
        "source_network_requests": 0, "deliberate_cache_miss": "wikipedia",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--artifacts", type=Path, default=Path("bundle-verification"))
    args = parser.parse_args(argv)
    result: dict[str, Any] = {
        "status": "BUNDLED_E2E_FAIL", "desktop_human_visual_review": "NOT_VERIFIED",
    }
    try:
        if os.name != "nt":
            raise RuntimeError("EXE end-to-end acceptance requires Windows")
        if args.exe.name.lower() != "cribashadow.exe" or not args.exe.is_file():
            raise RuntimeError("Expected a built CribaShadow.exe file")
        exe_sha256 = _file_sha256(args.exe)
        with tempfile.TemporaryDirectory(prefix="criba-shadow-release-") as temp:
            home = Path(temp) / "isolated-state"
            try:
                journey = _launch(args.exe, home, "journey")
                result["journey"] = journey
                if journey.get("status") == "BUNDLED_JOURNEY_PASS":
                    before_restore = _artifact_digest(home, journey["project_id"])
                    _require_exe_digest(args.exe, exe_sha256)
                    restore = _launch(args.exe, home, "restore", expected=journey["project_id"])
                    result["restore"] = restore
                    after_restore = _artifact_digest(home, journey["project_id"])
                    durable_digest = before_restore if before_restore == after_restore else None
                    result = summarize(journey, restore, artifact_dir=home / "bundle-verification",
                                       artifact_sha256=durable_digest)
                else:
                    result = {"status": "BUNDLED_E2E_FAIL", "journey": journey,
                              "restore": {"status": "NOT_EXECUTED"},
                              "desktop_human_visual_review": "NOT_VERIFIED"}
            finally:
                source = home / "bundle-verification"
                args.artifacts.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    for path in source.iterdir():
                        if path.is_file() and path.suffix.lower() in {".png", ".json"}:
                            shutil.copy2(path, args.artifacts / path.name)
            if result["status"] == "BUNDLED_E2E_PASS":
                result = summarize(journey, restore, artifact_dir=args.artifacts,
                                   artifact_sha256=durable_digest)
            if result["status"] == "BUNDLED_E2E_PASS":
                _require_exe_digest(args.exe, exe_sha256)
                result["sources"] = _verify_frozen_sources(args.exe, args.artifacts)
            _require_exe_digest(args.exe, exe_sha256)
            result["exe_sha256"] = exe_sha256
    except (
        RuntimeError, ValueError, OSError, KeyError, TypeError, sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        result.update(status="BUNDLED_E2E_FAIL", bundle_real_qt_callbacks=False,
                      real_supra_http_readback=False,
                      durable_state_restored_after_full_process_restart=False)
        result["error"] = f"{type(exc).__name__}: {exc}"
    args.artifacts.mkdir(parents=True, exist_ok=True)
    (args.artifacts / "bundle-e2e-result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        k: value for k, value in result.items() if k not in {"journey", "restore"}
    }, ensure_ascii=False))
    return 0 if result["status"] == "BUNDLED_E2E_PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
