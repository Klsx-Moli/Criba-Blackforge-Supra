"""M2 · E2E de la SLICE VERTICAL REAL, sin mocks en la ruta certificada.

  ShadowWindow (offscreen) -> botón real -> actions.on_supra_vertical
  -> núcleo determinista de CRIBA -> dossier real -> SupraClient real (httpx/TCP)
  -> uvicorn supra_agentic.service:app real -> persistencia en disco
  -> GET /api/v1/projects/{id} -> la interfaz muestra el estado
  -> reinicio del servidor -> GET de nuevo

El servidor SUPRA es un SUBPROCESSO real de su propio componente; no hay
TestClient, ni MockTransport, ni monkeypatch del cliente en esta ruta. El
dossier que se inspecciona se CAPTURA envolviendo el despacho (no
sustituyéndolo), de modo que el objeto observado es el que cruzó la red.

El recorrido se ejecuta UNA vez por módulo y las aserciones leen ese resultado:
cuatro recorridos idénticos sólo multiplicarían el tiempo sin añadir cobertura.

Este archivo es el criterio de aceptación de la tarjeta: si esto pasa, un
usuario puede pulsar desde Shadow y ver un estado real de SUPRA.

Sentinela de mutación:
  * eliminar el GET de ``_execute_supra_vertical`` ->
    ``test_slice_reads_real_state_back_into_the_interface``
  * hardcodear ``status="success"`` en la UI ->
    ``test_blocked_is_shown_as_blocked_not_as_success``
  * rellenar una obligación del protocolo con un placeholder -> este archivo entero
  * romper el read path -> ``test_m2_read_path_channels.py``
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
SUPRA_SRC = REPO.parent / "supra" / "src"
CRIBA_SRC = REPO / "src"
SHADOW_UI = REPO / "shadow_ui"

pytest.importorskip("PySide6")

# The SUPRA venv is a separate component environment; each side runs under the
# interpreter that actually owns its package (measured: the SUPRA venv has no
# PySide6, so importing its server from the CRIBA interpreter is not a test).
# When the dedicated venv is absent, the CRIBA interpreter may still own the
# SUPRA runtime dependencies (fastapi/uvicorn): the server still runs as its
# own subprocess with SUPRA's PYTHONPATH, so verify it instead of skipping a
# P0 slice.  A skip is only honest when the runtime really cannot start.
SUPRA_PYTHON = Path(os.getenv("SUPRA_E2E_PYTHON") or (
    REPO.parent / "supra" / ".venv" / "Scripts" / "python.exe"
))
if not SUPRA_PYTHON.is_file():
    import importlib.util

    if (SUPRA_SRC / "supra_agentic").is_dir() and importlib.util.find_spec("uvicorn"):
        SUPRA_PYTHON = Path(sys.executable)
    else:  # pragma: no cover - environment guard
        pytest.skip(
            "SUPRA venv not present and the current interpreter lacks uvicorn; "
            "the real component cannot be launched",
            allow_module_level=True,
        )

# TemporaryDirectory objects must outlive the functions that create them: a
# collected directory is deleted out from under the state singleton and every
# assertion then fails with FileNotFoundError, which is a fixture artifact.
_LIVE_TEMP_DIRS: list[tempfile.TemporaryDirectory] = []

PROBLEM = (
    "Reducir el número de permisos excesivos concedidos a un agente sin perder "
    "trazabilidad de las decisiones."
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _RealSupra:
    """The real SUPRA HTTP service, as a child process of its own component."""

    def __init__(self, storage: Path) -> None:
        self.storage = storage
        self.port = _free_port()
        self.endpoint = f"http://127.0.0.1:{self.port}"
        self.log_path = storage.parent / "astra-m2-uvicorn.log"
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.log_path.write_text("", encoding="utf-8")
        with self.log_path.open("a", encoding="utf-8") as handle:
            self.proc = subprocess.Popen(
                [str(SUPRA_PYTHON), "-m", "uvicorn", "supra_agentic.service:app",
                 "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"],
                cwd=str(REPO.parent / "supra"),
                stdout=handle, stderr=subprocess.STDOUT,
                env={
                    **os.environ,
                    "PYTHONPATH": str(SUPRA_SRC),
                    "SUPRA_STORAGE_DIR": str(self.storage),
                    "SUPRA_USE_MODEL": "false",
                },
            )
        # Readiness wait, not a performance assertion: under a loaded machine
        # (full suite in parallel) uvicorn can need more than 16 s to answer.
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    break
                try:
                    health = httpx.get(
                        f"{self.endpoint}/health", timeout=1.0, trust_env=False
                    )
                    if health.status_code == 200 and health.json().get(
                        "service"
                    ) == "supra-agentic-taskmaster":
                        return
                except (httpx.RequestError, ValueError):
                    pass
                time.sleep(0.1)
            raise AssertionError(
                "el servidor SUPRA real no respondió /health: "
                + self.log_path.read_text(encoding="utf-8")[-2000:]
            )
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:  # pragma: no cover - cleanup guard
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None

    def get_project(self, project_id: str) -> httpx.Response:
        return httpx.get(
            f"{self.endpoint}/api/v1/projects/{project_id}", timeout=30.0, trust_env=False
        )


@dataclass
class _Slice:
    dossier: dict
    project_id: str
    summary: str
    chip: str
    title: str
    server_before_restart: dict = field(default_factory=dict)
    strict_before_restart: dict = field(default_factory=dict)
    # VISIBILIDAD real, no solo el texto. ``QLabel.text()`` devuelve el
    # contenido también de un widget oculto, asi que leer el texto no
    # acredita que el estado se viera. Sin estos dos campos, un chip escrito
    # sobre un widget oculto pasaba la suite: fue exactamente lo que ocurria
    # con el arranque, que llama set_detail_empty(True) y oculta el chip.
    chip_visible: bool = False
    caption_visible: bool = True


def test_interpretation_diagnostics_survive_real_transport_and_restart(tmp_path):
    """Diagnósticos sintéticos ejercitan HTTP real, sin afirmar calidad de un LLM."""
    from criba.integrations.supra_client import SupraClient, SupraClientConfig
    from criba.supra_dossier import preparar_dossier
    from verification.interpreter_cases import critica, propuesta

    server = _RealSupra(tmp_path / "state")
    server.storage.mkdir()
    server.start()
    entry = {**propuesta(), "candidate_id": "metadata-candidate", "run_id": "metadata-run",
             "interpretacion_provenance": {"model_requested": "synthetic-test-only"},
             "critica": {"evaluation_status": "CRITIQUED", "respuesta": critica(),
                         "independent_validation": False}}
    dossier = preparar_dossier(entry, "Reducir retornos por registros incompletos")
    try:
        with SupraClient(SupraClientConfig(endpoint=server.endpoint)) as client:
            client.run_project(objective="Comprobar transporte de diagnósticos", project_id="metadata",
                               criba_dossier=dossier)
        server.stop()
        server.start()
        with SupraClient(SupraClientConfig(endpoint=server.endpoint)) as client:
            lookup = client.get_project("metadata")
        receipt = lookup.posture.criba_dossier_receipt
        assert receipt is not None
        assert receipt.model_dump()["interpretacion"] == dossier["interpretacion"]
        assert receipt.execution_status == "NOT_EXECUTED"
        assert receipt.scientific_status == "NOT_VALIDATED"
    finally:
        server.stop()


@pytest.fixture(scope="module")
def qapp():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    for path in (str(CRIBA_SRC), str(SHADOW_UI)):
        if path not in sys.path:
            sys.path.insert(0, path)
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    yield app
    app.processEvents()


@pytest.fixture(scope="module")
def slice_result(qapp):
    """Run the slice ONCE against a real SUPRA server and keep the outcome."""
    tmpdir = tempfile.TemporaryDirectory(prefix="astra-m2-storage-")
    _LIVE_TEMP_DIRS.append(tmpdir)
    storage = Path(tmpdir.name)
    supra = _RealSupra(storage)
    supra.start()

    os.environ["SUPRA_ENDPOINT"] = supra.endpoint
    os.environ["CRIBA_MODEL_CONFIG"] = str(storage / "models.json")

    from criba.ui import actions
    from shadow_window import ShadowWindow

    window = ShadowWindow()
    window.show()
    qapp.processEvents()
    try:
        # 1) create the project through the canonical header path
        window.header.problem_input.setText(PROBLEM)
        window.header.problem_input.returnPressed.emit()
        qapp.processEvents()
        assert window.problem == PROBLEM, "el proyecto no se creó desde la cabecera"

        # 2) the real deterministic CRIBA core (no LLM, no fixture)
        actions.on_generar(window)
        deadline = time.time() + 240
        while time.time() < deadline and window.packet is None:
            qapp.processEvents()
            time.sleep(0.05)
        assert window.packet is not None, "el núcleo real no produjo packet"
        assert window.packet["innovation"]["ideas"], "el packet no trae ideas"

        # 3) press the real widget. The dispatch is WRAPPED, never replaced, so
        #    the captured dossier is the object that crossed the network.
        dispatched: list[dict] = []
        dispatch_errors: list[str] = []
        real_execute = actions._execute_supra_vertical

        def _capturing(dossier, project_id, client=None):
            dispatched.append(dossier)
            try:
                return real_execute(dossier, project_id, client=client)
            except Exception as exc:
                dispatch_errors.append(str(exc))
                cause = exc.__cause__
                if isinstance(cause, httpx.HTTPStatusError):
                    dispatch_errors.append(cause.response.text[:2500])
                raise

        actions._execute_supra_vertical = _capturing
        try:
            QTestClick(window, qapp)
        finally:
            actions._execute_supra_vertical = real_execute

        assert len(dispatched) == 1, "el dossier real no cruzó la ruta"
        assert window.refs["ideaTitle"].text().startswith("SUPRA astram2"), (
            window.refs["ideaTitle"].text() + " / " + window.refs["ideaSummary"].text()
            + " / " + window.refs["ideaEstadoChip"].text()
            + " / " + "; ".join(dispatch_errors)
        )
        chip = window.refs["ideaEstadoChip"]
        outcome = _Slice(
            dossier=dispatched[0],
            project_id=window.refs["ideaTitle"].text().replace("SUPRA ", "").strip(),
            summary=window.refs["ideaSummary"].text(),
            chip=chip.text(),
            title=window.refs["ideaTitle"].text(),
            # isVisibleTo(window) y no isVisible(): un widget se considera
            # visible solo si todas sus ancestras lo son, asi que esto mide
            # lo que el usuario veria, no un flag local.
            chip_visible=bool(chip.isVisibleTo(window)),
            caption_visible=bool(window.candidates.detail_caption.isVisibleTo(window)),
        )
        response = supra.get_project(outcome.project_id)
        assert response.status_code == 200, response.text[:400]
        outcome.server_before_restart = response.json()
        strict = httpx.get(
            f"{supra.endpoint}/api/v1/projects/{outcome.project_id}",
            params={"artifact_only": "true"}, timeout=30.0, trust_env=False,
        )
        assert strict.status_code == 200, strict.text[:400]
        outcome.strict_before_restart = strict.json()

        # 4) persistence, measured: kill the process and read the state back
        supra.stop()
        supra.start()
        restarted = supra.get_project(outcome.project_id)
        assert restarted.status_code == 200, restarted.text[:400]
        outcome.server_after_restart = restarted.json()
        yield outcome
    finally:
        window.close()
        qapp.processEvents()
        supra.stop()


def test_slice_reads_real_state_back_into_the_interface(slice_result: _Slice) -> None:
    dossier = slice_result.dossier
    prueba = dossier["prueba_discriminante"]
    for field_name in (
        "afirmacion_decisiva", "alternativa_explicativa", "intervencion_prueba",
        "observable", "resultado_favorable_mecanismo",
        "resultado_favorable_alternativa", "regla_decision", "condicion_fracaso",
    ):
        assert str(prueba.get(field_name) or "").strip(), f"obligación vacía: {field_name}"
    assert dossier["estado"] == "SUPRA_EJECUCION_PENDIENTE"
    assert prueba["estado_prueba"] == "NO_EJECUTADA"

    assert "PERSISTED_STATE" in slice_result.summary, slice_result.summary
    assert "verificada desde el artefacto" in slice_result.summary, slice_result.summary
    assert "IN_PROCESS_MEMORY_CACHE" not in slice_result.summary
    assert "NO CONFIRMADA" not in slice_result.summary
    assert slice_result.project_id.startswith("astram2"), slice_result.project_id
    assert "SUPRA" in slice_result.chip


def test_real_state_is_actually_visible_not_just_written(slice_result: _Slice) -> None:
    """El estado tiene que LLEGAR A LA INTERFAZ, no solo existir en el widget.

    ``.text()`` funciona igual con el widget oculto, asi que este criterio no
    podia acreditarse leyendo texto: mide visibilidad real. Regresion medida: el
    arranque llama ``set_detail_empty(True)`` y oculta el chip, de modo que el
    estado devuelto por SUPRA se escribia en un widget que nadie veia mientras la
    suite pasaba. Se rompe este test -> ``actions._on_supra_vertical_done``
    vuelve a escribir sin encender el chip.
    """
    assert slice_result.chip_visible, (
        "el chip de estado real de SUPRA NO es visible: se escribió en un widget "
        "oculto. El recorrido no llega a la interfaz."
    )
    # La cabecera «Idea seleccionada» sigue oculta a proposito: el resultado de
    # SUPRA no es un candidato y nombrarlo seria una afirmacion falsa.
    assert not slice_result.caption_visible, (
        "la cabecera 'idea seleccionada' no debe anunciarse para un resultado de SUPRA"
    )


def test_slice_reads_real_state_back_into_the_interface_persisted(slice_result: _Slice) -> None:
    """Compare independent cache and strict reads; F57 UI uses the latter."""
    dossier = slice_result.dossier
    cache = slice_result.server_before_restart
    body = slice_result.strict_before_restart
    assert cache["status_source"] == "IN_PROCESS_MEMORY_CACHE"
    assert cache["persisted_artifact_status"] == "MATCHES_CACHE"
    assert body["status_source"] == "PERSISTED_STATE"
    assert body["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
    assert body["artifact_read_contract"] == "supra-artifact-read/1"
    assert body["posture"] == cache["posture"]
    assert str(body["status"]) in slice_result.summary
    assert str(body["stage"]) in slice_result.summary
    assert "estado persistido" in slice_result.summary, slice_result.summary
    assert "caché del proceso SUPRA" not in slice_result.summary
    receipt = body["posture"]["criba_dossier_receipt"]
    assert receipt["criba_dossier_id"] == dossier["dossier_id"]
    assert receipt["execution_status"] == "NOT_EXECUTED"
    assert receipt["scientific_status"] == "NOT_VALIDATED"
    assert receipt["receipt_scope"] == "PLANNED_DISCRIMINANT_PROTOCOL_ONLY"


def test_blocked_is_shown_as_blocked_not_as_success(slice_result: _Slice) -> None:
    """B02: BLOCKED != success, in the interface and in the persisted state."""
    body = slice_result.server_before_restart
    summary = slice_result.summary
    assert body["status"] != "success" or body["verification_status"] == "PASS"
    if body["status"] != "blocked":
        pytest.skip(f"esta corrida terminó {body['status']}; no aplica el caso BLOCKED")
    assert "status blocked" in summary, summary
    assert "workflow BLOCKED" in summary, summary
    assert "status success" not in summary, summary
    # Every mention of EXECUTED must be negated by NO.
    assert summary.upper().count("NO EJECUTADO") == summary.upper().count("EJECUTADO"), summary
    assert "VALIDADO" not in summary.upper() or "NOT_VALIDATED" in summary.upper()


def test_persisted_state_survives_a_server_restart(slice_result: _Slice) -> None:
    before = slice_result.server_before_restart
    after = slice_result.server_after_restart
    assert after["status"] == before["status"]
    assert after["stage"] == before["stage"]
    # After a restart the read genuinely reconstructs from the artifact, so
    # this is the one place where PERSISTED_STATE is the honest label.
    assert after["status_source"] == "PERSISTED_STATE"
    assert after["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
    assert (after["posture"].get("criba_dossier_receipt") or {}).get(
        "criba_dossier_id") == slice_result.dossier["dossier_id"]


def test_slice_fails_closed_when_supra_is_unreachable(qapp, tmp_path, monkeypatch) -> None:
    """No SUPRA means "not confirmed", never a fabricated success."""
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "no-local-model.json"))
    dead_port = _free_port()
    monkeypatch.setenv("SUPRA_ENDPOINT", f"http://127.0.0.1:{dead_port}")
    from criba.ui import actions
    from shadow_window import ShadowWindow

    window = ShadowWindow(database=str(tmp_path / "unreachable.sqlite3"))
    window.show()
    qapp.processEvents()
    try:
        window.header.problem_input.setText(PROBLEM)
        window.header.problem_input.returnPressed.emit()
        qapp.processEvents()
        actions.on_generar(window)
        deadline = time.time() + 240
        while time.time() < deadline and window.packet is None:
            qapp.processEvents()
            time.sleep(0.05)
        assert window.packet is not None

        QTestClick(window, qapp)
        summary = window.refs["ideaSummary"].text()
        assert "NO CONFIRMADA" in summary, summary
        assert "status success" not in summary
        assert window.errorBanner.isVisibleTo(window)
    finally:
        window.close()
        qapp.processEvents()


def QTestClick(window, qapp) -> None:  # noqa: N802 - test helper, not an API
    """Click the real button and wait for the real worker to finish."""
    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtTest import QTest

    # Local SUPRA has no model: health + POST + GET have a test-only 5s HTTP
    # budget each. A 30s callback guard diagnoses failure before pytest's 60s
    # outer guard; production deadlines are not increased or changed.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SUPRA_TIMEOUT_SECONDS", "5")
        QTest.mouseClick(window.right_panel.supra_e2e, Qt.MouseButton.LeftButton)
        assert getattr(window, "_supra_vertical_running", False), (
            "La interfaz no admitió el click: " + window.errorBannerText.text()
        )

        def complete() -> bool:
            return not window._live_workers and not window._supra_vertical_running

        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: loop.quit() if complete() else None)
        timer.start(20)
        QTimer.singleShot(30_000, loop.quit)
        try:
            if not complete():
                loop.exec()
        finally:
            timer.stop()
        assert complete(), "Local SUPRA callback exceeded its 30s test budget"
        qapp.processEvents()


def test_displayed_interpretation_crosses_real_button_tcp_and_restart(qapp, monkeypatch, tmp_path):
    """Synthetic proposal tests transport, NOT LLM quality or mechanism execution."""
    import json

    from criba.integrations import SupraClient, SupraClientConfig
    from criba.ui import actions
    from shadow_window import ShadowWindow

    from verification.interpreter_cases import resultado

    server = _RealSupra(tmp_path / "storage")
    server.start()
    monkeypatch.setenv("SUPRA_ENDPOINT", server.endpoint)
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path / "shadow-home"))
    window = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    window.show()
    query = "Reducir retornos por registros incompletos"
    entries = [
        {**resultado().to_campos(), "candidate_id": f"synthetic-selected-{i}",
         "estado_interpretacion": "PROPUESTA"}
        for i in range(2)
    ]
    try:
        window.header.problem_input.setText(query)
        window.header.problem_input.returnPressed.emit()
        window.packet = actions.activate(query)
        window.invent_sheet = {"run_id": "1" * 32, "query": query, "entries": entries}
        window.candidates.set_interpreter_entries(entries)
        window.candidates.interpreter_next.click()
        qapp.processEvents()
        assert window.candidates.interpretation_index == 1
        QTestClick(window, qapp)
        dossier = json.loads(window.candidates.dossier_output.toPlainText())
        assert dossier["candidate_id"] == "synthetic-selected-1"
        assert dossier["mecanismo"] == entries[1]["mecanismo"]
        report = json.loads(window.candidates.supra_output.toPlainText())
        assert window.candidates.supra_output.isVisibleTo(window)
        assert "pertinencia UNKNOWN" in window.refs["ideaSummary"].text()
        project_id = report["project_id"]
        receipt_before = report["read"]["receipt"]
        server.stop()
        server.start()
        with SupraClient(SupraClientConfig(endpoint=server.endpoint)) as client:
            lookup = client.get_project(project_id)
        receipt = lookup.posture.criba_dossier_receipt.model_dump()
        assert receipt == receipt_before
        assert receipt["criba_candidate_id"] == dossier["candidate_id"]
        assert receipt["interpretacion"] == dossier["interpretacion"]
        assert receipt["execution_status"] == "NOT_EXECUTED"
        assert lookup.scientific_status == "NOT_VALIDATED"
    finally:
        window.close()
        qapp.processEvents()
        server.stop()
