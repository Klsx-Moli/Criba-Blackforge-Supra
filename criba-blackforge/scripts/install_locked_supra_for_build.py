"""Install the locked SUPRA additions without changing the CRIBA build environment."""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

SUPRA_ADDITIONS = frozenset({"httptools", "python-multipart", "watchfiles", "websockets"})


def locked_additions(lock: Path) -> dict[str, tuple[str, str]]:
    packages = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
    result = {}
    for name in sorted(SUPRA_ADDITIONS):
        matches = [package for package in packages if package["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"{name}: expected exactly one SUPRA lock entry")
        (package,) = matches
        version = package["version"]
        if not re.fullmatch(r"[a-zA-Z0-9.+!_-]+", version):
            raise ValueError(f"{name}: invalid SUPRA lock version")
        hashes = sorted({wheel["hash"] for wheel in package.get("wheels", ())})
        if not hashes or not all(re.fullmatch(r"sha256:[0-9a-f]{64}", digest) for digest in hashes):
            raise ValueError(f"{name}: missing or invalid SUPRA wheel hashes")
        result[name] = (
            f"{name}=={version}",
            " ".join(f"--hash={digest}" for digest in hashes),
        )
    return result


def additive_inventory(before: set[str], pins: set[str]) -> set[str]:
    pin_names = {pin.partition("==")[0] for pin in pins}
    for line in before:
        name = re.split(r"==| @ ", line, maxsplit=1)[0].lower().replace("_", "-")
        if name in pin_names and line not in pins:
            raise ValueError(f"{name}: SUPRA pin would replace a CRIBA lock entry")
    return before | pins


def install(python: Path, supra: Path) -> None:
    def uv_pip(action: str, *args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["uv", "pip", action, "--python", str(python), *args],
            check=True,
            text=True,
            capture_output=capture,
        )

    def inventory() -> set[str]:
        return set(uv_pip("freeze", "--exclude-editable", capture=True).stdout.splitlines())

    additions = locked_additions(supra / "uv.lock")
    expected = additive_inventory(inventory(), {pin for pin, _ in additions.values()})
    with tempfile.TemporaryDirectory(prefix="cbs-supra-lock-") as directory:
        requirements = Path(directory) / "requirements.txt"
        requirements.write_text(
            "".join(f"{pin} {hashes}\n" for pin, hashes in additions.values()),
            encoding="ascii",
        )
        uv_pip("install", "--no-deps", "--require-hashes", "-r", str(requirements))
        uv_pip("install", "--no-deps", "-e", str(supra))
    if inventory() != expected:
        raise RuntimeError("SUPRA installation changed the locked CRIBA dependency inventory")
    uv_pip("check")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--supra", type=Path, required=True)
    args = parser.parse_args()
    install(args.python, args.supra.resolve(strict=True))
