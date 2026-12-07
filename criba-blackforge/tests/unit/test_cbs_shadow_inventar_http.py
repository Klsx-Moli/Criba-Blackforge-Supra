"""Shadow's Inventar button → real service/parser → synthetic loopback HTTP → render.

The fixture substitutes the operator's consent decision and redirects only the
adapter's allowed proxy origin to an ephemeral loopback server. No provider,
credentials or external sources are used. Production gates remain intact.
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from criba import inventar as inventar_module  # noqa: E402
from criba.interprete import openai_compatible as adapter  # noqa: E402
from criba.interprete.contrato import PREGUNTAS  # noqa: E402
from criba.ui import actions  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

PROBLEM = "Reducir el desperdicio de pan al cierre sin comprar equipamiento."
MODEL = "fixture/never-a-real-model"
MECHANISM = (
    "La tarjeta de reserva cambia a activo el cupo de pan sobrante al cierre; "
    "el personal aparta las piezas marcadas y no las cuenta como descarte inmediato."
)
ORIGIN = "http://127.0.0.1:8645/v1"


def _proposal() -> dict:
    return {
        "pertinencia": "PERTINENTE",
        "hipotesis": "Reservar pan sobrante antes del cierre puede reducir el descarte.",
        "cadena_causal": [
            "El personal identifica las piezas sobrantes antes del cierre.",
            "La reserva identifica qué piezas entregar en vez de descartar.",
        ],
        "mecanismo": MECHANISM,
        "aportacion_por_tecnica": [
            "La señal del estado de reserva separa las piezas en el punto de decisión.",
            "El contraste de jornadas separa el efecto del mecanismo de la demanda.",
        ],
        "supuestos": ["El personal dispone de bandejas y tarjetas existentes."],
        "evidencia_citada": [],
        "conocimiento_previo": [],
        "incertidumbre": "No se conoce cuántas reservas serán recogidas.",
        "novedad": "No se han verificado antecedentes.",
        "prueba_concreta": "Comparar kg descartados al cierre en jornadas emparejadas.",
        "prueba": {
            "metrica": "kg de pan descartado por día",
            "baseline": "cierre sin tarjeta de reserva",
            "umbral": "1 kg menos por día en jornadas comparables",
            "condicion_fracaso": "el descarte no disminuye",
            "alternativa_explicativa": "Una subida de la demanda reduce el sobrante.",
            "resultado_favorable_mecanismo": "Disminuye solo con tarjeta y demanda similar.",
            "resultado_favorable_alternativa": "Disminuye con más demanda en ambos brazos.",
        },
        "comprobacion_restricciones": [],
        "ruta_desbloqueo": "sustituir_mecanismo",
    }


def _critique() -> dict:
    return {
        "pertinente": True,
        "mecanismo_especifico": True,
        "falsable": True,
        "fiel_evidencia": True,
        "restricciones_respetadas": True,
        "discrimina_alternativas": True,
        "intercambio_tecnicas_generico": False,
        "objeciones": [],
        "incertidumbre": "Crítica sintética, no es validación independiente.",
        "respuestas_epistemologicas": {
            question.id: f"Respuesta sintética para {question.id}." for question in PREGUNTAS
        },
    }


class _Server(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.rate_limited = False
        self.finalists = 1
        self.hold_first_post = False
        self.first_post_started = Event()
        self.release_first_post = Event()
        self.gets: list[str] = []
        self.posts: list[dict] = []
        self.credentials_seen: list[bool] = []


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, _format: str, *args) -> None:
        pass

    def _reply(self, status: int, payload: dict) -> None:
        self.server.credentials_seen.append("Authorization" in self.headers)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - handler API
        assert self.path == "/v1/models"
        self.server.gets.append(self.path)
        self._reply(200, {"data": [{"id": MODEL}]})

    def do_POST(self) -> None:  # noqa: N802 - handler API
        assert self.path == "/v1/chat/completions"
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(payload)
        if self.server.hold_first_post and len(self.server.posts) == 1:
            self.server.first_post_started.set()
            if not self.server.release_first_post.wait(timeout=4):
                self._reply(500, {"error": {"message": "test did not release first POST"}})
                return
        if self.server.rate_limited:
            self._reply(429, {"error": {"message": "synthetic rate limit"}})
            return
        prompt = "\n".join(message["content"] for message in payload["messages"])
        response = _critique() if "PROPUESTA A CRITICAR" in prompt else _proposal()
        self._reply(
            200,
            {
                "model": MODEL,
                "choices": [{
                    "message": {"content": json.dumps(response, ensure_ascii=False)},
                    "finish_reason": "stop",
                }],
            },
        )


class _OnlyFixtureTransport(httpx.HTTPTransport):
    def __init__(self, port: int) -> None:
        super().__init__(trust_env=False)
        self.port = port

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) in {f"{ORIGIN}/models", f"{ORIGIN}/chat/completions"}
        request.url = request.url.copy_with(port=self.port)
        request.headers["Host"] = f"127.0.0.1:{self.port}"
        return super().handle_request(request)


class _AdapterHttpx:
    """Unchanged httpx API except for the production adapter's client factory."""

    def __init__(self, port: int) -> None:
        self.port = port

    def Client(self, **kwargs) -> httpx.Client:  # noqa: N802 - httpx API
        return httpx.Client(transport=_OnlyFixtureTransport(self.port), trust_env=False, **kwargs)

    def __getattr__(self, name: str):
        return getattr(httpx, name)


