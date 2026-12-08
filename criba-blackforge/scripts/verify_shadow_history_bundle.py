"""Verify the exact packaged Shadow History twice on a fresh isolated profile."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

BAD_ID = "history-probe-mismatched-identity"
BAD_QUERY = "Historial de prueba: la consulta ajena no debe activarse."


def launch(exe: Path, work: Path, out: Path, mode: str, offscreen: bool) -> dict:
    home = work / "isolated-state"
    # Start clean instead of inheriting model keys, external services or proxy settings.
    env = {key: os.environ[key] for key in ("Path", "PATH", "SystemRoot", "WINDIR")
           if key in os.environ}
    system_tmp = str(work.parent)
    env.update(HOME=str(work), USERPROFILE=str(work), LOCALAPPDATA=str(work / "local"),
               APPDATA=str(work / "roaming"), CRIBASHADOW_HOME=str(home),
               CRIBA_MODEL_CONFIG=str(home / "model-disabled.json"),
               SUPRA_USE_MODEL="false", CRIBA_CATALOG_OFFLINE="1",
               CRIBA_INVENTAR_OFFLINE="1", NO_PROXY="127.0.0.1,localhost",
               CRIBASHADOW_BUNDLE_PROBE=mode, TMPDIR=system_tmp, TEMP=system_tmp, TMP=system_tmp)
    cmd = [str(exe)]
    if offscreen:
        config = work / "qt-offscreen.json"
        config.write_text(json.dumps({"screens": [{"name": "synthetic", "width": 1600,
            "height": 1000, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1.0}]}), "utf-8")
        cmd.extend(["-platform", f"offscreen:configfile={config}"])
    with (out / f"{mode}.log").open("wb") as stream:
        result = subprocess.run(cmd, cwd=exe.parent, env=env, stdout=stream,
                                stderr=subprocess.STDOUT, timeout=40, check=False)
    report = home / "bundle-verification" / f"{mode}-report.json"
    if not report.is_file():
        raise RuntimeError(f"No {mode} receipt; exit {result.returncode} (see log)")
    shutil.copyfile(report, out / report.name)
    details = json.loads(report.read_text("utf-8"))
    if result.returncode or details.get("status") != f"BUNDLED_{mode.upper()}_PASS":
        raise RuntimeError(f"{mode} did not pass; see {report.name}")
    image_kind = "saved" if mode == "history-save" else "restored"
    image = report.parent / f"shadow-{mode}-{image_kind}.png"
    if (details.get("app") != "PACKAGED_EXE" or not image.is_file()
            or hashlib.sha256(image.read_bytes()).hexdigest()
            != details[f"image_{image_kind}"]["sha256"]):
        raise RuntimeError("Probe did not attest a matching packaged Qt paint capture")
    shutil.copyfile(image, out / image.name)
    return details


def plant_mismatch(db: Path, receipt: dict) -> None:
    if db.is_symlink() or db.parent.name != "isolated-state":
        raise RuntimeError("The synthetic mismatch requires an isolated probe database")
    with closing(sqlite3.connect(db)) as con, con:
        rows = con.execute(
            "SELECT id, created_at, query, current_id, packet_json FROM sessions"
        ).fetchall()
        if len(rows) != 1:
            raise RuntimeError("Fixture expects exactly one genuine first-process row")
        ident, timestamp, query, current_id, packet_json = rows[0]
        if (ident != receipt["session_id"] or query != receipt["query"]
                or hashlib.sha256(packet_json.encode()).hexdigest() != receipt["packet_sha256"]):
            raise RuntimeError("Independent SQLite readback disagrees with Save receipt")
        con.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)",
            (BAD_ID, timestamp, hashlib.sha256(BAD_QUERY.encode()).hexdigest(), BAD_QUERY,
             current_id, "ACTIVATED", '{"qa_fixture":true}', packet_json, "[]"),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("output", type=Path, help="new directory for acceptance evidence")
    parser.add_argument("--sha256", required=True, help="expected SHA-256 of exact executable")
    parser.add_argument("--offscreen", action="store_true", help="Qt offscreen, no native claim")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    expected = args.sha256.strip().lower()
    if hashlib.sha256(exe.read_bytes()).hexdigest() != expected:
        raise RuntimeError("Executable does not match expected SHA-256")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="criba-shadow-release-history-") as name:
        work = Path(name).resolve(strict=True)
        saving = launch(exe, work, out, "history-save", args.offscreen)
        plant_mismatch(work / "isolated-state" / "criba.sqlite3", saving)
        reopening = launch(exe, work, out, "history-reopen", args.offscreen)
    if (reopening["session_id"] != saving["session_id"]
            or reopening["packet_sha256"] != saving["packet_sha256"]
            or not reopening["restored_after_new_process"]
            or not reopening["mismatch_rejected"]
            or hashlib.sha256(exe.read_bytes()).hexdigest() != expected):
        raise RuntimeError("Save/reopen/executable identity diverged")
    summary = {
        "status": "HISTORY_PACKAGED_PASS", "exe_sha256": expected,
        "platform": os.name, "qt_offscreen": args.offscreen,
        "desktop_visual_acceptance": "NOT_VERIFIED",
        "save": saving, "reopen": reopening,
    }
    (out / "HISTORY_ACCEPTANCE.json").write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
    print("HISTORY_PACKAGED_PASS")


if __name__ == "__main__":
    main()
