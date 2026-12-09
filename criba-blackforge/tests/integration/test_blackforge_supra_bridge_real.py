"""C7 - the BLACKFORGE case bridge against a REAL SUPRA service.

No mock on the path: a real uvicorn subprocess of the SUPRA component answers
/health, the POST with the CRIBA dossier envelope and the project readback.
The bridge must keep the case lineage intact and refuse to promote a case whose
evidence is only GENERATED, even when the workflow completes.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
SUPRA_SRC = REPO.parent / "supra" / "src"

pytestmark = pytest.mark.integration

_LIVE_TEMP_DIRS: list[tempfile.TemporaryDirectory] = []


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_supra(storage: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}"
    log_path = storage.parent / "bridge-uvicorn.log"
    log_path.write_text("", encoding="utf-8")
    with log_path.open("a", encoding="utf-8") as handle:
        process = subprocess.Popen(
            [
                sys.executable, "-m", "uvicorn", "supra_agentic.service:app",
                "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
            ],
            cwd=str(REPO.parent / "supra"),
            stdout=handle, stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "PYTHONPATH": str(SUPRA_SRC),
                "SUPRA_STORAGE_DIR": str(storage),
                "SUPRA_USE_MODEL": "false",
            },
        )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            health = httpx.get(f"{endpoint}/health", timeout=1.0, trust_env=False)
            if health.status_code == 200 and health.json().get(
                "service"
            ) == "supra-agentic-taskmaster":
                return process, endpoint
        except (httpx.RequestError, ValueError):
            pass
        time.sleep(0.1)
    process.terminate()
    raise AssertionError(
        "el servidor SUPRA real no respondió /health: "
        + log_path.read_text(encoding="utf-8")[-2000:]
    )


@pytest.fixture()
def real_supra(monkeypatch):
    if not (SUPRA_SRC / "supra_agentic").is_dir():  # pragma: no cover
        pytest.skip("SUPRA source not present")
    import importlib.util

    if not importlib.util.find_spec("uvicorn"):  # pragma: no cover
        pytest.skip("uvicorn not available for the SUPRA service")
    tmpdir = tempfile.TemporaryDirectory(prefix="astra-bridge-supra-")
    _LIVE_TEMP_DIRS.append(tmpdir)
    process, endpoint = _start_supra(Path(tmpdir.name))
    monkeypatch.setenv("SUPRA_ENDPOINT", endpoint)
    try:
        yield endpoint
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()


def _case_and_dossier():
    from criba.blackforge_supra_bridge import build_case_dossier, build_lineage

    lineage = build_lineage(
        case_id="blackforge-real-slice",
        revision=1,
        scope=("snapshot:authz-1", "exclusion:sin-ejecucion-contra-objetivos"),
        authorization="NONE",
        evidence_origins=["GENERATED"],
        mechanism="herencia rol -> regla",
        protocol="H1 predice DIRECT; H2 predice INHERITED",
    )
    dossier = build_case_dossier(
        lineage,
        problema="Reducir permisos excesivos de un agente sin perder trazabilidad",
        hipotesis="El permiso se hereda de un rol",
        mecanismo="herencia rol -> regla",
        prueba={
            "afirmacion_decisiva": "resolver el modelo y observar la ruta",
            "alternativa_explicativa": "regla directa al usuario",
            "intervencion_prueba": "resolver el modelo con el export declarativo",
            "observable": "ruta de herencia resuelta",
            "resultado_favorable_mecanismo": "la ruta incluye un rol",
            "resultado_favorable_alternativa": "sin ruta, regla directa",
            "regla_decision": "INHERITED -> H2; DIRECT -> H1",
            "condicion_fracaso": "veredicto ABSENT o INDETERMINATE",
        },
    )
    return lineage, dossier


def test_case_bridge_round_trip_against_real_supra(real_supra):
    from criba.blackforge_supra_bridge import send_case_dossier

    lineage, dossier = _case_and_dossier()
    report = send_case_dossier(
        dossier, lineage,
        objective="Reducir permisos excesivos de un agente sin perder trazabilidad",
    )
    assert report["health"]["service"] == "supra-agentic-taskmaster"
    assert report["project_id"] == "bf-blackforge-real-slice"
    read = report["read"]
    assert read["project_id"] == report["project_id"]
    # Channels are reported separately, never collapsed into one success.
    for channel in (
        "status", "workflow_status", "verification_status",
        "secure_sandbox_status", "scientific_status",
    ):
        assert channel in read, channel
    # Generated evidence can never be promoted, even after a completed workflow.
    assert report["promotion"]["status"] != "VALIDATED"
    assert report["promotion"]["reason"] == "EVIDENCE_ORIGIN_NOT_OBSERVED_ACCREDITED"
    assert report["promotion"]["scientific_status"] == read["scientific_status"]


def test_bridge_refuses_a_service_that_is_not_supra(monkeypatch):
    from criba.blackforge_supra_bridge import send_case_dossier

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(
            200, json={"status": "healthy", "service": "otro", "version": "1"}
        )

    lineage, dossier = _case_and_dossier()
    monkeypatch.setenv("SUPRA_ENDPOINT", "http://127.0.0.1:9")
    with pytest.raises(ValueError, match="no se identifica"):
        send_case_dossier(
            dossier, lineage, objective="objetivo de prueba",
            transport=httpx.MockTransport(handler),
        )
