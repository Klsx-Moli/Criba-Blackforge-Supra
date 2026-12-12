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

def test_case_retry_after_lost_reply_and_client_restart(real_supra, tmp_path):
    """The first POST commits remotely, but a fresh client must recover its identity."""
    from criba.blackforge_supra_bridge import send_case_dossier
    from criba.supra_dossier import guardar_dossier_blackforge_reutilizable

    class LosePostReply(httpx.HTTPTransport):
        def handle_request(self, request):
            response = super().handle_request(request)
            if request.method == "POST":
                assert response.status_code == 201
                response.close()
                raise httpx.ReadTimeout("first reply lost after commit", request=request)
            return response

    lineage, draft = _case_and_dossier()
    _, persisted = guardar_dossier_blackforge_reutilizable(draft, tmp_path)
    objective = "Synthetic BLACKFORGE retry with one stable dossier"
    with pytest.raises(httpx.ReadTimeout, match="first reply lost"):
        send_case_dossier(persisted, lineage, objective=objective, transport=LosePostReply())

    script = """
import json, runpy, sys
from pathlib import Path
from criba.blackforge_supra_bridge import send_case_dossier
from criba.supra_dossier import guardar_dossier_blackforge_reutilizable
fixture = runpy.run_path(sys.argv[1])
lineage, draft = fixture["_case_and_dossier"]()
_, restored = guardar_dossier_blackforge_reutilizable(draft, Path(sys.argv[2]))
report = send_case_dossier(restored, lineage, objective=sys.argv[3])
print(json.dumps({
    "new_draft": draft["dossier_id"],
    "saved_dossier": restored["dossier_id"],
    "created_at": restored["creado_at"],
    "replayed": report["idempotent_replay"],
    "project": report["project_id"],
    "promotion": report["promotion"]["status"],
    "receipt": report["read"]["posture"]["criba_dossier_receipt"]["criba_dossier_id"],
}))
"""
    output = subprocess.run(
        [sys.executable, "-c", script, str(Path(__file__).resolve()), str(tmp_path), objective],
        cwd=REPO, check=True, capture_output=True, text=True, timeout=40,
    )
    import json

    restored = json.loads(output.stdout)
    assert restored["new_draft"] != persisted["dossier_id"]
    assert restored["saved_dossier"] == restored["receipt"] == persisted["dossier_id"]
    assert restored["created_at"] == persisted["creado_at"]
    assert restored["replayed"] is True
    assert restored["project"] == "bf-blackforge-real-slice"
    assert restored["promotion"] == "MECHANISM_PROPOSED_UNVALIDATED"
    assert len((tmp_path / "dossiers.jsonl").read_bytes().splitlines()) == 1


def test_restart_reuses_exact_legacy_blackforge_intent(tmp_path):
    from criba.supra_dossier import guardar_dossier, guardar_dossier_blackforge_reutilizable

    _, first = _case_and_dossier()
    path = guardar_dossier(first, tmp_path)
    before = path.read_bytes()
    _, retry = _case_and_dossier()
    assert first["dossier_id"] != retry["dossier_id"]
    assert guardar_dossier_blackforge_reutilizable(retry, tmp_path) == (path, first)
    assert path.read_bytes() == before


def test_changed_blackforge_case_revision_is_not_sent_as_retry(tmp_path):
    from criba.supra_dossier import guardar_dossier_blackforge_reutilizable

    _, first = _case_and_dossier()
    path, _ = guardar_dossier_blackforge_reutilizable(first, tmp_path)
    before = path.read_bytes()
    _, retry = _case_and_dossier()
    retry["problema"] = "Una intención diferente no es un reintento"
    with pytest.raises(ValueError, match="contenido.*cambió"):
        guardar_dossier_blackforge_reutilizable(retry, tmp_path)
    assert path.read_bytes() == before


def test_two_legacy_blackforge_intents_are_not_guessed(tmp_path):
    from criba.supra_dossier import guardar_dossier, guardar_dossier_blackforge_reutilizable

    _, first = _case_and_dossier()
    _, second = _case_and_dossier()
    path = guardar_dossier(first, tmp_path)
    guardar_dossier(second, tmp_path)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="varios dossiers"):
        guardar_dossier_blackforge_reutilizable(second, tmp_path)
    assert path.read_bytes() == before


def test_bridge_does_not_confirm_a_mismatched_readback(real_supra):
    from criba.blackforge_supra_bridge import send_case_dossier
    from criba.integrations.supra_client import SupraClientError

    class StaleReadReceipt(httpx.HTTPTransport):
        def handle_request(self, request):
            response = super().handle_request(request)
            if request.method != "GET" or not request.url.path.startswith("/api/v1/projects/"):
                return response
            assert response.status_code == 200
            response.read()
            payload = response.json()
            payload["posture"]["criba_dossier_receipt"]["criba_dossier_id"] = "dossier-old"
            response.close()
            return httpx.Response(200, json=payload, request=request)

    lineage, dossier = _case_and_dossier()
    with pytest.raises(SupraClientError, match="no coincide"):
        send_case_dossier(dossier, lineage, objective="Synthetic readback", transport=StaleReadReceipt())