@pytest.fixture
def shadow_loopback(qtbot, tmp_path, monkeypatch):
    # Keep every data path disposable and forbid any unguarded provider inputs.
    for key in list(os.environ):
        if key.startswith("CRIBA_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path / "shadow-profile"))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.setenv("CRIBA_EXTERNAL_BASE_URL", ORIGIN)
    monkeypatch.setenv("CRIBA_EXTERNAL_TIMEOUT_S", "5")
    monkeypatch.setenv("CRIBA_ACCEPTANCE_NO_RETRIES", "1")
    monkeypatch.setenv("CRIBA_EXTERNAL_PROVIDER", "nous_oauth_subscription_proxy")
    monkeypatch.setenv("CRIBA_EXTERNAL_MAX_TOKENS", "4096")

    real_invent = inventar_module.invent

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))

    with _Server() as server:
        def bounded_invent(query: str, **kwargs):
            # Keep the actual draw, interpreter and ledger, with no external sources.
            return real_invent(
                query, top=server.finalists, batch_size=3, rounds=1, sources=[], **kwargs,
            )

        monkeypatch.setattr(inventar_module, "invent", bounded_invent)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        monkeypatch.setattr(adapter, "httpx", _AdapterHttpx(server.server_address[1]))
        window = import_module("shadow_window").ShadowWindow(
            database=str(tmp_path / "shadow.sqlite3"),
        )
        qtbot.addWidget(window)
        window.show()
        actions.on_nueva_idea_no_dialog(window, PROBLEM)
        window.topcards.seed_input.setText("42")
        combo = window.topcards.interpreter_selector
        combo.addItem("Modelo sintético de prueba", ("openai_compatible", MODEL))
        combo.setCurrentIndex(combo.count() - 1)
        QApplication.processEvents()
        try:
            yield window, server
        finally:
            server.release_first_post.set()
            window.close()
            window.pool.waitForDone(4000)
            QApplication.processEvents()
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("rate_limited", [False, True])
def test_inventar_renders_synthetic_http_result(
    qtbot, shadow_loopback, monkeypatch, tmp_path, rate_limited: bool,
) -> None:
    window, server = shadow_loopback
    server.rate_limited = rate_limited
    approvals = []

    def approve(*args):
        approvals.append(args[1])
        assert args[4] == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", approve)
    qtbot.mouseClick(window.topcards.btn_inv, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.invent_sheet is not None, timeout=10000)

    sheet = window.invent_sheet
    assert approvals == ["Hermes · autorización de inferencia"]
    assert sheet["query"] == PROBLEM and sheet["seed"] == 42
    assert window.packet is None  # Inventar must not be routed to Generar.
    (entry,) = sheet["entries"]
    assert server.gets == ["/v1/models"]
    expected_posts = [MODEL] * (1 if rate_limited else 2)
    assert [payload["model"] for payload in server.posts] == expected_posts, (
        entry["interpretacion_error"]
    )
    assert PROBLEM in server.posts[0]["messages"][-1]["content"]
    assert not any(server.credentials_seen)
    assert not window.topcards.cancel_interpretation.isVisible()
    assert Path(sheet["ledger_path"]).is_relative_to(tmp_path)
    assert Path(sheet["ledger_path"]).is_file()
    assert entry["prior_art"]["verdict"] == "UNRESOLVED"
    rendered = window.candidates.interpretation_output.toPlainText()
    if rate_limited:
        assert entry["estado_interpretacion"] == "PENDIENTE_INTERPRETACION"
        assert entry["interpretacion_error_kind"] == "rate_limit"
        assert "PENDIENTE DE INTERPRETACIÓN" in rendered
        assert MECHANISM not in rendered
    else:
        assert entry["estado_interpretacion"] == "PROPUESTA"
        assert entry["critica"]["independent_validation"] is False
        assert MECHANISM in rendered
        assert "NO VALIDADO" in rendered


def test_inventar_declined_consent_does_not_make_http_request(
    qtbot, shadow_loopback, monkeypatch,
) -> None:
    window, server = shadow_loopback
    approvals = []

    def decline(*args):
        approvals.append(args[1])
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", decline)
    qtbot.mouseClick(window.topcards.btn_inv, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert approvals == ["Hermes · autorización de inferencia"]
    assert not server.gets and not server.posts
    assert window.invent_sheet is None and not window._live_workers


def test_inventar_cancel_does_not_claim_to_abort_current_http_or_start_next_candidate(
    qtbot, shadow_loopback, monkeypatch,
) -> None:
    window, server = shadow_loopback
    server.finalists = 2
    server.hold_first_post = True
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    qtbot.mouseClick(window.topcards.btn_inv, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(server.first_post_started.is_set, timeout=3000)

    cancel = window.topcards.cancel_interpretation
    assert cancel.isVisible() and cancel.isEnabled()
    assert len(server.posts) == 1 and window.invent_sheet is None
    qtbot.mouseClick(cancel, Qt.MouseButton.LeftButton)
    assert not cancel.isEnabled()
    status = window.topcards.interpreter_status.text()
    assert "Cancelación solicitada" in status and "petición en curso" in status
    assert window.invent_sheet is None
    server.release_first_post.set()
    qtbot.waitUntil(lambda: window.invent_sheet is not None, timeout=10000)

    sheet = window.invent_sheet
    first, second = sheet["entries"]
    assert sheet["cancel_requested"] is True
    assert first["estado_interpretacion"] == "PROPUESTA"
    assert second["estado_interpretacion"] == "PENDIENTE_INTERPRETACION"
    assert second["interpretacion_error"] == "cancelado por operador"
    # The current candidate may complete its critique. No second candidate hits HTTP.
    proposal, critique = server.posts
    assert "PROPUESTA A CRITICAR" not in proposal["messages"][-1]["content"]
    assert "PROPUESTA A CRITICAR" in critique["messages"][-1]["content"]
    assert not cancel.isVisible()
    assert window.isVisible()
