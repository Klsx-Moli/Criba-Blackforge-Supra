"""Máquina de estados visual (STATE_MATRIX_CRIBA.md S1..S10) + acciones.

Todas las mutaciones (generar/evaluar/actualizar) corren en QThreadPool;
la GUI nunca se congela (WIDGET_TREE §3).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import traceback
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from threading import Event
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, Signal, Slot
from PySide6.QtGui import QColor

from .. import __version__ as ENGINE_VERSION
from ..engine import activate
from .i18n import t as _t
from .supra_viewport import reveal_supra_viewport, select_supra_tab
from .widgets import set_chip

MUTATORS = ("navNuevaIdea", "navGenerar", "navInventar", "navEvaluar", "navRed")


class _Signals(QObject):
    done = Signal(object)
    fail = Signal(str)
    progress = Signal(object)
    # `finished` se emite siempre al terminar `run`, haya `done` o `fail`.
    # Sin esta señal, model_settings_dialog._test_profile lanzaba
    # AttributeError: '_Signals' object has no attribute 'finished' al conectar
    # su red de seguridad y el parado del timer de progreso, dejando el botón
    # de comprobación deshabilitado y la animación activa.
    finished = Signal()


class Worker(QRunnable):
    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self.fn = fn
        self.signals = _Signals()
        self._cbs_view_receiver: QObject | None = None

    def run(self) -> None:
        # `QThreadPool.globalInstance()` outlives the window that started the
        # work, and so does this QRunnable. Its `_Signals` QObject is owned by
        # Python and dies with the window, so emitting after that raises
        # `RuntimeError: Signal source has been deleted` from inside
        # QRunnable::run — which Qt reports as a Python override failure and
        # takes the surrounding process down. Nobody is listening any more, so
        # the emission is meaningless; dropping it is correct, not a mute.
        try:
            try:
                result = self.fn()
            except Exception as exc:  # noqa: BLE001 — S9 muestra el motivo real
                try:
                    self.signals.fail.emit(f"{exc}\n{traceback.format_exc(limit=3)}")
                except RuntimeError:
                    return  # The signal source was destroyed with its window.
            else:
                try:
                    self.signals.done.emit(result)
                except RuntimeError:
                    return  # Only emission errors are safe to drop.
        finally:
            try:
                self.signals.finished.emit()
            except RuntimeError:
                # La ventana ya no existe; nadie escucha. Aqui NO se puede
                # usar `return`: un `return` dentro de `finally` descarta la
                # excepción que estuviera en vuelo, como KeyboardInterrupt,
                # SystemExit u otra BaseException de `fn`.
                pass


class _ViewWork:
    """Identity and cancellation for one foreground CRIBA view operation."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.cancel = Event()


class _ViewResultReceiver(QObject):
    """Own delivery on the window thread; ignore duplicate terminal events."""

    def __init__(
        self, win: Any, current: Callable[[], bool],
        done: Callable[[Any], None], fail: Callable[[str], None],
        progress: Callable[[Any], None] | None = None,
    ) -> None:
        super().__init__(win if isinstance(win, QObject) else None)
        self._current = current
        self._done = done
        self._fail = fail
        self._progress = progress
        self._terminal = False

    @Slot(object)
    def progress(self, value: Any) -> None:
        if not self._terminal and self._current() and self._progress is not None:
            self._progress(value)

    @Slot(object)
    def done(self, value: Any) -> None:
        self._deliver(self._done, value)

    @Slot(str)
    def fail(self, value: str) -> None:
        self._deliver(self._fail, value)

    def _deliver(self, callback: Callable[[Any], None], value: Any) -> None:
        if self._terminal:
            return
        self._terminal = True
        try:
            if self._current():
                callback(value)
        finally:
            self.deleteLater()


def _connect_view_result(
    win: Any, worker: Worker, current: Callable[[], bool],
    done: Callable[[Any], None], fail: Callable[[str], None],
    progress: Callable[[Any], None] | None = None,
) -> None:
    receiver = _ViewResultReceiver(win, current, done, fail, progress)
    worker._cbs_view_receiver = receiver
    worker.signals.done.connect(receiver.done)
    worker.signals.fail.connect(receiver.fail)
    if progress is not None:
        worker.signals.progress.connect(receiver.progress)


def _discard_enhancement(win: Any) -> None:
    ticket = getattr(win, "_cbs_enhancement", None)
    if ticket is not None:
        win._cbs_enhancement = None
        ticket.cancel.set()
        packet = getattr(win, "packet", None)
        semantic = packet.get("semantic_generation") if isinstance(packet, dict) else None
        if isinstance(packet, dict) and isinstance(semantic, dict) and semantic.get(
            "status"
        ) == "pending":
            packet["semantic_generation"] = {"status": "superseded"}


def invalidate_criba_view_work(win: Any) -> None:
    """Invalidate UI delivery without claiming to abort a request in flight."""
    _discard_enhancement(win)
    ticket = getattr(win, "_cbs_view_work", None)
    if ticket is not None:
        win._cbs_view_work = None
        ticket.cancel.set()
        if ticket.kind == "interpret":
            win.interpreter_cancel_requested = True
            _finish_invent_controls(win)


def _begin_criba_view_work(win: Any, kind: str) -> _ViewWork:
    _discard_enhancement(win)
    ticket = _ViewWork(kind)
    win._cbs_view_work = ticket
    return ticket


def _launch_criba_view_work(
    win: Any, ticket: _ViewWork, worker: Worker,
    done: Callable[[Any], None], fail: Callable[[str], None],
    progress: Callable[[Any], None] | None = None,
) -> None:
    def current() -> bool:
        return getattr(win, "_cbs_view_work", None) is ticket

    def finish(callback: Callable[[Any], None], value: Any) -> None:
        win._cbs_view_work = None
        callback(value)

    _connect_view_result(
        win, worker, current,
        lambda result: finish(done, result),
        lambda message: finish(fail, message),
        None if progress is None else (
            lambda event: progress(event) if not ticket.cancel.is_set() else None
        ),
    )
    try:
        _start_worker(win, worker, ticket.kind)
    except Exception as exc:  # noqa: BLE001 — error is surfaced by the normal GUI path
        worker.signals.fail.emit(str(exc))


def _now_ts() -> str:
    return datetime.now().strftime("%H:%M")


def _start_worker(win: Any, worker: Worker, operation: str = "") -> None:
    """Retener la referencia del worker hasta que emita: sin esto el GC de
    Python destruye el QObject de señales antes de entregar done/fail
    (pitfall QRunnable.autoDelete + señal encolada entre hilos).

    Background workers (enhance) are not tracked in _live_workers so they
    do not block harnesses or UI waits that only care about the primary
    operation completing.
    """
    if operation != "enhance":
        if not hasattr(win, "_live_workers"):
            win._live_workers = []
        win._live_workers.append(worker)
    loading = None
    cards = getattr(win, "topcards", None)
    mapping = {
        "generate": ("generation_loading", "Generando ideas…"),
        "interpret": ("generation_loading", "Interpretando…"),
        "evaluate": ("evaluation_loading", "Evaluando…"),
        "sources": ("sources_loading", "Actualizando fuentes…"),
    }
    if cards is not None and operation in mapping:
        attr, text = mapping[operation]
        loading = getattr(cards, attr, None)
        if loading is not None:
            loading.begin(worker, text)

    def _release(*_a: Any) -> None:
        if loading is not None:
            loading.finish(worker)
        if operation != "enhance":
            try:
                win._live_workers.remove(worker)
            except ValueError:
                pass

    worker.signals.done.connect(_release)
    worker.signals.fail.connect(_release)
    worker.setAutoDelete(False)
    win.pool.start(worker)


def _activity(win: Any, kind: str, text: str) -> None:
    from .panels import add_activity

    add_activity(win.t, win.refs, _now_ts(), kind, text)


def _set_buttons(win: Any, enabled: dict[str, bool]) -> None:
    for key, on in enabled.items():
        win.nav[key].setEnabled(on)


def _suggest(win: Any, key: str | None) -> None:
    for k in MUTATORS + ("navHistorial", "navBlackforge"):
        win.nav[k].set_suggested(k == key)


def _lock_mutators(win: Any) -> None:
    for k in MUTATORS:
        win.nav[k].setEnabled(False)


def _session_badge(win: Any, active: bool) -> None:
    color = win.t.success if active else win.t.text_muted
    win.sessionDot.setStyleSheet(f"color:{color}; background:transparent;")
    win.sessionLabel.setText("Sesión activa" if active else "Sin sesión")


# ---------------------------------------------------------------------------
# S1 — SIN SESIÓN
# ---------------------------------------------------------------------------
def enter_s1(win: Any) -> None:
    from ..model_config import active_model_label

    _session_badge(win, False)
    win.greetingSub.setText("Crea una nueva idea para empezar")
    r = win.refs
    r["ideaTitle"].setText("Ninguna idea activa")
    r["ideaSummary"].setText("Pulsa Nueva idea para definir el problema base")
    set_chip(r["ideaEstadoChip"], "Sin sesión", "exploracion")
    r["scoreGauge"].hide()
    r["mOperadores"].set_value("0/16")
    r["mIdeas"].set_value("0")
    r["mConvergencia"].set_value("—")
    r["mBestScore"].set_value("—")
    for stage in r["stages"].values():
        stage.set_state("pending")
    for conn in r["connectors"]:
        conn.set_lit(False)
    r["rankingTable"].hide()
    r["rankingEmpty"].show()
    r["scoreHistogram"].set_bins([])
    r["catDonut"].set_segments([])
    r["catDonut"].set_center("0", "ideas totales")
    win.footerSegs["fsModelo"].set_value(f"CRIBA {ENGINE_VERSION} · {active_model_label()}")
    win.footerSegs["fsSesion"].set_value("—")
    win.footerSegs["fsIdeas"].set_value("0")
    win.footerSegs["fsConvergencia"].set_value("—")
    win.footerSegs["fsUltima"].set_value("—")
    refresh_sources_freshness(win)
    _set_buttons(
        win,
        {
            "navNuevaIdea": True,
            "navGenerar": False,
            "navInventar": False,
            "navEvaluar": False,
            "navRed": True,
            "navHistorial": True,
            "navBlackforge": True,
            "navSupra": True,
        },
    )
    _suggest(win, "navNuevaIdea")


# ---------------------------------------------------------------------------
# S2 — NUEVA IDEA SIN EVALUAR
# ---------------------------------------------------------------------------
def on_nueva_idea(win: Any) -> None:
    from .dialogs import ask_problem

    problem = ask_problem(win)
    win.nav["navNuevaIdea"].setChecked(False)
    if problem is None or rechazar_problema_vacio(win, problem):
        return
    _apply_new_problem(win, problem)


def rechazar_problema_vacio(win: Any, problem: str | None) -> bool:
    """Reject blank non-modal input without replacing the active session."""
    if problem is not None and problem.strip():
        return False
    show_error(
        win,
        "Nueva idea",
        "Escribe el problema base antes de definirlo.",
    )
    banner = getattr(win, "errorBanner", None)
    if banner is not None:
        banner._operation_key = "navNuevaIdea"
    return True


def clear_problem_validation(win: Any) -> None:
    banner = getattr(win, "errorBanner", None)
    if getattr(banner, "_operation_key", None) == "navNuevaIdea":
        banner._operation_key = None
        banner.hide()


def on_nueva_idea_no_dialog(win: Any, problem: str) -> None:
    """Non-interactive variant: apply a problem without a modal dialog.

    Used by automated GUI regression tests (offscreen). Mirrors the real
    on_nueva_idea path exactly, minus the QDialog.
    """
    win.nav["navNuevaIdea"].setChecked(False)
    if rechazar_problema_vacio(win, problem):
        return
    _apply_new_problem(win, problem)


def _clear_journey_outputs(win: Any) -> None:
    win._dossier_workflow_report = None
    win._dossier_workflow_suffix = ""
    result_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if result_label is not None:
        result_label.setText("SUPRA · sin lectura para esta sesión")
    candidates = getattr(win, "candidates", None)
    if candidates is None:
        return
    candidates.clear_interpreter_entries()
    for widget in (
        candidates.raw_output,
        candidates.interpretation_output,
        candidates.dossier_output,
        candidates.supra_output,
    ):
        widget.clear()
    candidates.output_tabs.setCurrentWidget(candidates.interpretation_output)
    candidates.save_idea.setEnabled(False)


def _apply_new_problem(win: Any, problem: str) -> None:
    clear_problem_validation(win)
    invalidate_criba_view_work(win)
    _cancelar_protocolo_pendiente(win)
    # The canonical selection is on the Shadow adapter, not merely a row index.
    context = getattr(win, "_ctx", None)
    if context is not None:
        context.selected_candidate_id = None
    win._verified_criba_archive = None
    win.problem = problem
    win.packet = None
    win.invent_sheet = None
    _clear_journey_outputs(win)
    right_panel = getattr(win, "right_panel", None)
    if right_panel is not None:
        right_panel.supra.setEnabled(False)
    r = win.refs
    _session_badge(win, True)
    win.greetingSub.setText("Listo para transformar ideas en impacto")
    r["stages"]["stageProblema"].set_state("done")
    r["connectors"][0].set_lit(True)
    r["stages"]["stageGenerar"].set_state("active")
    for key in ("stageEvaluar", "stageGuardar", "stageEvolucionar"):
        r["stages"][key].set_state("pending")
    for conn in r["connectors"][1:]:
        conn.set_lit(False)
    r["ideaTitle"].setText(problem if len(problem) <= 120 else problem[:117] + "…")
    r["ideaSummary"].setText("Problema base capturado. Genera ideas con los 16 operadores.")
    set_chip(r["ideaEstadoChip"], "Sin evaluar", "exploracion")
    r["scoreGauge"].show()
    r["scoreGauge"].set_score(None, animate=False)
    r["scoreGauge"].set_percentile("Pendiente")
    r["mOperadores"].set_value("0/16")
    r["mIdeas"].set_value("0")
    r["mConvergencia"].set_value("—")
    r["mBestScore"].set_value("—")
    _activity(win, "cyan", f"Problema base definido: {problem[:60]}")
    _set_buttons(
        win,
        {
            "navNuevaIdea": True,
            "navGenerar": True,
            "navInventar": True,
            "navEvaluar": False,
            "navRed": False,
            "navHistorial": True,
            "navBlackforge": True,
            "navSupra": True,
        },
    )
    _suggest(win, "navGenerar")


# ---------------------------------------------------------------------------
# S3 — GENERANDO  (activate() genera Y evalúa; la fase visual se divide)
# ---------------------------------------------------------------------------
def _generate_criba_packet(problem: str) -> dict[str, Any]:
    """Return deterministic generation immediately; enhance in background."""
    packet = activate(problem)
    packet.setdefault("semantic_generation", {})
    packet["semantic_generation"]["status"] = "pending"
    return packet


def _enhance_packet_async(packet: dict[str, Any]) -> None:
    """Enhance packet in background; never blocks the deterministic result."""
    try:
        from ..model_runtime import enhance_criba_packet
        enhance_criba_packet(packet)
        # The runtime, not worker completion, owns semantic generation status.
        semantic = packet.get("semantic_generation")
        if (not isinstance(semantic, dict) or semantic.get("status") not in (
                "ok", "partial", "fallback", "disabled", "empty")):
            packet["semantic_generation"] = {
                "status": "fallback",
                "error": "El runtime no devolvió un estado semántico válido.",
            }
    except Exception as exc:
        packet["semantic_generation"] = {
            "status": "fallback", "error": str(exc),
        }


def _launch_generation_enhancement(win: Any, packet: dict[str, Any]) -> None:
    # Treat a published packet as UI-owned. The worker only modifies its copy.
    ticket = _ViewWork("enhance")
    win._cbs_enhancement = ticket
    detached = deepcopy(packet)

    def job() -> dict[str, Any]:
        if not ticket.cancel.is_set():
            _enhance_packet_async(detached)
        return detached

    def current() -> bool:
        return getattr(win, "_cbs_enhancement", None) is ticket

    def publish(enhanced: dict[str, Any]) -> None:
        win._cbs_enhancement = None
        if win.packet is packet and not ticket.cancel.is_set():
            win.packet = enhanced
            _render_generation_model_status(win, enhanced)

    def failed(message: str) -> None:
        win._cbs_enhancement = None
        if win.packet is packet and not ticket.cancel.is_set():
            packet["semantic_generation"] = {"status": "fallback", "error": message}
            _render_generation_model_status(win, packet)

    worker = Worker(job)
    _connect_view_result(win, worker, current, publish, failed)
    try:
        _start_worker(win, worker, "enhance")
    except Exception as exc:  # noqa: BLE001 — optional enhancement must not break generation
        worker.signals.fail.emit(str(exc))


def on_generar(win: Any) -> None:
    win.nav["navGenerar"].setChecked(False)
    if getattr(win, "_cbs_view_work", None) is not None:
        return
    if not win.problem:
        show_error(win, "Generar", "Define primero el problema base (Nueva idea).")
        return
    problem = str(win.problem)
    ticket = _begin_criba_view_work(win, "generate")
    r = win.refs
    _lock_mutators(win)
    _suggest(win, None)
    win.nav["navGenerar"].set_state("running", "Ejecutando operadores...")
    r["stages"]["stageGenerar"].set_state("active", spinning=True)
    _activity(win, "blue", "Generación iniciada (16 operadores)")

    def accept(packet: dict[str, Any]) -> None:
        # A newly generated packet is not the previous interpretation sheet.
        _cancelar_protocolo_pendiente(win)
        win.invent_sheet = None
        win.packet = None
        context = getattr(win, "_ctx", None)
        if context is not None:
            context.selected_candidate_id = None
        _clear_journey_outputs(win)
        right_panel = getattr(win, "right_panel", None)
        if right_panel is not None:
            right_panel.supra.setEnabled(False)
        _on_generated(win, packet)
        _launch_generation_enhancement(win, packet)

    worker = Worker(lambda: _generate_criba_packet(problem))
    _launch_criba_view_work(
        win, ticket, worker, accept,
        lambda msg: on_operation_error(win, "navGenerar", "stageGenerar", msg),
    )


def _on_generated(win: Any, packet: dict[str, Any]) -> None:
    win.packet = packet
    r = win.refs
    ideas = packet["innovation"]["ideas"]
    win.nav["navGenerar"].set_state("done")
    r["stages"]["stageGenerar"].set_state("done")
    r["connectors"][1].set_lit(True)
    r["stages"]["stageEvaluar"].set_state("active")
    # Ocultar spinner de progreso
    if hasattr(win, "_progress_label") and win._progress_label:
        win._progress_label.hide()
    r["mOperadores"].set_value("16/16")
    r["mIdeas"].set_value(str(len(ideas)))
    _activity(
        win,
        "blue",
        f"{len(ideas)} ideas generadas "
        f"({packet['innovation']['real_divergent_count']} divergencia real)",
    )
    _render_generation_model_status(win, packet)
    _set_buttons(
        win,
        {
            "navNuevaIdea": True,
            "navGenerar": True,
            "navInventar": True,
            "navEvaluar": True,
            "navRed": True,
            "navHistorial": True,
            "navBlackforge": True,
        },
    )
    _suggest(win, "navEvaluar")



def _render_generation_model_status(win: Any, packet: dict[str, Any]) -> None:
    semantic = packet.get("semantic_generation", {})
    if semantic.get("status") in {"ok", "partial"}:
        enhanced_count = int(semantic.get("enhanced_count", 0))
        innovation = packet.get("innovation")
        ideas = innovation.get("ideas") if isinstance(innovation, dict) else None
        candidate_count = int(semantic.get(
            "candidate_count", len(ideas) if isinstance(ideas, list) else enhanced_count,
        ))
        suffix = " · respuesta parcial" if semantic.get("status") == "partial" else ""
        context = semantic.get("context_limit")
        if suffix and isinstance(context, dict):
            required = context.get("requested_tokens")
            available = context.get("available_tokens")
            if (
                type(required) is int
                and type(available) is int
                and 0 < available < required <= 999_999_999
            ):
                suffix += (
                    f" · Contexto: {required} necesarios, {available} disponibles. "
                    "Amplíalo en Modelos IA y reinicia llama-server si está abierto."
                )
        _activity(
            win,
            "orange" if semantic.get("status") == "partial" else "cyan",
            f"{enhanced_count}/{candidate_count} ideas prioritarias redactadas por "
            f"{semantic.get('model', 'modelo local')} "
            f"({semantic.get('reasoning', 'balanced')}){suffix}",
        )
        win.footerSegs["fsModelo"].set_value(str(semantic.get("model") or "Modelo local"))
    elif semantic.get("status") == "fallback":
        _activity(win, "orange", f"Modelo no disponible: {semantic.get('error', 'fallback')}")
        win.footerSegs["fsModelo"].set_value("Determinista · fallback LLM")

# ---------------------------------------------------------------------------
# S3b — INVENTAR (mismo servicio criba.inventar.invent que la CLI)
# ---------------------------------------------------------------------------
def _run_inventar(
    problem: str,
    *,
    backend: str | None = None,
    model: str | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    mode: str = "stratified",
    seed: int | None = None,
    history_storage: Any = True,
) -> dict[str, Any]:
    """Compatibility entry to the same service used by BLACKFORGE."""
    from ..invention_service import run_invention

    return run_invention(problem, backend=backend, model=model, progress=progress,
                         cancel_requested=cancel_requested, mode=mode, seed=seed,
                         history_storage=history_storage)


def _invention_controls(win: Any) -> tuple[str, int | None]:
    """Read the optional mode/seed controls without requiring them on old hosts."""
    topcards = getattr(win, "topcards", None)
    selector = getattr(topcards, "mode_selector", None)
    mode = str(selector.currentData() or "stratified") if selector is not None else "stratified"

    seed_input = getattr(topcards, "seed_input", None)
    raw = seed_input.text().strip() if seed_input is not None else ""
    if not raw:
        return mode, None
    try:
        seed = int(raw, 10)
    except ValueError as exc:
        raise ValueError("La semilla debe ser un entero decimal.") from exc
    if not 0 <= seed < 2**64:
        raise ValueError("La semilla debe estar entre 0 y 2^64-1.")
    return mode, seed


def on_inventar(win: Any) -> None:
    win.nav["navInventar"].setChecked(False)
    if getattr(win, "_cbs_view_work", None) is not None:
        return
    from ..invention_service import OFFLINE_INVENTION_MESSAGE, invention_offline

    if invention_offline():
        show_error(win, "Inventar", OFFLINE_INVENTION_MESSAGE)
        return
    if not win.problem:
        show_error(win, "Inventar", "Define primero el problema base (Nueva idea).")
        return
    try:
        mode, seed = _invention_controls(win)
    except ValueError as exc:
        show_error(win, "Inventar", str(exc))
        return
    # Never start a model from the startup placeholder or a read-only catalog.
    # Preflight before locking mutators or creating any provider attempts.
    selected = getattr(getattr(win, "topcards", None), "interpreter_selector", None)
    chosen = selected.currentData() if selected is not None else None
    # The classic CribaMainWindow has no Shadow interpreter selector.
    # Preserve its original default path; apply this gate only to Shadow.
    if selected is not None and (
        chosen is None or (
            isinstance(chosen, str) and
            (chosen.startswith("source:") or chosen.startswith("catalog:"))
        ) or (isinstance(chosen, (tuple, list)) and chosen and
               chosen[0] in {"opencode_catalog", "openrouter_catalog", "ollama_catalog"})
    ):
        show_error(win, "Cargar modelo",
                   "Selecciona y activa primero un modelo desde Hermes, Ollama o GGUF. "
                   "OpenCode y OpenRouter están disponibles solo para explorar sus catálogos.")
        return
    local_state_at_queue = None
    if selected is not None and chosen == "local_llama":
        try:
            local_state_at_queue = _local_run_state_snapshot()
        except ValueError:
            show_error(
                win, "Modelo local · configuración",
                "No es seguro leer el perfil actual. Revisa el archivo "
                "de configuración antes de generar."
            )
            return
        active = _shadow_local_active_identity(snapshot=local_state_at_queue)
        if active is None:
            show_error(
                win, "Modelo local · identidad",
                "No hay perfil local activo, o CRIBA_LOCAL_MODEL/CRIBA_LOCAL_BASE "
                "no coincide con el perfil elegido. Ajusta la configuración "
                "antes de Inventar."
            )
            return
        if selected is not None:
            pinned = selected.itemData(
                selected.currentIndex(), Qt.ItemDataRole.UserRole + 2
            )
            if pinned is not None and (
                not isinstance(pinned, (tuple, list)) or len(pinned) != 2
                or active[:2] != tuple(pinned)
                or active[2] != "http://127.0.0.1:11434"
            ):
                show_error(
                    win, "Ollama · perfil cambiado",
                    "El perfil activo ha cambiado desde la selección del "
                    "modelo. Vuelve a cargar y seleccionar el modelo."
                )
                return
    if isinstance(chosen, (tuple, list)) and chosen and chosen[0] == "openai_compatible":
        if not _hermes_proxy_base_ok():
            show_error(win, "Hermes",
                       "Configura el proxy local Hermes con "
                       "CRIBA_EXTERNAL_BASE_URL=http://127.0.0.1:8645/v1, "
                       "CRIBA_EXTERNAL_API_KEY vacío y proveedor correcto.")
            return
    # The cloud interpreter can silently choose a different critic from env.
    # Do not send a second request to an invisible or retired model.
    if (selected is not None and isinstance(chosen, (tuple, list))
            and len(chosen) == 2 and chosen[0] == "openai_compatible"):
        critic = os.environ.get("CRIBA_CRITIC_MODEL", "").strip()
        if critic and critic != str(chosen[1]):
            show_error(
                win, "Hermes · modelo de crítica",
                "CRIBA_CRITIC_MODEL configura un segundo modelo distinto "
                "al elegido. Ajusta esta variable al modelo seleccionado o "
                "elimínala antes de Inventar."
            )
            return
    zero_only = bool(
        selected is not None and
        selected.itemData(selected.currentIndex(), Qt.ItemDataRole.UserRole + 3)
    )
    # Catalog tariffs do not prove account pricing or subscription quota.
    # A Hermes catalog choice must be authorized per run before ANY mutator.
    if (selected is not None and isinstance(chosen, (tuple, list))
            and len(chosen) == 2 and chosen[0] == "openai_compatible"):
        consent_identity = (
            selected.currentIndex(), selected.currentData(), win.problem,
            _hermes_run_env_snapshot(), mode, seed, zero_only,
        )
        from PySide6.QtWidgets import QMessageBox

        consent = QMessageBox.question(
            win, "Hermes · autorización de inferencia",
            "El precio, plan y cuota del modelo no están verificados. "
            "Inventar puede enviar varias peticiones (propuesta, crítica "
            "y reintentos) y consumir créditos. ¿Autorizas esta ejecución?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if consent != QMessageBox.StandardButton.Yes:
            return
        # Qt's nested modal loop allows selection/problem/env changes during
        # consent. An approval for A must never launch model B or a new problem.
        try:
            current_identity = (
                selected.currentIndex(), selected.currentData(), win.problem,
                _hermes_run_env_snapshot(), *_invention_controls(win),
                bool(selected.itemData(selected.currentIndex(), Qt.ItemDataRole.UserRole + 3)),
            )
            current_data = selected.currentData()
            still_hermes = (
                isinstance(current_data, (tuple, list))
                and len(current_data) == 2
                and current_data[0] == "openai_compatible"
            )
        except (RuntimeError, ValueError):
            current_identity, still_hermes = None, False
        if (current_identity != consent_identity or not _hermes_proxy_base_ok()
                or not still_hermes):
            show_error(
                win, "Hermes · consentimiento caducado",
                "El modelo, problema, ajustes o conexión cambiaron durante "
                "la autorización. Revisa la selección y vuelve a confirmar."
            )
            return
    if getattr(win, "_cbs_view_work", None) is not None:
        return  # A nested consent dialog may have triggered another operation.
    ticket = _begin_criba_view_work(win, "interpret")
    _cancelar_protocolo_pendiente(win)
    _lock_mutators(win)
    _suggest(win, None)
    win.nav["navInventar"].set_state("running", "Cruce → hipótesis → antecedentes...")
    _activity(
        win,
        "blue",
        f"Inventar iniciado (cruce → interpretación → antecedentes) · {mode}"
        + (f" · semilla {seed}" if seed is not None else " · semilla automática"),
    )

    selector = getattr(getattr(win, "topcards", None), "interpreter_selector", None)
    backend = str(selector.currentData() if selector is not None else "openai_compatible")
    # El selector guarda (backend, model) en userData cuando la entrada es un
    # modelo libre concreto; las entradas heredadas solo llevan el backend.
    model = None
    if selector is not None:
        data = selector.currentData()
        if isinstance(data, (tuple, list)) and len(data) == 2:
            backend, model = str(data[0]), (str(data[1]) or None)
    # Snapshot the accepted question; a queued worker must not read a later
    # mutable UI field and attribute it to the selected model/consent.
    problem_snapshot = str(win.problem)
    remote_env_at_queue = (
        _hermes_run_env_snapshot()
        if selected is not None and backend == "openai_compatible"
        else None
    )
    win.interpreter_cancel_requested = False
    topcards = getattr(win, "topcards", None)
    evidence_selector = (
        getattr(topcards, "evidence_mode_selector", None)
        if topcards is not None
        else None
    )
    evidence_mode = (
        str(evidence_selector.currentData() or "creative")
        if evidence_selector is not None
        else "creative"
    )
    win.evidence_mode = evidence_mode
    if topcards is not None:
        topcards.interpreter_selector.setEnabled(False)
        search = getattr(topcards, "catalog_search", None)
        if search is not None:
            search.setEnabled(False)
        topcards.cancel_interpretation.setEnabled(True)
        topcards.cancel_interpretation.setText("Cancelar interpretación")
        topcards.cancel_interpretation.show()
        topcards.interpreter_status.setText(
            f"{topcards.interpreter_selector.currentText()} · comprobando disponibilidad…"
        )

    history_store = win.store
    holder: dict[str, Worker] = {}

    def _task() -> dict[str, Any]:
        if ticket.cancel.is_set():
            raise RuntimeError("Interpretación cancelada antes de iniciar.")
        # A consented GUI selection is not permission to dispatch with a
        # different runtime environment after the worker leaves the queue.
        if remote_env_at_queue is not None and (
            _hermes_run_env_snapshot() != remote_env_at_queue
            or not _hermes_proxy_base_ok()
        ):
            raise RuntimeError(
                "REMOTE_CONFIG_CHANGED_BEFORE_DISPATCH: "
                "la configuración de Hermes cambió antes de iniciar."
            )
        if backend == "openai_compatible" and zero_only:
            from ..interpreter_sources import discover_models
            try:
                advertised = discover_models("hermes")
            except ValueError:
                raise RuntimeError(
                    "No se pudo reconfirmar la tarifa 0/0. No se envió ningún prompt."
                ) from None
            if not any(row.model_id == model and row.zero_price_reported
                       for row in advertised.models):
                raise RuntimeError(
                    "Hermes ya no anuncia este modelo a tarifa 0/0. No se envió ningún prompt."
                )
            if (ticket.cancel.is_set() or _hermes_run_env_snapshot() != remote_env_at_queue
                    or not _hermes_proxy_base_ok()):
                raise RuntimeError(
                    "La solicitud se canceló o la conexión cambió. No se envió ningún prompt."
                )
        if local_state_at_queue is not None:
            try:
                current_local_state = _local_run_state_snapshot()
            except ValueError:
                current_local_state = None
            if current_local_state != local_state_at_queue:
                raise RuntimeError(
                    "LOCAL_CONFIG_CHANGED_BEFORE_DISPATCH: "
                    "el perfil local cambió antes de iniciar."
                )
        sheet = _run_inventar(
            problem_snapshot,
            backend=backend,
            model=model,
            mode=mode,
            seed=seed,
            history_storage=history_store,
            progress=lambda payload: holder["worker"].signals.progress.emit(payload),
            cancel_requested=ticket.cancel.is_set,
        )
        from ..evidence_modes import apply_evidence_mode

        return apply_evidence_mode(sheet, evidence_mode)

    worker = Worker(_task)
    holder["worker"] = worker
    _launch_criba_view_work(
        win, ticket, worker, lambda sheet: _on_invented(win, sheet),
        lambda msg: _on_invent_failed(win, msg),
        lambda payload: _on_invent_progress(win, payload),
    )


def _finish_invent_controls(win: Any) -> None:
    topcards = getattr(win, "topcards", None)
    if topcards is None:
        return
    topcards.interpreter_selector.setEnabled(True)
    search = getattr(topcards, "catalog_search", None)
    if search is not None:
        search.setEnabled(bool(_interpreter_catalog_rows(win)))
    topcards.cancel_interpretation.hide()


def _on_invent_progress(win: Any, payload: dict[str, Any]) -> None:
    topcards = getattr(win, "topcards", None)
    if topcards is None:
        return
    topcards.interpreter_status.setText(
        f"Interpretación {payload.get('completed', 0)} · "
        f"{payload.get('status', 'PENDIENTE')} · "
        f"{payload.get('candidate', '')}"
    )


def on_cancel_inventar(win: Any) -> None:
    """Solicita cancelación cooperativa tras la petición HTTP en curso."""
    win.interpreter_cancel_requested = True
    ticket = getattr(win, "_cbs_view_work", None)
    if ticket is not None and ticket.kind == "interpret":
        ticket.cancel.set()
    topcards = getattr(win, "topcards", None)
    if topcards is not None:
        topcards.cancel_interpretation.setEnabled(False)
        topcards.cancel_interpretation.setText("Cancelación solicitada…")
        topcards.interpreter_status.setText(
            "Cancelación solicitada; se aplicará al terminar la petición en curso."
        )
    _activity(win, "amber", "Cancelación de interpretación solicitada")


def _on_invent_failed(win: Any, message: str) -> None:
    _finish_invent_controls(win)
    on_operation_error(win, "navInventar", None, message)
    # on_operation_error no re-habilita navInventar cuando hay problema pero
    # no packet (has_packet=False), dejando los botones bloqueados tras fallo.
    _restore_buttons_after_op(win)


def _render_interpreter_outputs(win: Any, sheet: dict[str, Any]) -> None:
    """Carga una propuesta por vez para lectura clara y trazable."""
    candidates = getattr(win, "candidates", None)
    if candidates is None:
        return
    from .shadow_pertinence import initial_interpreter_index

    entries = list(sheet.get("entries", []))
    index = initial_interpreter_index(sheet.get("query"), entries)
    if index:
        candidates.set_interpreter_entries(entries, initial_index=index)
    else:
        candidates.set_interpreter_entries(entries)


def _on_invented(win: Any, sheet: dict[str, Any]) -> None:
    """Muestra la ficha honesta: pendientes como pendientes, sin fabricar."""
    _cancelar_protocolo_pendiente(win)
    _finish_invent_controls(win)
    win.invent_sheet = sheet
    r = win.refs
    totals = sheet["totals"]
    n_entries = len(sheet["entries"])
    pending = totals["pending_interpretation"]
    valid = sum(
        1
        for entry in sheet["entries"]
        if entry.get("estado_interpretacion") == "PROPUESTA"
        and str(entry.get("mecanismo") or "").strip()
    )
    win.nav["navInventar"].set_state(
        "done",
        f"operación terminada: {valid}/{n_entries} propuestas válidas; SUPRA no ejecutado",
    )
    interpreter_state = sheet.get("interpreter") or {}
    topcards = getattr(win, "topcards", None)
    if topcards is not None:
        connected = bool(interpreter_state.get("conectado"))
        provider = str(interpreter_state.get("provider") or "desconocido")
        model = str(interpreter_state.get("model_requested") or "desconocido")
        reason = str(interpreter_state.get("motivo") or "sin motivo declarado")
        topcards.interpreter_status.setText(
            f"{'Disponible' if connected else 'No disponible'} · "
            f"proveedor {provider} · modelo {model} · {reason} · "
            f"interpretación válida {valid}/{n_entries}"
        )
    _render_interpreter_outputs(win, sheet)
    # A recovered invention sheet may have no interpretable proposals but
    # still have an original fsynced local intent. The button may perform a
    # GET-only recovery, or after explicit separate consent reserve the
    # original local batch's FIRST POST. Never POST during rendering.
    recoverable_supra_batch = False
    first_prepared_dispatch_available = False
    if valid == 0 and isinstance(sheet.get("run_id"), str):
        try:
            from .supra_batch_resume import resolve_archived_batch
            prior = resolve_archived_batch(sheet)
            recoverable_supra_batch = (
                prior is not None and prior["committed"]
                and prior["remote_state"] in ("UNKNOWN", "READBACK_OBSERVED")
            )
            first_prepared_dispatch_available = (
                prior is not None and prior["committed"]
                and prior["remote_state"] == "NOT_ATTEMPTED"
            )
        except (OSError, ValueError, TypeError):
            # Fail closed on a corrupt journal; no GET/POST in render path.
            recoverable_supra_batch = False
    right_panel = getattr(win, "right_panel", None)
    if right_panel is not None:
        right_panel.supra.setEnabled(
            valid > 0 or recoverable_supra_batch or first_prepared_dispatch_available
        )
        right_panel.protocolo.setEnabled(valid > 0)

    evidence_label = str(sheet.get("evidence_mode_label") or "Creativo")
    evidence_state = str(sheet.get("evidence_status") or "NO VALIDADO")
    r["ideaTitle"].setText(f"Inventar · {sheet['query'][:100]}")
    r["ideaSummary"].setText(
        f"Modo {evidence_label} · {evidence_state} · Operación terminada · "
        f"{n_entries} candidatos · {valid} propuestas válidas · "
        f"interpretación pendiente: {pending} · SUPRA no ejecutado · "
        + ("recuperación GET-only disponible · " if recoverable_supra_batch else "")
        + ("primer envío SUPRA requiere confirmación · "
           if first_prepared_dispatch_available else "")
        + f"UNRESOLVED: {totals['unresolved']} · "
        f"PARTIAL: {totals['partial_prior_art']} · SURVIVED: {totals['survived_search']}"
    )
    if valid == 0:
        set_chip(
            r["ideaEstadoChip"],
            f"0 propuestas válidas · {pending} pendientes · {evidence_state}",
            "exploracion",
        )
        candidates = getattr(win, "candidates", None)
        if candidates is not None:
            candidates.output_tabs.setCurrentWidget(candidates.interpretation_output)
    else:
        set_chip(
            r["ideaEstadoChip"],
            f"{valid} propuestas válidas · {pending} pendientes · {evidence_state}",
            "ideacion",
        )
    _activity(
        win,
        "cyan" if valid else "amber",
        f"Inventar terminó: {valid}/{n_entries} propuestas válidas · "
        f"{pending} pendientes · SUPRA no ejecutado",
    )

    lines = [
        f"Problema: {sheet['query']}",
        f"Semilla: {sheet['seed']} · modo: {sheet['mode']}",
        "",
    ]
    for i, entry in enumerate(sheet["entries"], 1):
        lines.append(f"{i}. {entry['title']}")
        if entry["estado_interpretacion"] == "PROPUESTA":
            lines.append(f"   hipótesis: {entry['hipotesis'][:200]}")
            lines.append(f"   mecanismo: {entry['mecanismo'][:200]}")
        else:
            reason = entry.get("interpretacion_error") or "sin modelo disponible"
            lines.append(f"   interpretación PENDIENTE ({reason})")
        lines.append(f"   prior-art: {entry['prior_art']['verdict']}")
        lines.append("")
    lines.append(
        f"Totales — ideas: {totals['ideas']} · pendientes: {pending} · "
        f"UNRESOLVED: {totals['unresolved']} · "
        f"PARTIAL: {totals['partial_prior_art']} · "
        f"SURVIVED: {totals['survived_search']}"
    )
    ledger = sheet.get("ledger_path")
    if ledger:
        lines.append(f"Ledger: {ledger}")
    sheet["ficha_texto"] = "\n".join(lines)
    _activity(win, "cyan", "Ficha de inventar disponible (win.invent_sheet)")
    _restore_buttons_after_op(win)


# ---------------------------------------------------------------------------
# S4 -> S5 — EVALUANDO -> RANKING LISTO
# ---------------------------------------------------------------------------
def on_evaluar(win: Any) -> None:
    win.nav["navEvaluar"].setChecked(False)
    if getattr(win, "_cbs_view_work", None) is not None:
        return
    if not win.packet:
        show_error(win, "Evaluar", "Genera ideas antes de evaluar.")
        return
    r = win.refs
    _lock_mutators(win)
    _suggest(win, None)
    win.nav["navEvaluar"].set_state("running", "Midiendo convergencia...")
    r["stages"]["stageEvaluar"].set_state("active", spinning=True)
    ticket = _begin_criba_view_work(win, "evaluate")
    packet = win.packet

    def accept(rows: list[dict[str, Any]]) -> None:
        if win.packet is packet:
            _on_evaluated(win, rows)

    worker = Worker(lambda: _build_ranking_rows(packet))
    _launch_criba_view_work(
        win, ticket, worker, accept,
        lambda msg: on_operation_error(win, "navEvaluar", "stageEvaluar", msg),
    )


def _build_ranking_rows(packet: dict[str, Any]) -> list[dict[str, Any]]:
    """Ranking rows with an explicit absent-vs-measured contract.

    ``value_score`` and ``convergencia`` come from the idea's ``convergence``.
    When the idea carries no convergence (e.g. an offline proposal that was never
    evaluated), the field is ``None`` — **not** 0.0. A defaulted 0.0 would be
    displayed as a measurement when nothing was measured.
    """

    rows: list[dict[str, Any]] = []
    # S06 adapter: Shadow (idea) -> T104/T111 producer -> MCDA consumer canonical.
    # El catalog real se carga una vez por lote; el adapter resuelve el method
    # por method_ids/family y devuelve None cuando no hay datos (ausencia, no 0.0).
    from criba.catalog import methods as _catalog_methods

    from ..intelligence.mcda_adapter import score_idea
    catalog = _catalog_methods()
    for i, idea in enumerate(packet["innovation"]["ideas"], start=1):
        conv = idea.get("convergence") or {}
        raw_score = conv.get("value_score")
        value_score = float(raw_score) if isinstance(raw_score, (int, float)) else None
        # Ausente (None): producir el score MCDA canónico sobre corpus real, no inventar.
        mcda_dossier: dict[str, Any] | None = None
        if value_score is None:
            result = score_idea(idea, catalog=catalog)
            if result is not None:
                value_score = round(result.composite, 6)
                mcda_dossier = result.to_dict()
        raw_novelty = conv.get("novelty")
        novelty = float(raw_novelty) if isinstance(raw_novelty, (int, float)) else None
        rows.append(
            {
                "rank": i,
                "id": idea.get("id", ""),
                "titulo": idea.get("title") or idea.get("description", ""),
                "descripcion": idea.get("description", ""),
                "value_score": value_score,
                "convergencia": novelty,
                "evaluada": value_score is not None,
                "estado": "candidata" if i <= 3 else ("eval" if i <= 6 else "exploracion"),
                "mcda": mcda_dossier,
            }
        )
    return rows


def _archived_criba_packet_state(win: Any, packet: dict[str, Any]) -> str | None:
    verified = getattr(win, "_verified_criba_archive", None)
    if verified is None or packet.get("activation_id") != verified[0]:
        return None
    from .dialogs import criba_history_fingerprint

    try:
        if criba_history_fingerprint(packet) == verified[1]:
            return "unchanged"
    except (TypeError, ValueError, RecursionError):
        pass
    return "conflict"


def _on_evaluated(win: Any, rows: list[dict[str, Any]]) -> None:
    r = win.refs
    packet = win.packet
    win.nav["navEvaluar"].set_state("done")
    r["stages"]["stageEvaluar"].set_state("done")
    r["connectors"][2].set_lit(True)
    r["stages"]["stageGuardar"].set_state("active")
    r["rankingModel"].set_rows(rows)
    candidates = getattr(win, "candidates", None)
    archive_state = _archived_criba_packet_state(win, packet)
    if candidates is not None:
        candidates.save_idea.setEnabled(bool(rows) and archive_state != "unchanged")
    r["rankingEmpty"].hide()
    r["rankingTable"].show()
    r["rankingTabs"].setCurrentIndex(0)
    if rows:
        best = rows[0]
        r["ideaTitle"].setText(best["titulo"][:120])
        r["ideaSummary"].setText(best["descripcion"][:240])
        set_chip(r["ideaEstadoChip"], "En evaluación", "eval")
        r["scoreGauge"].show()
        # Absent value (None) is not a measurement: show it as such, not as 0.00.
        if best["value_score"] is None:
            r["scoreGauge"].set_score(None)
            r["mBestScore"].set_value("sin evaluar")
            r["scoreGauge"].set_percentile("Sin evaluar")
        else:
            r["scoreGauge"].set_score(best["value_score"])
            r["mBestScore"].set_value(f"{best['value_score']:.2f}")
            pct = max(1, round(100 / max(1, len(rows))))
            r["scoreGauge"].set_percentile(f"Alto impacto · Top {pct}% del set")
        r["rankingTable"].selectRow(0)
    else:
        r["scoreGauge"].set_score(None)
        r["scoreGauge"].set_percentile("Sin evaluar")
        r["mBestScore"].set_value("sin evaluar")
    conv_global = packet["metrics"].get("divergence", 0)
    r["mConvergencia"].set_value(f"{conv_global}%")
    _update_charts(win, rows)
    win.footerSegs["fsSesion"].set_value(f"CRB-{packet['activation_id'][:8].upper()}")
    win.footerSegs["fsIdeas"].set_value(str(len(rows)))
    win.footerSegs["fsConvergencia"].set_value(f"{conv_global}%")
    win.footerSegs["fsUltima"].set_value(datetime.now().strftime("%d/%m %H:%M"))
    _activity(
        win,
        "blue",
        f"Idea evaluada: {rows[0]['titulo'][:60]} "
        f"(score {rows[0]['value_score']:.2f})"
        if rows and rows[0]["value_score"] is not None
        else (
            f"Idea sin evaluar: {rows[0]['titulo'][:60]}"
            if rows
            else "Evaluación sin ideas"
        ),
    )
    _set_buttons(
        win,
        {
            "navNuevaIdea": True,
            "navGenerar": True,
            "navInventar": True,
            "navEvaluar": True,
            "navRed": True,
            "navHistorial": True,
            "navBlackforge": True,
            "navSupra": True,
        },
    )
    if archive_state == "unchanged":
        r["stages"]["stageGuardar"].set_state("done")
        r["connectors"][3].set_lit(True)
        r["stages"]["stageEvolucionar"].set_state("active")
        set_chip(r["ideaEstadoChip"], "Sesión guardada", "guardada")
        _suggest(win, None)
    else:
        _suggest(win, "navRed")


def _update_charts(win: Any, rows: list[dict[str, Any]]) -> None:
    r = win.refs
    t = win.t
    if not rows:
        return
    # Only evaluated ideas have a score; absent values (None) are not plotted.
    scores = [row["value_score"] for row in rows if row["value_score"] is not None]
    if not scores:
        r["scoreHistogram"].set_bins([])
    else:
        lo, hi = min(scores), max(scores)
        span = (hi - lo) or 1.0
        nbins = 6
        bins = []
        for i in range(nbins):
            edge = lo + span * (i + 0.5) / nbins
            count = sum(
                1
                for s in scores
                if lo + span * i / nbins <= s <= lo + span * (i + 1) / nbins
            )
            bins.append((edge, count))
        r["scoreHistogram"].set_bins(bins)
    # donut por familia de operador (datos reales del packet)
    from collections import Counter

    fams = Counter(i.get("family", "otros") for i in win.packet["innovation"]["ideas"])
    top = fams.most_common(4)
    rest = sum(fams.values()) - sum(c for _, c in top)
    segs = []
    while r["donutLegend"].count():
        item = r["donutLegend"].takeAt(0)
        if item.widget():
            item.widget().deleteLater()
    from .widgets import LegendRow

    total = sum(fams.values()) or 1
    for idx, (name, count) in enumerate(top, start=1):
        color = QColor(t.chart(idx))
        segs.append((name, float(count), color))
        r["donutLegend"].addWidget(LegendRow(t.chart(idx), name, f"{round(100 * count / total)}%"))
    if rest > 0:
        segs.append(("Otros", float(rest), QColor(t.chart(5))))
        r["donutLegend"].addWidget(LegendRow(t.chart(5), "Otros", f"{round(100 * rest / total)}%"))
    r["catDonut"].set_segments(segs)
    r["catDonut"].set_center(str(len(rows)), "ideas totales")


# ---------------------------------------------------------------------------
# S6 — GUARDADO COMPLETADO
# ---------------------------------------------------------------------------
def _confirm_save(win: Any, ident: str, *, invention: bool) -> None:
    win.saved_ids.add(ident)
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.save_idea.setEnabled(False)
    win.nav["navRed"].set_state("done")
    r = win.refs
    r["stages"]["stageGuardar"].set_state("done")
    if invention:
        set_chip(r["ideaEstadoChip"], "Propuesta guardada", "guardada")
        _activity(win, "success", "Propuesta y cruce completo guardados en el historial")
        return
    r["connectors"][3].set_lit(True)
    r["stages"]["stageEvolucionar"].set_state("active")
    set_chip(r["ideaEstadoChip"], "Sesión guardada", "guardada")
    # Storage.save retains the entire packet, not an isolated rank-1 decision.
    _activity(win, "success", f"Sesión completa guardada: {win.problem[:60]}")
    win.nav["navRed"].setEnabled(False)
    _suggest(win, None)


def _dispatch_shadow_save(
    win: Any, store: Any, query: str, original: dict[str, Any],
    *, invention: bool, selected_index: int,
) -> None:
    from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

    class SavingDialog(QDialog):
        def reject(self) -> None:
            # Once dispatched, SQLite may already have committed. Escape/X cannot
            # promise rollback or discard the acknowledgement of an in-flight write.
            pass

    try:
        snapshot = deepcopy(original)
    except Exception as exc:  # noqa: BLE001 — no operation was dispatched
        on_operation_error(win, "navRed", "stageGuardar", str(exc))
        return
    handle = object()
    dialog = SavingDialog(win)
    dialog.setWindowTitle("Guardar en el historial")
    dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    layout = QVBoxLayout(dialog)
    label = QLabel("Guardando esta sesión en el historial…\n"
                   "Puedes cerrar la ventana cuando termine el guardado.", dialog)
    layout.addWidget(label)
    win._cbs_archive_ticket = handle
    dialog.show()

    def persist() -> tuple[str | None, str | None]:
        try:
            if invention:
                return store.save_invention(snapshot, selected_index=selected_index), None
            return store.save(query, snapshot, {"gui": True, "screen": "innovacion"}), None
        except sqlite3.IntegrityError:
            return None, ("No se pudo añadir la sesión: el historial rechazó el registro. "
                          "No se sobrescribió ningún archivo.")
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return None, ("El historial está ocupado. No se guardó la sesión. "
                              "Espera a que termine el otro proceso y vuelve a intentarlo.")
            return None, str(exc)

    def complete(result: tuple[str | None, str | None]) -> None:
        ident, message = result
        win._cbs_archive_ticket = None
        dialog.done(0)
        dialog.deleteLater()
        current = getattr(win, "invent_sheet", None) if invention else win.packet
        owns_view = (win.problem == query and win.store is store and current is original
                     and current == snapshot)
        if ident is None:
            detail = message or "No se guardó la sesión."
            if owns_view:
                on_operation_error(win, "navRed", "stageGuardar", detail)
                win.errorBanner._operation_key = "shadowArchive"
            else:
                _activity(win, "error", f"No se guardó la sesión anterior: {detail}")
        elif owns_view:
            if getattr(win.errorBanner, "_operation_key", None) == "shadowArchive":
                win.errorBanner._operation_key = None
                win.errorBanner.hide()
            _confirm_save(win, ident, invention=invention)
        else:
            # Defensive protection if the originating runtime view was replaced
            # outside normal modal user interactions. A real commit remains true.
            win.saved_ids.add(ident)
            _activity(win, "success", "La sesión anterior se guardó en el historial.")

    worker = Worker(persist)
    _connect_view_result(
        win, worker, lambda: getattr(win, "_cbs_archive_ticket", None) is handle,
        complete, lambda message: complete((None, message.splitlines()[0])),
    )
    try:
        _start_worker(win, worker, "archive")
    except Exception as exc:  # noqa: BLE001 — no operation was dispatched
        complete((None, str(exc)))


def on_guardar(win: Any, *, shadow_async: bool = False) -> None:
    win.nav["navRed"].setChecked(False)
    if (getattr(win, "_cbs_view_work", None) is not None
            or getattr(win, "_cbs_archive_ticket", None) is not None):
        return
    _discard_enhancement(win)
    sheet = getattr(win, "invent_sheet", None)
    if sheet is not None:
        if not isinstance(sheet, dict) or sheet.get("query") != win.problem:
            show_error(win, "Guardar", "La ficha no pertenece al problema activo.")
            return
        selected_index = getattr(getattr(win, "candidates", None), "interpretation_index", 0)
        if shadow_async:
            _dispatch_shadow_save(
                win, win.store, win.problem, sheet, invention=True, selected_index=selected_index,
            )
            return
    else:
        if not win.packet:
            show_error(win, "Guardar", "No hay evaluación que guardar.")
            return
        if win.packet.get("original_query") != win.problem:
            show_error(win, "Guardar", "El paquete no pertenece al problema activo.")
            return
        archive_state = _archived_criba_packet_state(win, win.packet)
        if archive_state == "unchanged":
            return  # The exact verified archival packet is already saved.
        if archive_state == "conflict":
            show_error(
                win, "Guardar",
                "La sesión histórica difiere del archivo cargado. Genera una sesión nueva; "
                "no se sobrescribió el historial.",
            )
            return
        if shadow_async:
            _dispatch_shadow_save(
                win, win.store, win.problem, win.packet, invention=False, selected_index=0,
            )
            return
    try:
        if sheet is not None:
            ident = win.store.save_invention(sheet, selected_index=selected_index)
        else:
            ident = win.store.save(
                win.packet["original_query"], win.packet, {"gui": True, "screen": "innovacion"},
            )
    except Exception as exc:  # noqa: BLE001
        on_operation_error(win, "navRed", "stageGuardar", str(exc))
        return
    _confirm_save(win, ident, invention=sheet is not None)


# ---------------------------------------------------------------------------
# S7 — HISTORIAL
# ---------------------------------------------------------------------------
def _check_invention_sheet_view(packet: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Check defensive render prerequisites before discarding the active view."""
    sheet = packet.get("sheet")
    index = packet.get("selected_index")
    if not isinstance(sheet, dict) or not isinstance(query := sheet.get("query"), str):
        raise ValueError("Ficha o problema incompletos.")
    totals, entries = sheet.get("totals"), sheet.get("entries")
    if (
        not query.strip()
        or not isinstance(entries, list) or type(index) is not int
        or not 0 <= index < len(entries)
        or not isinstance(totals, dict)
        or not isinstance(sheet.get("seed"), (int, str))
        or not isinstance(sheet.get("mode"), str)
        or not isinstance(sheet.get("interpreter") or {}, dict)
    ):
        raise ValueError("Metadatos de ficha incompletos.")
    for key in ("ideas", "pending_interpretation", "unresolved", "partial_prior_art",
                "survived_search"):
        if type(totals.get(key)) is not int or totals[key] < 0:
            raise ValueError("Totales archivados no disponibles.")
    for entry in entries:
        if (
            not isinstance(entry, dict) or not isinstance(entry.get("title"), str)
            or not isinstance(entry.get("estado_interpretacion"), str)
            or not isinstance(entry.get("prior_art"), dict)
            or not isinstance(entry["prior_art"].get("verdict"), str)
        ):
            raise ValueError("Hay una candidata cuyo resumen no se puede restaurar.")
        if entry["estado_interpretacion"] == "PROPUESTA" and not all(
            isinstance(entry.get(field), str) for field in ("hipotesis", "mecanismo")
        ):
            raise ValueError("Hay una propuesta cuyo resumen no se puede restaurar.")
    return sheet, index


def on_historial(win: Any) -> None:
    if _cancelar_protocolo_pendiente(win):
        panel = getattr(win, "right_panel", None)
        button = getattr(panel, "protocolo", None)
        if button is not None:
            button.setEnabled(True)  # Existing eligible proposal; no retry is triggered.
    win.nav["navHistorial"].setChecked(True)
    from .dialogs import is_blackforge_history, show_blackforge_history, show_history

    try:
        loaded = show_history(win)
    except (OSError, sqlite3.Error):
        show_error(win, "Historial", "No se pudo leer el archivo de sesiones.")
        return
    finally:
        win.nav["navHistorial"].setChecked(False)
    if loaded:
        packet = loaded.get("packet")
        if not isinstance(packet, dict):
            show_error(win, "Historial", "No se pudo restaurar este paquete.")
            return
        if is_blackforge_history(packet):
            show_blackforge_history(win, packet)
            return
        if packet.get("kind") == "invention_sheet":
            try:
                sheet, selected_index = _check_invention_sheet_view(packet)
            except ValueError as exc:
                show_error(win, "Historial", str(exc))
                return
            _apply_new_problem(win, sheet["query"])
            _on_invented(win, sheet)
            win.candidates.show_interpreter_entry(selected_index)
            _activity(win, "cyan", "Propuesta recuperada del historial; no se ha regenerado")
            return
        try:
            problem = packet["original_query"]
            if not isinstance(problem, str) or not problem.strip():
                raise ValueError("El paquete archivado no tiene problema base.")
            activation = packet.get("activation_id")
            if (
                not isinstance(activation, str) or not activation.strip()
                or not isinstance(packet.get("metrics"), dict)
                or not isinstance(packet.get("innovation"), dict)
                or not isinstance(packet["innovation"].get("ideas"), list)
            ):
                raise ValueError("El paquete archivado no pertenece al formato admitido.")
            rows = _build_ranking_rows(packet)
        except (KeyError, TypeError, ValueError):
            show_error(win, "Historial", "No se pudo restaurar este paquete.")
            return
        archive = loaded.get("verified_criba_archive")
        _apply_new_problem(win, problem)
        if isinstance(archive, tuple) and len(archive) == 2 and archive[0] == activation:
            win._verified_criba_archive = archive
            win.saved_ids.add(activation)
        win.packet = packet
        r = win.refs
        r["stages"]["stageProblema"].set_state("done")
        r["connectors"][0].set_lit(True)
        r["stages"]["stageGenerar"].set_state("done")
        r["connectors"][1].set_lit(True)
        r["mOperadores"].set_value("16/16")
        r["mIdeas"].set_value(str(len(rows)))
        _activity(win, "cyan", f"Sesión cargada del historial: {win.problem[:50]}")
        _on_evaluated(win, rows)


# ---------------------------------------------------------------------------
# S8 — FUENTES (actualización REAL: adquisición → deduplicación → informe)
# ---------------------------------------------------------------------------
def _refresh_store() -> Any:
    """Almacén de evidencia del perfil activo (fuera del repo del usuario)."""
    from ..intelligence.refresh import default_store

    store = default_store()
    if store is None:
        raise RuntimeError("No se puede abrir el almacén local de evidencia")
    return store


def _refresh_queries(problem: str) -> list[str]:
    """Consultas de adquisición: el problema activo más términos base."""
    return [problem.strip()] if problem.strip() else ["innovation methods", "prior art search"]


class _SourceRefreshBridge(QObject):
    """All acquisition events reach QWidget consumers on the GUI thread."""

    def __init__(self, win: Any) -> None:
        super().__init__(win if isinstance(win, QObject) else None)
        self.win = win

    @Slot(object)
    def progress(self, event: dict[str, Any]) -> None:
        panel = self.win.refs.get("sourcesProgress")
        if panel is not None:
            panel.update_progress(event)

    @Slot(object)
    def done(self, report: dict[str, Any]) -> None:
        _on_sources_updated(self.win, report)
        self.deleteLater()

    @Slot(str)
    def fail(self, message: str) -> None:
        _finish_sources_controls(self.win)
        panel = self.win.refs.get("sourcesProgress")
        if panel is not None:
            panel.fail(message)
        on_operation_error(self.win, "navRed", None, message)
        self.deleteLater()


def _finish_sources_controls(win: Any) -> None:
    from .i18n import t

    win._source_refresh_running = False
    win.refs["actualizarFuentesBtn"].setEnabled(True)
    win.refs["actualizarFuentesBtn"].setText(t("shadow.actualizar"))
    for key in ("sourcesProfile", "sourcesCacheOnly"):
        widget = win.refs.get(key)
        if widget is not None:
            widget.setEnabled(True)


def on_cancel_sources(win: Any) -> None:
    """Set the flag; in-flight HTTP may finish, no new request is issued."""
    event = getattr(win, "_source_cancel_event", None)
    if event is not None:
        event.set()
    panel = win.refs.get("sourcesProgress")
    if panel is not None and panel.running:
        panel.set_cancelling()


def on_actualizar(win: Any) -> None:
    from .i18n import t

    if getattr(win, "_source_refresh_running", False):
        return
    win._source_refresh_running = True
    cancel = Event()
    win._source_cancel_event = cancel
    problem = str(win.problem or "")
    profile_widget = win.refs.get("sourcesProfile")
    profile = str(profile_widget.currentData() or "general") if profile_widget else "general"
    cache_widget = win.refs.get("sourcesCacheOnly")
    offline = bool(cache_widget is not None and cache_widget.isChecked())
    for widget in (profile_widget, cache_widget):
        if widget is not None:
            widget.setEnabled(False)
    panel = win.refs.get("sourcesProgress")
    if panel is not None:
        panel.begin()
    win.nav["navRed"].setChecked(False)
    r = win.refs
    _lock_mutators(win)
    win.nav["navRed"].set_state("running", "Adquiriendo fuentes...")
    r["actualizarFuentesBtn"].setEnabled(False)
    r["actualizarFuentesBtn"].setText(t("sources.loading"))
    bridge = _SourceRefreshBridge(win)
    win._source_refresh_bridge = bridge

    def _job() -> dict[str, Any]:
        # Adquisición REAL con deduplicación y cantidades reales (mandato §6).
        from ..intelligence.refresh import refresh_sources

        store = _refresh_store()
        try:
            return refresh_sources(
                _refresh_queries(problem),
                profile=profile,
                offline=offline,
                store=store,
                on_progress=worker.signals.progress.emit,
                cancel_event=cancel,
            )
        finally:
            store.close()

    worker = Worker(_job)
    worker.signals.progress.connect(bridge.progress)
    worker.signals.done.connect(bridge.done)
    worker.signals.fail.connect(bridge.fail)
    _start_worker(win, worker)


def _on_sources_updated(win: Any, report: dict[str, Any]) -> None:
    """Paint the real report. A cached run never refreshes the freshness stamp."""
    r = win.refs
    win.sources_report = report
    totals = report["totals"]
    status = report.get("state", "error" if totals["errores"] else "success")
    if status == "success" and report.get("network_acquisition", False):
        win.sources_updated_at = datetime.now(UTC)
    win.nav["navRed"].set_state("done" if status == "success" else "error")
    panel = r.get("sourcesProgress")
    if panel is not None:
        panel.finish(report)
    _finish_sources_controls(win)
    if status == "success" and getattr(win.errorBanner, "_operation_key", None) == "navRed":
        win.errorBanner.hide()
        win.errorBanner._operation_key = None
    _activity(
        win,
        "cyan",
        f"Fuentes: {totals['documentos']} docs · {totals['nuevos']} nuevos · "
        f"{totals['duplicados']} duplicados · {totals['errores']} errores",
    )
    if totals["documentos"] == 0 and totals["errores"] > 0:
        _activity(win, "orange", "Ninguna fuente respondió: ver errores en win.sources_report")
    refresh_sources_freshness(win)
    _restore_buttons_after_op(win)


def _source_history_status(
    report: Any, *, now: datetime,
) -> tuple[dict[str, Any], datetime | None] | None:
    """Return only the fields needed to render a verified historical status."""
    if not isinstance(report, dict) or report.get("report_persisted") is not True:
        return None
    state = report.get("state")
    network = report.get("network_acquisition")
    offline = report.get("offline")
    run_id = report.get("run_id")
    totals = report.get("totals")
    value = report.get("generated_at")
    if (
        state not in ("success", "partial", "error", "cancelled")
        or type(network) is not bool
        or type(offline) is not bool
        or (offline and network)
        or not isinstance(run_id, str)
        or re.fullmatch(r"[a-f0-9]{32}", run_id) is None
        or not isinstance(totals, dict)
        or not isinstance(value, str)
        or len(value) != 20
    ):
        return None
    sent = totals.get("network_queries")
    cached = totals.get("cached_queries")
    errors = totals.get("errores")
    if (
        any(type(count) is not int or count < 0 for count in (sent, cached, errors))
        or network != (sent > 0)
    ):
        return None
    if state == "success" and (
        errors or report.get("persisted") is not True or not (network or cached)
    ):
        return None
    try:
        stamp = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    if stamp > now:
        return None
    return {"state": state, "network_acquisition": network}, (
        stamp if state == "success" and network else None
    )


def restore_sources_freshness(win: Any) -> None:
    """Rehydrate the footer only; no queries, notifications or new timestamps."""
    from ..intelligence.storage.store import read_refresh_report_for_startup
    from ..profile_paths import profile_root

    report = read_refresh_report_for_startup(profile_root() / "intelligence.sqlite3")
    result = _source_history_status(report, now=datetime.now(UTC))
    if result is not None:
        win.sources_report, win.sources_updated_at = result
    refresh_sources_freshness(win)


def refresh_sources_freshness(win: Any) -> None:
    from .i18n import t

    seg = win.footerSegs["fsFuentes"]
    r = win.refs
    report = getattr(win, "sources_report", None)
    if report and report.get("state") in {"error", "partial", "cancelled"}:
        key = {
            "error": "sources.error",
            "partial": "sources.partial",
            "cancelled": "sources.cancelled",
        }[report["state"]]
        seg.set_value(t(key))
        seg.set_freshness("warn")
        r["staleBand"].show()
        return
    if report and report.get("state") == "success" and not report.get("network_acquisition"):
        seg.set_value(t("sources.cached"))
        seg.set_freshness("warn")
        r["staleBand"].show()
        return
    stamp = win.sources_updated_at
    elapsed = (datetime.now(stamp.tzinfo) - stamp).total_seconds() if stamp else None
    if elapsed is None or elapsed < 0:
        seg.set_value(t("shadow.sin_actualizar.plain"))
        seg.set_freshness("stale")
        r["staleBand"].show()
        return
    mins = int(elapsed // 60)
    if mins < 60:
        seg.set_value(f"Hace {mins} min")
        seg.set_freshness("ok")
        r["staleBand"].hide()
    else:
        seg.set_value(f"Hace {mins // 60} h")
        seg.set_freshness("warn")
        r["staleBand"].show()


# ---------------------------------------------------------------------------
# S9 — ERROR DE OPERACIÓN
# ---------------------------------------------------------------------------
def show_error(win: Any, op: str, msg: str) -> None:
    win.errorBannerText.setText(f"Fallo en {op}: {msg.splitlines()[0][:160]}")
    # Tag the shared widget, not the caller: Shadow also exposes it via an adapter.
    win.errorBanner._operation_key = None
    win.errorBanner.show()


def on_operation_error(win: Any, nav_key: str, stage_key: str | None, msg: str) -> None:
    first = msg.splitlines()[0][:60]
    win.nav[nav_key].set_state("error", f"Error: {first}")
    if stage_key:
        win.refs["stages"][stage_key].set_state("error")
    show_error(win, win.nav[nav_key].text() or nav_key, msg)
    win.errorBanner._operation_key = nav_key
    _activity(win, "error", f"Fallo en operación: {first}")
    _restore_buttons_after_op(win)


def _restore_buttons_after_op(win: Any) -> None:
    has_problem = bool(win.problem)
    has_packet = win.packet is not None
    _set_buttons(
        win,
        {
            "navNuevaIdea": True,
            "navGenerar": has_problem,
            "navInventar": has_problem,
            "navEvaluar": has_packet,
            "navRed": True,
            "navHistorial": True,
            "navBlackforge": True,
        },
    )


# ---------------------------------------------------------------------------
# S10 — BLACKFORGE (aplicación especializada independiente)
# ---------------------------------------------------------------------------
def on_hibrido(win: Any) -> None:
    """Ejecuta el pipeline híbrido completo: ensemble → cadena → adversarial."""
    from ..hybrid import run_hybrid

    win.nav["navSupra"].setChecked(False)
    if not win.problem:
        show_error(win, "Híbrido", "Define primero el problema base (Nueva idea).")
        return

    # Preparar packet para el pipeline híbrido.
    packet = {
        "original_query": win.problem,
        "mode": win.packet.get("mode", "criba") if win.packet else "criba",
        "central_problem": win.problem,
        "desired_outcome": win.packet.get("desired_outcome", "") if win.packet else "",
        "scope": win.packet.get("scope", "") if win.packet else "",
        "actors": win.packet.get("actors", []) if win.packet else [],
        "constraints": win.packet.get("constraints", []) if win.packet else [],
        "confirmed_facts": win.packet.get("confirmed_facts", []) if win.packet else [],
        "assumptions": win.packet.get("assumptions", []) if win.packet else [],
        "unknowns": win.packet.get("unknowns", []) if win.packet else [],
        "success_criteria": win.packet.get("success_criteria", []) if win.packet else [],
        "protected_assets": win.packet.get("protected_assets", []) if win.packet else [],
        "threat_actors": win.packet.get("threat_actors", []) if win.packet else [],
        "authorization_state": (
            win.packet.get("authorization_state", "pending") if win.packet else "pending"
        ),
        "innovation": win.packet.get("innovation", {}) if win.packet else {},
    }

    r = win.refs
    _lock_mutators(win)
    _suggest(win, None)
    win.nav["navSupra"].set_state("running", "Ejecutando pipeline híbrido...")
    r["stages"]["stageGenerar"].set_state("active", spinning=True)
    _activity(win, "cyan", "Pipeline híbrido iniciado (ensemble → cadena → adversarial)")

    worker = Worker(lambda: run_hybrid(packet, storage=win.store))
    worker.signals.done.connect(lambda result: _on_hibrido_done(win, result))
    worker.signals.fail.connect(
        lambda msg: on_operation_error(win, "navSupra", "stageGenerar", msg)
    )
    _start_worker(win, worker)


def _on_hibrido_done(win: Any, result: Any) -> None:
    """Muestra el resultado del pipeline híbrido en la GUI."""
    from ..hybrid import HybridResult

    if not isinstance(result, HybridResult):
        show_error(win, "Híbrido", "Resultado inesperado del pipeline")
        _restore_buttons_after_op(win)
        return

    r = win.refs
    win.nav["navSupra"].set_state("done")
    r["stages"]["stageGenerar"].set_state("done")
    r["connectors"][1].set_lit(True)
    r["stages"]["stageEvaluar"].set_state("done")
    r["connectors"][2].set_lit(True)
    r["stages"]["stageGuardar"].set_state("active")

    # Mostrar recomendación final.
    recommendation = result.final_recommendation or "Sin recomendación"
    confidence = result.final_confidence

    r["ideaTitle"].setText(recommendation[:120])
    summary = f"Pipeline híbrido completado. Confianza: {confidence}. "
    summary += f"Etapas: {', '.join(result.pipeline_stages_completed)}"
    if result.ensemble:
        summary += f". Acuerdos: {len(result.ensemble.strongest_agreements)}"
        summary += f". Emergentes: {len(result.ensemble.emergent_findings)}"
    r["ideaSummary"].setText(summary[:240])

    from .widgets import set_chip

    chip_kind = "eval" if confidence == "confirmed" else "exploracion"
    set_chip(r["ideaEstadoChip"], f"Híbrido: {confidence}", chip_kind)

    r["scoreGauge"].show()
    confidence_score = 0.8 if confidence == "confirmed" else 0.5
    r["scoreGauge"].set_score(confidence_score)
    r["scoreGauge"].set_percentile("Pipeline híbrido completado")

    # Actualizar métricas.
    stages_completed = len(result.pipeline_stages_completed)
    r["mOperadores"].set_value(f"{stages_completed}/3")
    r["mIdeas"].set_value(str(len(result.ensemble.candidate_solutions) if result.ensemble else 0))
    r["mBestScore"].set_value(confidence)

    _activity(
        win, "cyan", f"Pipeline híbrido completado: {recommendation[:60]} (confianza: {confidence})"
    )
    _restore_buttons_after_op(win)


def on_blackforge(win: Any) -> None:
    """Conmutación a BLACKFORGE (mandato §7): una vista activa y como máximo
    una generación activa. Con trabajo en curso NO se lanza el cambio: la
    ventana nunca se oculta dejando workers vivos (defecto 8)."""
    win.nav["navBlackforge"].setChecked(False)
    live = getattr(win, "_live_workers", [])
    if live:
        show_error(
            win,
            "BLACKFORGE",
            "El cambio de espacio está retenido porque hay trabajo en curso. "
            "Espera a que termine o solicita su cancelación.",
        )
        _activity(win, "orange", "Cambio a BLACKFORGE retenido: trabajo en curso")
        return
    win.show_blackforge_page()


def on_modelos(win: Any) -> None:
    """Open the shared local-model profile manager."""

    from ..model_config import active_model_label
    from .model_settings_dialog import open_model_settings

    win.nav["navModelos"].setChecked(False)
    if open_model_settings(win):
        win.footerSegs["fsModelo"].set_value(f"CRIBA {ENGINE_VERSION} · {active_model_label()}")
        _refresh_interpreter_selector(win)
        _activity(win, "cyan", _t("model.local.settings_saved"))


def _hermes_run_env_snapshot() -> tuple[str | None, ...]:
    """Snapshot all known request-affecting remote env; never log values."""
    return tuple(os.environ.get(key) for key in (
        "CRIBA_EXTERNAL_BASE_URL", "CRIBA_EXTERNAL_API_KEY",
        "CRIBA_EXTERNAL_PROVIDER", "CRIBA_EXTERNAL_MODEL",
        "CRIBA_CRITIC_MODEL", "CRIBA_EXTERNAL_FALLBACK_LOCAL",
        "CRIBA_EXTERNAL_TIMEOUT_S", "CRIBA_EXTERNAL_MAX_TOKENS",
        "CRIBA_EXTERNAL_REASONING_EFFORT",
        "CRIBA_EXTERNAL_CRITIQUE_MAX_TOKENS",
        "CRIBA_EXTERNAL_CRITIQUE_TEMPERATURE",
        "CRIBA_EXTERNAL_CRITIQUE_TIMEOUT_S",
        "CRIBA_EXTERNAL_CRITIQUE_REASONING_EFFORT",
        "CRIBA_EXTERNAL_SEED", "CRIBA_CONSTRAINED_DECODING",
        "CRIBA_REFINEMENT_MAX_TOKENS", "CRIBA_ACCEPTANCE_NO_RETRIES",
    ))


def _shadow_local_active_identity(
    *, snapshot: tuple[str, bytes | None, tuple[str | None, ...]] | None = None,
) -> tuple[str, str, str] | None:
    """Return active local profile identity only if runtime overrides agree."""
    from ..model_config import load_model_settings, load_model_settings_bytes

    if snapshot is None:
        settings = load_model_settings()
        override_model = os.environ.get("CRIBA_LOCAL_MODEL", "").strip()
        override_base = os.environ.get("CRIBA_LOCAL_BASE", "").strip()
    else:
        settings = load_model_settings_bytes(snapshot[1])
        _, _, base, model, _ = snapshot[2]
        override_model = (model or "").strip()
        override_base = (base or "").strip()
    profile = settings.active_profile() if settings.enabled else None
    if profile is None or not profile.model or not profile.endpoint:
        return None
    if override_model and override_model != profile.model:
        return None

    def canonical_endpoint(value: str) -> str:
        base = value.rstrip("/")
        return base[:-3] if base.endswith("/v1") else base

    if (override_base and
            canonical_endpoint(override_base) != canonical_endpoint(profile.endpoint)):
        return None
    if profile.backend == "ollama" and profile.endpoint.rstrip("/").endswith("/v1"):
        return None
    return (profile.backend, profile.model, canonical_endpoint(profile.endpoint))


def _local_run_state_snapshot() -> tuple[str, bytes | None, tuple[str | None, ...]]:
    """Bind queued local work to an unchanged shared model profile + overrides.

    This is a read-only pre-dispatch sentinel, not a cross-process transaction.
    Never include the actual bytes or environment values in logs/errors.
    """
    from ..model_config import model_config_path

    path = model_config_path()
    try:
        if path.is_symlink() and not path.is_file():
            raise ValueError("model config symlink does not resolve")
        if path.is_file():
            with path.open("rb") as handle:
                content = handle.read(1_048_577)
            if len(content) > 1_048_576:
                raise ValueError("model config exceeds snapshot limit")
        else:
            content = None
    except OSError as exc:
        raise ValueError("model config could not be read") from exc
    overrides = tuple(os.environ.get(key) for key in (
        "CRIBA_MODEL_CONFIG", "LOCALAPPDATA",
        "CRIBA_LOCAL_BASE", "CRIBA_LOCAL_MODEL",
        "CRIBA_CONSTRAINED_DECODING",
    ))
    return (str(path), content, overrides)


def _hermes_proxy_base_ok() -> bool:
    """Never route Hermes elsewhere or forward an unrelated external API key."""
    configured = os.environ.get(
        "CRIBA_EXTERNAL_BASE_URL", "http://127.0.0.1:8645/v1"
    ).strip().rstrip("/")
    return (
        configured in {
            "http://127.0.0.1:8645/v1", "http://localhost:8645/v1"
        }
        and not os.environ.get("CRIBA_EXTERNAL_API_KEY")
        and os.environ.get(
            "CRIBA_EXTERNAL_PROVIDER", "nous_oauth_subscription_proxy"
        ) == "nous_oauth_subscription_proxy"
        and os.environ.get(
            "CRIBA_EXTERNAL_FALLBACK_LOCAL", "false"
        ).strip().lower() != "true"
    )


def _refresh_interpreter_selector(win: Any) -> None:
    """Only reflect a configured local profile; never inject cloud defaults."""
    from ..interprete.seleccion import BACKEND_LOCAL
    from ..model_config import active_model_label, load_model_settings

    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return
    for i in range(selector.count()):
        if selector.itemData(i) == BACKEND_LOCAL:
            settings = load_model_settings()
            label = (
                active_model_label(settings)
                if settings.enabled and settings.active_profile() is not None
                else "GGUF local · configurar perfil"
            )
            selector.setItemText(i, label)
            selector.setItemData(
                i, _t("shadow.interpreter.local"), Qt.ItemDataRole.ToolTipRole
            )
            break
    cards = getattr(win, "topcards", None)
    # Saving a local profile cannot change a different source's status: a
    # read-only catalog entry, a pending catalog request or a failed Hermes
    # probe must not look like an interpreter that can generate.
    if cards is not None and selector.currentData() == BACKEND_LOCAL:
        cards.interpreter_status.setText(
            _t("model.local.configured").format(model=selector.currentText())
            if settings.enabled and settings.active_profile() is not None
            else _t("model.local.not_configured")
        )
    refresh = getattr(win, "refresh_model_state", None)
    if callable(refresh):
        refresh()


def _interpreter_catalog_rows(win: Any) -> list[tuple[int, str, str]]:
    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return []
    provenance = Qt.ItemDataRole.UserRole + 1
    return [
        (i, selector.itemText(i), str(selector.itemData(i, Qt.ItemDataRole.ToolTipRole) or ""))
        for i in range(selector.count())
        if selector.itemData(i, provenance) in {"hermes", "opencode", "openrouter", "ollama"}
    ]


def on_search_interpreter_catalog(win: Any) -> None:
    selector = getattr(win, "interpreter_selector", None)
    if selector is None or not selector.isEnabled():
        return
    rows = _interpreter_catalog_rows(win)
    if not rows:
        return
    from .catalog_picker import pick_catalog_row

    generation = getattr(win, "_model_source_generation", 0)
    identity = {i: (selector.itemData(i), text, tooltip) for i, text, tooltip in rows}
    index = pick_catalog_row(win, rows)
    # A provider reply or window change while the dialog is open cannot
    # redirect a clicked name to a different model at the same row number.
    try:
        if index is None or index not in identity or not selector.isEnabled():
            return
        if generation != getattr(win, "_model_source_generation", 0):
            return
        if identity[index] != (
            selector.itemData(index), selector.itemText(index),
            str(selector.itemData(index, Qt.ItemDataRole.ToolTipRole) or ""),
        ):
            return
        selector.setCurrentIndex(index)
    except RuntimeError:
        return


def _catalog_source_key(source: str, zero_only: bool) -> str:
    return f"source:{source}{'-free' if zero_only and source != 'openrouter' else ''}"


def _show_source_help(win: Any, source: str, reason: str, zero_only: bool) -> None:
    from .model_source_help import open_source_help

    generation = getattr(win, "_model_source_generation", 0)

    def choose(key: str) -> None:
        if generation != getattr(win, "_model_source_generation", 0):
            return
        selector = win.interpreter_selector
        if not selector.isEnabled():
            return
        index = selector.findData(key)
        if index >= 0:
            selector.setCurrentIndex(index)

    key = _catalog_source_key(source, zero_only)

    def retry() -> None:
        choose(key)

    def full() -> None:
        choose(f"source:{source}")

    open_source_help(
        win, source, reason, retry,
        full if reason == "free" and source in {"hermes", "opencode"} else None,
    )


def _on_source_catalog(win: Any, source: str, catalog: Any, *, zero_only: bool = False) -> None:
    """Install read-only catalog entries; selection still requires an explicit click."""
    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return
    try:
        key = _catalog_source_key(source, zero_only)
        if selector.currentData() != key:
            return  # stale worker result for a different user selection
    except RuntimeError:
        return  # Qt widget was destroyed while GET was running.
    provenance_role = Qt.ItemDataRole.UserRole + 1
    previous_blocked = selector.blockSignals(True)
    try:
        for i in range(selector.count() - 1, -1, -1):
            if selector.itemData(i, provenance_role) == source:
                selector.removeItem(i)
        entries = [e for e in catalog.models if not zero_only or e.zero_price_reported]
        for entry in entries:
            tooltip = ""
            if source == "hermes":
                label = f"{entry.model_id}{' · 0/0' if entry.zero_price_reported else ''}"
                price = "0/0 según catálogo" if entry.zero_price_reported else "precio no verificado"
                tooltip = f"{entry.model_id} · {price} · cuenta y cuota no verificadas"
                data = ("openai_compatible", entry.model_id)
            elif source == "ollama":
                label = f"Ollama · {entry.model_id}"
                data = ("ollama_catalog", entry.model_id)
            elif source == "openrouter":
                label = f"OpenRouter · {entry.model_id} · 0/0"
                data = ("openrouter_catalog", entry.model_id)
                tooltip = f"{entry.model_id}\n{_t('model.help.note.openrouter')}"
            else:
                status = "conectado según catálogo" if entry.connected_reported else "sin conexión indicada"
                exact = f"{entry.provider}/{entry.model_id}"
                mark = " · 0/0" if entry.zero_price_reported else ""
                label = f"OpenCode · {exact}{mark} · {status}"
                data = ("opencode_catalog", exact)
                tooltip = f"{exact}\n{_t('model.help.note.opencode')}"
            selector.addItem(label, data)
            pos = selector.count() - 1
            selector.setItemData(pos, source, provenance_role)
            if zero_only:
                selector.setItemData(pos, True, Qt.ItemDataRole.UserRole + 3)
            selector.setItemData(pos, tooltip or label, Qt.ItemDataRole.ToolTipRole)
        selector.setCurrentIndex(0)
    finally:
        selector.blockSignals(previous_blocked)
    cards = getattr(win, "topcards", None)
    if cards is not None:
        if zero_only and source == "hermes":
            message = (
                f"Hermes: {len(entries)} con tarifa 0/0 publicada. Abre el selector y elige uno. "
                "Tu plan y cuota no se han comprobado."
                if entries else
                "Hermes no anuncia modelos en el filtro 0/0. No se muestran alternativas "
                "automáticamente; puedes consultar el catálogo completo aparte."
            )
        elif zero_only:
            provider = "OpenCode" if source == "opencode" else "OpenRouter"
            message = _t("model.free.result").format(provider=provider, count=len(entries))
        else:
            message = (
                f"{source}: {len(entries)} modelos del catálogo · "
                f"{catalog.note} Abre el selector para verlos. No se ha enviado ningún prompt."
            )
        cards.interpreter_status.setText(message)
    refresh = getattr(win, "refresh_model_state", None)
    if callable(refresh):
        refresh()
    if not entries:
        _show_source_help(win, source, "free" if zero_only else "empty", zero_only)


def _on_source_catalog_error(win: Any, source: str, error: str, *, zero_only: bool = False) -> None:
    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return
    try:
        key = _catalog_source_key(source, zero_only)
        if selector.currentData() != key:
            return
        discarded = [(i, selector.itemData(i, Qt.ItemDataRole.UserRole + 1))
                     for i in range(selector.count() - 1, -1, -1)]
        previous_blocked = selector.blockSignals(True)
        try:
            selector.setCurrentIndex(0)
            for i, origin in discarded:
                if origin == source:
                    selector.removeItem(i)
        finally:
            selector.blockSignals(previous_blocked)
    except RuntimeError:
        return  # window closed before the worker finished
    # Only stable status markers leave the worker; no raw traceback in the dialog.
    status = error.partition(":")[0]
    reason, message = {
        "CATALOG_HTTP_401": ("auth", "El catálogo pidió autenticación."),
        "CATALOG_HTTP_403": ("auth", "El catálogo pidió autorización."),
        "CATALOG_HTTP_429": ("rate", "El proveedor limitó la consulta."),
        "CATALOG_OFFLINE": ("offline", "La consulta web está desactivada."),
    }.get(status, ("unavailable", "No se pudo consultar el catálogo local."))
    if status in {"CATALOG_HTTP_404", "CATALOG_HTTP_405", "CATALOG_HTTP_410"}:
        reason, message = "route", "No se encontró la ruta de catálogo."
    cards = getattr(win, "topcards", None)
    if cards is not None:
        cards.interpreter_status.setText(f"{source}: {message} No se envió ningún prompt.")
    refresh = getattr(win, "refresh_model_state", None)
    if callable(refresh):
        refresh()
    _show_source_help(win, source, reason, zero_only)


def _editable_model_settings_bytes(raw_bytes: bytes | None) -> bool:
    """Before a shared-config WRITE, reject malformed or ambiguous old state.

    The normal model loader is intentionally tolerant for reads. Reusing that
    normalized value as the basis of a write can destroy unknown/legacy data.
    """
    if raw_bytes is None:  # first creation; load_model_settings has safe defaults
        return True

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for key, value in pairs:
            if key in data:
                raise ValueError("duplicate model configuration JSON key")
            data[key] = value
        return data

    def reject_constant(_value: str) -> Any:
        raise ValueError("invalid model configuration JSON number")

    try:
        raw = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=unique,
                         parse_constant=reject_constant)
        if not isinstance(raw, dict):
            return False
        if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
            return False
        if type(raw.get("enabled")) is not bool:
            return False
        profiles = raw.get("profiles")
        active_id = raw.get("active_profile_id")
        if (not isinstance(profiles, list) or not profiles or
                not isinstance(active_id, str) or not active_id):
            return False
        ids = [p.get("id") if isinstance(p, dict) else None for p in profiles]
        if (any(not isinstance(ident, str) or not ident.strip()
                for ident in ids) or len(set(ids)) != len(ids)
                or active_id not in ids):
            return False
        # A tolerant reader may normalize a malformed/legacy field on load.
        # Never serialize that normalized value as if the old bytes were valid.
        from dataclasses import asdict
        from ..model_config import ModelProfile

        if set(raw) != {
            "schema_version", "enabled", "active_profile_id", "profiles"
        }:
            return False
        required = set(ModelProfile.__dataclass_fields__)
        for profile in profiles:
            if not isinstance(profile, dict) or set(profile) != required:
                return False
            normalized = asdict(ModelProfile.from_dict(profile))
            # Dict equality regards 8192 and 8192.0 (also 1 and True) as
            # equal. Compare canonical JSON to retain exact numeric types.
            if json.dumps(normalized, sort_keys=True, allow_nan=False) != (
                json.dumps(profile, sort_keys=True, allow_nan=False)
            ):
                return False
    except (ValueError, UnicodeError, RecursionError, TypeError):
        return False
    return True


def _bounded_shared_model_bytes(path: Any) -> bytes | None:
    """Read a shared models.json snapshot; never follow links or unbounded files."""
    if path.is_symlink():
        raise ValueError("shared model config is a symlink")
    try:
        with path.open("rb") as stream:
            raw = stream.read(1_048_577)
    except FileNotFoundError:
        if path.is_symlink():
            raise ValueError("shared model config is a dangling symlink")
        return None
    if len(raw) > 1_048_576:
        raise ValueError("shared model config exceeds 1 MiB")
    return raw


def _activate_ollama_choice(win: Any, model_id: str) -> bool:
    """Explicit user selection writes a new local profile, never provider secrets."""
    from ..model_config import (
        ModelProfile, load_model_settings_bytes, model_config_path,
        save_model_settings,
    )

    # Snapshot the shared file before a Qt modal nested event loop. A changed
    # file or another chosen model must invalidate the consent before save.
    config_path = model_config_path()
    try:
        before_bytes = _bounded_shared_model_bytes(config_path)
    except (OSError, ValueError):
        return False
    if not _editable_model_settings_bytes(before_bytes):
        return False
    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return False
    try:
        selection = (selector.currentIndex(), selector.currentData())
    except RuntimeError:
        return False
    if selection[1] != ("ollama_catalog", model_id):
        return False
    # Parse exactly the bytes authorized before the Qt consent dialog.
    # Reopening even the SAME path can load newer bytes than the snapshot.
    settings = load_model_settings_bytes(before_bytes)
    existing = next(
        (p for p in settings.profiles
         if p.backend == "ollama" and p.endpoint.rstrip("/") ==
         "http://127.0.0.1:11434" and p.model == model_id),
        None,
    )
    profile = existing or ModelProfile(
        name=f"Ollama · {model_id}",
        backend="ollama",
        endpoint="http://127.0.0.1:11434",
        model=model_id,
        auto_start=False,
    )
    # This settings file is ALSO consumed by CRIBA generation and BLACKFORGE.
    # Choosing a catalog item must not silently activate a global model.
    if not settings.enabled or settings.active_profile_id != profile.id:
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            win, "Ollama · activar perfil compartido",
            f"Activar {model_id} actualizará el perfil compartido para CRIBA "
            "y BLACKFORGE. El banco de intérprete seguirá pendiente. "
            "¿Confirmas el cambio?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
    try:
        current_selection = (selector.currentIndex(), selector.currentData())
        current_path = model_config_path()
        if current_path != config_path or config_path.is_symlink():
            return False
        current_bytes = _bounded_shared_model_bytes(config_path)
    except (OSError, ValueError, RuntimeError):
        return False
    if current_selection != selection or current_bytes != before_bytes:
        # Does not claim an atomic cross-process transaction; never knowingly
        # replace settings edited while the consent dialog was displayed.
        return False
    if existing is None:
        settings.profiles.append(profile)
    settings.enabled = True
    settings.active_profile_id = profile.id
    try:
        # Do not re-resolve the environment-controlled path after consent.
        # Otherwise A's verified state can overwrite unreviewed file B.
        save_model_settings(settings, config_path, expected_bytes=before_bytes)
    except OSError:
        return False
    return True


def _queue_source_catalog(win: Any, source: str, generation: int, zero_only: bool) -> None:
    """One GET job per source; replay only the last still-relevant intent."""
    from ..interpreter_sources import discover_models

    jobs = getattr(win, "_catalog_jobs", None)
    if jobs is None:
        win._catalog_jobs = jobs = {}
    if source in jobs:
        jobs[source]["pending"] = (generation, zero_only)
        return
    job: dict[str, Any] = {"pending": None}
    jobs[source] = job

    def complete(ok: bool, result: Any) -> None:
        jobs.pop(source)
        current = getattr(win, "_model_source_generation", -1)
        pending = job["pending"]
        if pending is not None and pending[0] == current:
            _queue_source_catalog(win, source, *pending)
            return
        if current == generation:
            callback = _on_source_catalog if ok else _on_source_catalog_error
            callback(win, source, result, zero_only=zero_only)

    worker = Worker(lambda: discover_models(source))
    _connect_view_result(
        win, worker, lambda: jobs.get(source) is job,
        lambda catalog: complete(True, catalog), lambda error: complete(False, error),
    )
    try:
        _start_worker(win, worker)
    except RuntimeError:
        complete(False, "El catálogo no pudo iniciarse.")


def invalidate_model_catalog(win: Any) -> None:
    """Closing the window ignores in-flight replies without claiming to abort them."""
    from .model_source_help import close_source_help

    close_source_help(win)
    win._model_source_generation = getattr(win, "_model_source_generation", 0) + 1
    jobs = getattr(win, "_catalog_jobs", None)
    if jobs is not None:
        jobs.clear()


def _on_interpreter_changed(win: Any, index: int) -> None:
    """Switch source/catalog without copying credentials or auto-running a model."""
    from .model_source_help import close_source_help

    close_source_help(win)
    selector = getattr(win, "interpreter_selector", None)
    if selector is None:
        return
    data = selector.itemData(index)
    cards = getattr(win, "topcards", None)
    refresh = getattr(win, "refresh_model_state", None)

    def refresh_labels() -> None:
        if callable(refresh):
            refresh()

    # A -> B -> A must not accept the first A's late catalog as the new A.
    generation = int(getattr(win, "_model_source_generation", 0)) + 1
    win._model_source_generation = generation
    if isinstance(data, str) and data.startswith("source:"):
        source = data.split(":", 1)[1]
        zero_only = source in {"hermes-free", "opencode-free", "openrouter"}
        source = source.removesuffix("-free")
        # Hide older entries immediately, including while a new GET is pending.
        blocked = selector.blockSignals(True)
        try:
            for i in range(selector.count() - 1, -1, -1):
                if selector.itemData(i, Qt.ItemDataRole.UserRole + 1) == source:
                    selector.removeItem(i)
        finally:
            selector.blockSignals(blocked)
        if cards is not None:
            cards.interpreter_status.setText(
                (_t("model.openrouter.loading") if source == "openrouter"
                 else f"{source} · consultando catálogo local (solo GET, sin inferencia)…")
            )
        _queue_source_catalog(win, source, generation, zero_only)
        refresh_labels()
        return
    if isinstance(data, (tuple, list)) and len(data) == 2:
        backend, model = data
        if backend in {"opencode_catalog", "openrouter_catalog"}:
            if cards is not None:
                provider = "OpenCode" if backend == "opencode_catalog" else "OpenRouter"
                cards.interpreter_status.setText(
                    _t("model.catalog.not_executable").format(provider=provider, model=model)
                )
            refresh_labels()
            return
        if backend == "ollama_catalog":
            if not _activate_ollama_choice(win, str(model)):
                if cards is not None:
                    cards.interpreter_status.setText(
                        "Ollama: activación cancelada o no guardada. No se activó."
                    )
                refresh_labels()
                return
            selector.setItemData(index, "local_llama")
            selector.setItemData(
                index, ("ollama", str(model)), Qt.ItemDataRole.UserRole + 2
            )
            selector.setItemText(index, f"Ollama · {model} · banco pendiente")
        if backend == "openai_compatible" and not _hermes_proxy_base_ok():
            if cards is not None:
                cards.interpreter_status.setText(
                    "Hermes: comprueba endpoint local, CRIBA_EXTERNAL_API_KEY vacío "
                    "y CRIBA_EXTERNAL_PROVIDER correcto. No se envió un prompt."
                )
            return
    label = selector.currentText() if data is not None else "Cargar modelo"
    _activity(win, "cyan", f"Intérprete seleccionado para el siguiente run: {label}")
    if cards is not None:
        cards.interpreter_status.setText(
            _t("shadow.interpreter.status")
            if data is None else
            f"Seleccionado · {label} · disponibilidad al generar; no acreditado"
        )
    refresh_labels()


# ---------------------------------------------------------------------------
# ranking helpers
# ---------------------------------------------------------------------------
def on_tab_changed(win: Any, index: int) -> None:
    modes = ["", "top", "eval", "exploracion"]
    win.refs["rankingProxy"].set_mode(modes[index] if index < len(modes) else "")


def on_ver_todas(win: Any) -> None:
    win.refs["rankingTabs"].setCurrentIndex(0)
    win.refs["rankingProxy"].set_mode("")


# ---------------------------------------------------------------------------
# DESARROLLAR CON SUPRA (paridad con `inventar --dossier`)
# ---------------------------------------------------------------------------
def _supra_lookup_read(lookup: Any) -> dict[str, Any]:
    """Serialize the canonical GET response without collapsing state channels."""
    receipt = getattr(getattr(lookup, "posture", None), "criba_dossier_receipt", None)
    reason = "UNKNOWN"
    reason_kind = "UNKNOWN"
    if lookup.stage == "BLOCKED":
        checkpoints = getattr(lookup.posture, "checkpoints", [])
        if isinstance(checkpoints, list):
            for checkpoint in reversed(checkpoints):
                if isinstance(checkpoint, dict) and checkpoint.get("stage") == "BLOCKED":
                    declared = checkpoint.get("evidence_summary")
                    if isinstance(declared, str) and declared.strip():
                        reason = declared
                        if (checkpoint.get("actor") == "system:completion_gate"
                                and "verification must be PASS" in reason):
                            reason_kind = "VERIFICATION_GATE"
                        else:
                            reason_kind = "DECLARED_BLOCK"
                    break
    return {
        "block_reason": reason,
        "block_reason_kind": reason_kind,
        "status": lookup.status,
        "status_scope": lookup.status_scope,
        "completion_status": lookup.completion_status,
        "workflow_status": lookup.workflow_status,
        "verification_status": lookup.verification_status,
        "scientific_status": lookup.scientific_status,
        "secure_sandbox_status": lookup.secure_sandbox_status,
        "criba_planning_receipt_status": lookup.criba_planning_receipt_status,
        "criba_mechanism_execution_status": lookup.criba_mechanism_execution_status,
        "status_source": lookup.status_source,
        "persisted_artifact_status": lookup.persisted_artifact_status,
        "persisted_artifact_error_kind": lookup.persisted_artifact_error_kind,
        "stage": lookup.stage,
        "receipt": receipt.model_dump() if receipt else None,
    }


def _execute_supra_dossiers(
    dossiers: list[dict[str, Any]],
    client: Any | None = None,
    *,
    batch_id: str | None = None,
    expected_endpoint: str | None = None,
) -> dict[str, Any]:
    """Execute prepared dossiers through the single canonical SupraClient."""
    from ..dossier_workflow import DossierWorkflow as _DossierWorkflow
    _workflow_runs: list[dict[str, Any]] = []
    def _workflow_submit_batch(_workflow_client: Any, **kwargs: Any) -> Any:
        outcome = _DossierWorkflow(client=_workflow_client).submit(
            **kwargs, batch_dispatch_id=batch_id,
            expected_endpoint=expected_endpoint,
        )
        _workflow_runs.append(outcome.report(_supra_lookup_read))
        return outcome.post
    from ..integrations import SupraClient, objective_from_dossier

    owned = client is None
    supra = client or SupraClient()
    try:
        if (expected_endpoint is not None
                and supra.config.endpoint.rstrip("/") != expected_endpoint):
            raise ValueError("SUPRA endpoint changed after journal reservation")
        if batch_id is not None:
            # A single durable reservation can outlive a crash and be
            # accidentally submitted by two workers. Before ANY health/POST
            # transport, fsync one dispatch claim bound to the original
            # PREPARED payload. A second worker must stop here.
            if expected_endpoint is None:
                raise ValueError("reserved SUPRA worker requires original endpoint")
            from ..dossier_batch import reclamar_inicio_envio_remoto

            dossiers = reclamar_inicio_envio_remoto(
                batch_id, dossiers, endpoint=expected_endpoint,
            )
        health = supra.health()
        runs: list[dict[str, Any]] = []
        for dossier in dossiers:
            # The health request is real I/O and yields to other threads.
            # Endpoint drift after the worker claim must abort BEFORE POST,
            # not merely fail when trying to record its eventual GET result.
            if (expected_endpoint is not None
                    and supra.config.endpoint.rstrip("/") != expected_endpoint):
                raise ValueError("SUPRA endpoint changed before POST")
            result = _workflow_submit_batch(
                supra,
                objective=objective_from_dossier(dossier),
                domain="criba_blackforge",
                allow_disruptive=True,
                dossier=dossier,
            )
            # GET is mandatory: POST success alone does not prove durable
            # readback, and is not what a reopened Shadow instance consumes.
            if batch_id is not None:
                from ..dossier_batch_recovery import get_project_for_readback

                lookup = get_project_for_readback(supra, result.project_id)
            else:
                lookup = supra.get_project(result.project_id)
            if batch_id is not None:
                # Commit each verifiably persisted GET receipt BEFORE the
                # next POST. If POST N+1 fails, receipt N survives restart,
                # but the whole batch remains UNKNOWN. Never fabricate
                # receipts from a successful POST response alone.
                if (expected_endpoint is None
                        or supra.config.endpoint.rstrip("/") != expected_endpoint):
                    raise ValueError("SUPRA endpoint changed before partial GET receipt")
                from ..dossier_batch import registrar_readback_parcial
                from ..dossier_batch_recovery import _readback

                audited = _readback(dossier, lookup)
                if audited is None:
                    raise ValueError(
                        "SUPRA persisted GET does not bind original planning dossier"
                    )
                if not registrar_readback_parcial(
                    batch_id, audited, endpoint=expected_endpoint,
                ):
                    # Could be a previously recorded partial/full receipt by
                    # another worker. Never treat it as a new POST authority.
                    raise ValueError(
                        "SUPRA partial receipt already recorded; "
                        "worker cannot continue uncertain POST sequence"
                    )
            runs.append(
                {
                    "dossier_id": dossier["dossier_id"],
                    "project_id": result.project_id,
                    "status": result.status,
                    "completion_status": result.completion_status,
                    "workflow_status": result.workflow_status,
                    "verification_status": result.verification_status,
                    "secure_sandbox_status": result.secure_sandbox_status,
                    "scientific_status": result.scientific_status,
                    "criba_mechanism_execution_status": (result.criba_mechanism_execution_status),
                    "stage": result.stage,
                    "read": _supra_lookup_read(lookup),
                }
            )
        if batch_id is not None:
            from ..dossier_batch import marcar_readback_observado
            marcar_readback_observado(batch_id, runs,
                                       endpoint=supra.config.endpoint)
        return {
            "workflow_batch_schema": "criba-dossier-workflow/batch-1",
            "batch_id": batch_id,
            "journal_recorded": batch_id is not None,
            "confirmed_runs": _workflow_runs,
            "endpoint": supra.config.endpoint,
            "health": health.model_dump(),
            "dossiers": dossiers,
            "runs": runs,
        }
    finally:
        if owned:
            supra.close()


def _supra_callback_is_current(
    win: Any,
    *,
    expected_sheet: dict[str, Any] | None = None,
    submission_token: object | None = None,
    expected_run_id: str | None = None,
) -> bool:
    """Only the current run and current submission may update Shadow."""
    sheet = getattr(win, "invent_sheet", None)
    if expected_sheet is not None and sheet is not expected_sheet:
        return False
    if submission_token is not None and (
        getattr(win, "_supra_submission_token", None) is not submission_token
    ):
        return False
    if expected_run_id is not None and (
        not isinstance(sheet, dict) or sheet.get("run_id") != expected_run_id
    ):
        return False
    return True


def _on_supra_dossiers_done(
    win: Any,
    report: dict[str, Any],
    *,
    expected_sheet: dict[str, Any] | None = None,
    submission_token: object | None = None,
    expected_run_id: str | None = None,
) -> None:
    if not _supra_callback_is_current(
        win, expected_sheet=expected_sheet,
        submission_token=submission_token, expected_run_id=expected_run_id,
    ):
        return
    sheet = getattr(win, "invent_sheet", None)
    if sheet is None:
        return
    if submission_token is not None:
        # A second done/fail signal must not reapply a completed operation.
        win._supra_submission_token = None
    if not isinstance(report, dict):
        report = {}
    from .supra_batch_status import submitted_batch_receipt_valid

    runs = report.get("runs")
    journal_confirmed = submitted_batch_receipt_valid(
        report, sheet.get("dossiers"), sheet.get("dossier_batch_id"),
    )
    if not journal_confirmed:
        # Worker completion or a POST alone is not a fsynced GET receipt.
        sheet["dossier_recovery_view_state"] = "UNKNOWN"
        known_runs = runs if isinstance(runs, list) else []
        not_executed = sum(
            1 for item in known_runs if isinstance(item, dict)
            and item.get("criba_mechanism_execution_status") == "NOT_EXECUTED"
        )
        win.refs["ideaSummary"].setText(
            "SUPRA respondió, pero journal SIN RECIBO verificable · "
            f"mecanismo CRIBA NO EJECUTADO: {not_executed}/{len(known_runs)} · "
            "evidencia científica NO VALIDADA"
        )
        set_chip(win.refs["ideaEstadoChip"], "SUPRA · journal sin recibo", "exploracion")
        _activity(win, "amber", "SUPRA: callback sin confirmación de journal; no promover.")
        return
    sheet["dossier_remote_state"] = "READBACK_OBSERVED"
    sheet["dossier_recovery_view_state"] = "FRESH_JOURNALED"
    sheet["dossier_fresh_get_status"] = "VERIFIED_FROM_ARTIFACT"
    sheet["supra_runs"] = runs
    readbacks = sum(1 for item in runs if isinstance(item.get("read"), dict))
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        dossiers = report.get("dossiers", [])
        if dossiers:
            candidates.dossier_output.setPlainText(
                json.dumps(dossiers, ensure_ascii=False, indent=2)
            )
        candidates.supra_output.setPlainText(
            json.dumps(report, ensure_ascii=False, indent=2, default=str)
        )
        select_supra_tab(candidates)
    completed = sum(1 for item in runs if item.get("completion_status") == "COMPLETED")
    blocked = sum(1 for item in runs if item.get("completion_status") == "BLOCKED")
    sandbox_blocked = sum(
        1
        for item in runs
        if item.get("completion_status") == "BLOCKED"
        and item.get("secure_sandbox_status") != "ISOLATED_BOUND_PASS"
    )
    criba_not_executed = sum(
        1 for item in runs if item.get("criba_mechanism_execution_status") == "NOT_EXECUTED"
    )
    r = win.refs
    sandbox_note = f" · {sandbox_blocked} sin aislamiento acreditado" if sandbox_blocked else ""
    r["ideaSummary"].setText(
        f"SUPRA workflow: {completed} completado(s) · {blocked} bloqueado(s)"
        f"{sandbox_note} · recibo GET/journal: {readbacks}/{len(runs)} · "
        f"mecanismo CRIBA NO EJECUTADO: {criba_not_executed}/{len(runs)} · "
        "evidencia científica NO VALIDADA"
    )
    chip = "SUPRA · recibo de planificación GET registrado"
    set_chip(r["ideaEstadoChip"], chip, "exploracion")
    _activity(
        win,
        "cyan",
        f"SUPRA workflow real: {completed} completado(s), {blocked} bloqueado(s), "
        f"{sandbox_blocked} sin sandbox aislado; mecanismo CRIBA NOT_EXECUTED "
        f"en {criba_not_executed}/{len(runs)}. Verification, sandbox, completion "
        "y ejecución del mecanismo conservan estados separados.",
    )


def _on_supra_dossiers_failed(
    win: Any,
    message: str,
    *,
    expected_sheet: dict[str, Any] | None = None,
    submission_token: object | None = None,
    expected_run_id: str | None = None,
) -> None:
    if not _supra_callback_is_current(
        win, expected_sheet=expected_sheet,
        submission_token=submission_token, expected_run_id=expected_run_id,
    ):
        return
    if submission_token is not None:
        win._supra_submission_token = None
    r = win.refs
    r["ideaSummary"].setText("Dossier SUPRA conservado localmente · ejecución remota NO CONFIRMADA")
    set_chip(r["ideaEstadoChip"], "SUPRA pendiente", "exploracion")
    _activity(win, "amber", "SUPRA remoto no confirmado; dossier local preservado.")
    show_error(win, "SUPRA", message)


def _reconciliar_lote_supra_get(
    batch_id: str, run_id: str, query: str,
) -> dict[str, Any]:
    """Explicit GET-only reconciliation of the *active* batch, never POST.

    Unlike 'recover latest SUPRA', this uses the bound local batch_id and the
    journal origin, not LIST ordering or an unrelated latest remote project.
    """
    from ..dossier_batch_recovery import (
        inspeccionar_lote_parcial_por_get, reconciliar_lote_por_get,
    )
    from ..integrations import SupraClient

    with SupraClient() as client:
        result = reconciliar_lote_por_get(
            batch_id, client, expected_run_id=run_id, expected_problem=query,
        )
        if result.get("status") == "UNKNOWN" and result.get("reason") in (
            "GET_FAILED", "READBACK_NOT_DURABLY_BOUND",
            "JOURNAL_COMMIT_UNCONFIRMED",
        ):
            # Every retry is GET-only, from original PREPARED IDs; partial
            # journal receipts never confirm the entire batch.
            result["partial_diagnostics"] = inspeccionar_lote_parcial_por_get(
                batch_id, client, registrar=True,
                expected_run_id=run_id, expected_problem=query,
            )
        return result


def _supra_batch_get_current(
    win: Any, token: object, sheet: dict[str, Any], batch_id: str,
    run_id: Any, problem: Any, query: Any,
) -> bool:
    return (
        getattr(win, "_supra_batch_recovery_token", None) is token
        and getattr(win, "invent_sheet", None) is sheet
        and sheet.get("run_id") == run_id
        and sheet.get("dossier_batch_id") == batch_id
        and sheet.get("query") == query
        and getattr(win, "problem", None) == problem
    )


def _on_supra_batch_get_done(
    win: Any, result: Any, *, token: object, sheet: dict[str, Any],
    batch_id: str, run_id: Any, problem: Any, query: Any,
) -> None:
    if getattr(win, "_supra_batch_recovery_token", None) is not token:
        return
    if not _supra_batch_get_current(win, token, sheet, batch_id, run_id, problem, query):
        # A stale response frees its own token but cannot alter newer UI.
        win._supra_batch_recovery_token = None
        return
    win._supra_batch_recovery_token = None
    from .supra_batch_status import present_batch_recovery

    # A response for another batch has no presentation authority here.
    if not isinstance(result, dict) or result.get("batch_id") != batch_id:
        result = {"status": "UNKNOWN"}
    view = present_batch_recovery(result)
    sheet["dossier_recovery_view_state"] = view["state"]
    sheet["dossier_fresh_get_status"] = view["fresh_get_status"]
    from .supra_batch_status import present_partial_diagnostics

    partial_summary = present_partial_diagnostics(
        result.get("partial_diagnostics"),
        batch_id=batch_id, dossier_ids=sheet.get("dossiers"),
    )
    sheet["dossier_partial_diagnostics"] = (
        result.get("partial_diagnostics") if partial_summary else None
    )
    if view["state"] in ("FRESH_JOURNALED", "HISTORICAL_ONLY"):
        sheet["dossier_remote_state"] = "READBACK_OBSERVED"
    win._dossier_workflow_report = None
    summary = view["summary"]
    if view["state"] == "UNKNOWN" and partial_summary:
        summary += " · " + partial_summary
    win.refs["ideaSummary"].setText(summary)
    set_chip(win.refs["ideaEstadoChip"], view["chip"], "exploracion")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText(view["chip"])
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.supra_output.setPlainText(
            json.dumps(result, ensure_ascii=False, indent=2, default=str)
        )
        select_supra_tab(candidates)
    _activity(win, "cyan" if view["state"] == "FRESH_JOURNALED" else "amber",
              "SUPRA lote GET-only: " + view["state"] +
              ". Recibo de planificación, no validación ni ejecución del mecanismo.")


def _on_supra_batch_get_failed(
    win: Any, message: str, *, token: object, sheet: dict[str, Any],
    batch_id: str, run_id: Any, problem: Any, query: Any,
) -> None:
    if getattr(win, "_supra_batch_recovery_token", None) is not token:
        return
    if not _supra_batch_get_current(win, token, sheet, batch_id, run_id, problem, query):
        # A stale response frees its own token but cannot alter newer UI.
        win._supra_batch_recovery_token = None
        return
    win._supra_batch_recovery_token = None
    from .supra_batch_status import present_batch_recovery

    view = present_batch_recovery(None)
    sheet["dossier_recovery_view_state"] = view["state"]
    sheet["dossier_fresh_get_status"] = "GET_FAILED"
    sheet["dossier_partial_diagnostics"] = None
    win._dossier_workflow_report = None
    win.refs["ideaSummary"].setText(view["summary"])
    set_chip(win.refs["ideaEstadoChip"], view["chip"], "exploracion")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText(view["chip"])
    _activity(win, "amber", "SUPRA lote GET-only falló: sin nueva confirmación remota.")
    show_error(win, "Recuperación de lote SUPRA", message)


def _start_supra_batch_get(
    win: Any, sheet: dict[str, Any], batch_id: str,
) -> None:
    """A second click on a pending batch performs only a bound GET reconciliation."""
    if (
        getattr(win, "_supra_batch_recovery_token", None) is not None
        and getattr(win, "_supra_batch_recovery_sheet", None) is sheet
        and getattr(win, "_supra_batch_recovery_id", None) == batch_id
        and getattr(win, "_supra_batch_recovery_run_id", None) == sheet.get("run_id")
        and getattr(win, "_supra_batch_recovery_problem", None)
        == getattr(win, "problem", None)
        and getattr(win, "_supra_batch_recovery_query", None) == sheet.get("query")
    ):
        return
    token = object()
    win._supra_restore_token = None
    win._supra_batch_recovery_token = token
    win._supra_batch_recovery_sheet = sheet
    win._supra_batch_recovery_id = batch_id
    run_id = sheet.get("run_id")
    problem = getattr(win, "problem", None)
    query = sheet.get("query")
    win._supra_batch_recovery_run_id = run_id
    win._supra_batch_recovery_problem = problem
    win._supra_batch_recovery_query = query
    sheet["dossier_partial_diagnostics"] = None
    win.refs["ideaSummary"].setText(
        "Lote SUPRA previamente reservado · comprobando recibos mediante GET "
        "sin reenvío · evidencia NO VALIDADA · mecanismo NO EJECUTADO"
    )
    set_chip(win.refs["ideaEstadoChip"], "SUPRA · comprobando GET", "exploracion")
    context = {
        "token": token, "sheet": sheet, "batch_id": batch_id,
        "run_id": run_id, "problem": problem, "query": query,
    }
    worker = Worker(lambda: _reconciliar_lote_supra_get(batch_id, run_id, query))
    worker.signals.done.connect(
        lambda report: _on_supra_batch_get_done(win, report, **context)
    )
    worker.signals.fail.connect(
        lambda message: _on_supra_batch_get_failed(win, message, **context)
    )
    _start_worker(win, worker)


def _entry_para_desarrollo(win: Any, sheet: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """Propuesta válida visible o, si no, la primera válida del lote."""
    entries = list(sheet.get("entries") or [])
    if not entries:
        return None
    candidates = getattr(win, "candidates", None)
    index = int(getattr(candidates, "interpretation_index", 0) or 0)
    if 0 <= index < len(entries):
        visible = entries[index]
        if visible.get("estado_interpretacion") == "PROPUESTA":
            return index, visible
    for pos, entry in enumerate(entries):
        if entry.get("estado_interpretacion") == "PROPUESTA":
            return pos, entry
    return None


def _cancelar_protocolo_pendiente(win: Any) -> bool:
    """Invalidate a pending refinement on the GUI thread.

    The Event is thread-safe and can stop only queued/pre-provider work.
    An external provider call already started cannot be forcibly aborted.
    """
    previous = getattr(win, "_protocolo_intent", None)
    if not isinstance(previous, dict):
        return False
    cancellation = previous.get("cancel")
    if isinstance(cancellation, Event):
        cancellation.set()
    win._protocolo_intent = None
    return True


def _protocolo_intent_actual(win: Any, intent: dict[str, Any]) -> bool:
    """The async result belongs to the same sheet, run and unchanged entry."""
    # Reject a cancelled token even if a caller has not cleared its pointer.
    if intent["cancel"].is_set():
        return False
    sheet = getattr(win, "invent_sheet", None)
    if not isinstance(sheet, dict) or sheet is not intent["sheet"]:
        return False
    entries = sheet.get("entries")
    index = intent["index"]
    return (
        sheet.get("run_id") == intent["run_id"]
        and sheet.get("query") == intent["query"]
        and (sheet.get("interpreter") or {}) == intent["interpreter"]
        and getattr(win, "problem", None) == intent["problem"]
        and isinstance(entries, list)
        and 0 <= index < len(entries)
        and entries[index] is intent["entry_ref"]
        and entries[index] == intent["entry"]
        and getattr(
            getattr(win, "candidates", None), "interpretation_index", None
        ) == intent["selection_index"]
    )


def _finalizar_protocolo_worker(
    win: Any, intent: dict[str, Any], result: Any, *, failed: bool = False,
) -> None:
    """Consume at most one terminal signal; stale workers cannot mutate UI."""
    if getattr(win, "_protocolo_intent", None) is not intent:
        return
    current = _protocolo_intent_actual(win, intent)
    win._protocolo_intent = None
    if not current:
        # Release controls only if this is still the latest request.
        panel = getattr(win, "right_panel", None)
        button = getattr(panel, "protocolo", None)
        if button is not None:
            button.setEnabled(True)
        return
    if failed:
        _on_protocolo_failed(win, str(result))
    else:
        _on_protocolo_done(win, intent["sheet"], intent["index"], result)


def on_protocolo_operativo(win: Any) -> None:
    """Refine an interpreted proposal without applying stale async results."""
    sheet = getattr(win, "invent_sheet", None)
    if not sheet or not sheet.get("entries"):
        show_error(win, "Protocolo operativo", "Genera propuestas con Inventar primero.")
        return
    elegido = _entry_para_desarrollo(win, sheet)
    if elegido is None:
        show_error(
            win,
            "Protocolo operativo",
            "No hay propuesta interpretada: los candidatos están PENDIENTES "
            "y no hay mecanismo que operacionalizar.",
        )
        return
    index, entry = elegido
    intent: dict[str, Any] = {
        "sheet": sheet,
        "index": index,
        "entry": deepcopy(entry),
        "entry_ref": entry,
        "run_id": sheet.get("run_id"),
        "query": sheet.get("query"),
        "interpreter": deepcopy(sheet.get("interpreter") or {}),
        "problem": getattr(win, "problem", None),
        "selection_index": getattr(
            getattr(win, "candidates", None), "interpretation_index", None
        ),
    }
    previous = getattr(win, "_protocolo_intent", None)
    if (
        isinstance(previous, dict)
        and previous["sheet"] is sheet
        and previous["index"] == index
        and previous["entry_ref"] is entry
        and previous["entry"] == intent["entry"]
        and previous["run_id"] == intent["run_id"]
        and previous["query"] == intent["query"]
        and previous["interpreter"] == intent["interpreter"]
        and previous["problem"] == intent["problem"]
        and previous["selection_index"] == intent["selection_index"]
    ):
        # Duplicate click or an overlapping call must not spend another model
        # request for the exact same unmodified proposal.
        return
    # F30: refinement is a NEW remote inference request, not covered by
    # the consent given for Inventar. Keep classic GUI behavior unchanged,
    # but require a new permission for each external Shadow refinement.
    interpreter_state = intent["interpreter"]
    backend = str(interpreter_state.get("backend") or "openai_compatible")
    model = str(interpreter_state.get("model_requested") or "") or None
    shadow_selector = getattr(win, "interpreter_selector", None)
    if shadow_selector is not None and backend == "openai_compatible":
        if not model or not _hermes_proxy_base_ok():
            show_error(
                win, "Protocolo operativo · proveedor",
                "No se puede confirmar el modelo o la conexión de Hermes. "
                "Revisa la selección y el endpoint antes de refinar."
            )
            return
        from PySide6.QtWidgets import QMessageBox

        # A nested Qt dialog may mutate source entry/identity. This token
        # exists solely for the read-only current-intent check during consent.
        intent["cancel"] = Event()
        external_before = _hermes_run_env_snapshot()
        consent = QMessageBox.question(
            win, "Protocolo operativo · posible consumo",
            f"Refinar con el modelo {model} puede consumir créditos; "
            "precio y cuota NO verificados. "
            "Es una llamada adicional a Inventar. ¿Autorizas el refinamiento?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if consent != QMessageBox.StandardButton.Yes:
            return
        external_after = _hermes_run_env_snapshot()
        if (external_before != external_after or not _hermes_proxy_base_ok()
                or not _protocolo_intent_actual(win, intent)):
            show_error(
                win, "Protocolo operativo · consentimiento caducado",
                "La propuesta, sesión, configuración o conexión cambió "
                "durante la autorización. Vuelve a revisar y confirma."
            )
            return
    local_state_at_queue = None
    if shadow_selector is not None and backend == "local_llama":
        active_local = _shadow_local_active_identity()
        if active_local is None or not model or model != active_local[1]:
            show_error(
                win, "Protocolo operativo · identidad local",
                "El perfil activo no corresponde al modelo que generó "
                "la propuesta. No se permite refinar con otro modelo oculto."
            )
            return
        try:
            local_state_at_queue = _local_run_state_snapshot()
        except ValueError:
            show_error(
                win, "Protocolo operativo · perfil local",
                "No es seguro leer la configuración local. "
                "Revisa el perfil antes de refinar."
            )
            return
    # A new request supersedes any queued prior task. It does NOT cancel a
    # provider invocation that has already entered its network call.
    _cancelar_protocolo_pendiente(win)
    intent["cancel"] = Event()
    win._protocolo_intent = intent
    interpreter_state = intent["interpreter"]
    backend = str(interpreter_state.get("backend") or "openai_compatible")
    model = str(interpreter_state.get("model_requested") or "") or None
    query = str(intent["query"] or "")
    remote_env_at_queue = (
        _hermes_run_env_snapshot()
        if shadow_selector is not None and backend == "openai_compatible"
        else None
    )
    right_panel = getattr(win, "right_panel", None)
    boton = getattr(right_panel, "protocolo", None)
    if boton is not None:
        boton.setEnabled(False)
    _activity(
        win,
        "cyan",
        "Protocolo operativo: refinando la propuesta con el intérprete configurado…",
    )

    def _task() -> dict[str, Any]:
        if intent["cancel"].is_set():
            return {"estado": "PENDIENTE", "error": "REFINEMENT_SUPERSEDED", "protocolo": None}
        if remote_env_at_queue is not None and (
            _hermes_run_env_snapshot() != remote_env_at_queue
            or not _hermes_proxy_base_ok()
        ):
            return {
                "estado": "PENDIENTE",
                "error": "REMOTE_CONFIG_CHANGED_BEFORE_DISPATCH",
                "protocolo": None,
            }
        if local_state_at_queue is not None:
            try:
                current_local_state = _local_run_state_snapshot()
            except ValueError:
                current_local_state = None
            if current_local_state != local_state_at_queue:
                return {
                    "estado": "PENDIENTE",
                    "error": "LOCAL_CONFIG_CHANGED_BEFORE_DISPATCH",
                    "protocolo": None,
                }
        from ..interprete.refinamiento import refinar_propuesta
        from ..interprete.seleccion import construir_interprete

        interprete = construir_interprete(backend, model=model)
        if intent["cancel"].is_set():
            return {"estado": "PENDIENTE", "error": "REFINEMENT_SUPERSEDED", "protocolo": None}
        # Never give a live GUI-owned entry to an asynchronously invoked
        # provider. Changes to the original entry cannot alter this payload.
        payload = deepcopy(intent["entry"])
        if intent["cancel"].is_set():
            return {"estado": "PENDIENTE", "error": "REFINEMENT_SUPERSEDED", "protocolo": None}
        return refinar_propuesta(interprete, query, payload)

    worker = Worker(_task)
    worker.signals.done.connect(
        lambda report: _finalizar_protocolo_worker(win, intent, report)
    )
    worker.signals.fail.connect(
        lambda message: _finalizar_protocolo_worker(win, intent, message, failed=True)
    )
    _start_worker(win, worker)


def _on_protocolo_done(
    win: Any, sheet: dict[str, Any], index: int, informe: dict[str, Any]
) -> None:
    right_panel = getattr(win, "right_panel", None)
    boton = getattr(right_panel, "protocolo", None)
    if boton is not None:
        boton.setEnabled(True)
    estado = str(informe.get("estado") or "PENDIENTE")
    if estado != "PROTOCOLO":
        detalle = str(informe.get("error") or "sin motivo declarado")
        show_error(win, "Protocolo operativo", f"No se generó el protocolo: {detalle}")
        _activity(win, "amber", f"Protocolo operativo pendiente: {detalle[:160]}")
        return
    from ..interprete.refinamiento import aplicar_protocolo

    entries = list(sheet.get("entries") or [])
    if not 0 <= index < len(entries):
        show_error(win, "Protocolo operativo", "La propuesta ya no está en el lote.")
        return
    actualizado = aplicar_protocolo(entries[index], informe)
    entries[index] = actualizado
    sheet["entries"] = entries
    win.invent_sheet = sheet
    candidates = getattr(win, "candidates", None)
    if candidates is not None and getattr(candidates, "interpretation_entries", None):
        if 0 <= index < len(candidates.interpretation_entries):
            candidates.interpretation_entries[index] = actualizado
        candidates.show_interpreter_entry(index)
    win.refs["ideaSummary"].setText(
        "Protocolo operativo propuesto · NO VALIDADO · "
        "incluye regla de decisión, guardarraíl y prueba de brazos"
    )
    set_chip(win.refs["ideaEstadoChip"], "Protocolo propuesto · NO VALIDADO", "ideacion")
    _activity(
        win,
        "success",
        "Protocolo operativo generado y adjunto a la propuesta. No equivale a validación.",
    )


def _on_protocolo_failed(win: Any, message: str) -> None:
    right_panel = getattr(win, "right_panel", None)
    boton = getattr(right_panel, "protocolo", None)
    if boton is not None:
        boton.setEnabled(True)
    show_error(win, "Protocolo operativo", message)
    _activity(win, "amber", f"Protocolo operativo falló: {message[:160]}")


def _confirm_first_prepared_dispatch(win: Any, batch: dict[str, Any]) -> bool:
    """Require an explicit second consent when resuming a local-only batch.

    A previously saved PREPARED intent may be old; reopening the sheet must
    never silently send it. A cancelled dialog makes no journal mutation.
    """
    from PySide6.QtWidgets import QMessageBox

    response = QMessageBox.question(
        win,
        "SUPRA · autorizar primer envío",
        "Este lote ya está conservado en el journal local y nunca se "
        "ha reservado para envío remoto.\n\n"
        f"Dossiers originales: {len(batch['dossiers'])}\n"
        "¿Autorizar ahora su PRIMER envío a SUPRA?\n\n"
        "Se registrará UNKNOWN ANTES del primer POST. Si se interrumpe "
        "la operación, no habrá reintento automático.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return response == QMessageBox.StandardButton.Yes


def on_desarrollar_supra(win: Any) -> None:
    """Prepare a new batch, recover by GET or explicitly send a local-only batch."""
    sheet = getattr(win, "invent_sheet", None)
    if isinstance(sheet, dict):
        from .supra_batch_resume import resolve_archived_batch

        # Always consult the durable PREPARED journal by run/problem first.
        # A SQLite invention saved before SUPRA does not receive an automatic
        # update with dossier_batch_id after the remote reservation.
        try:
            existing = resolve_archived_batch(sheet)
        except (OSError, ValueError, TypeError) as exc:
            show_error(win, "SUPRA",
                       f"No se autoriza reenvío: journal local no verificable ({exc})")
            return
        if existing is not None:
            if not existing["committed"]:
                show_error(win, "SUPRA",
                           "Lote PREPARED con commit local incompleto. "
                           "Requiere recuperación local explícita; sin POST.")
                return
            # The restored row and the visible problem must agree before
            # asking for consent; a dialog cannot cure wrong session binding.
            current_problem = getattr(win, "problem", None)
            if current_problem is not None and current_problem != sheet["query"]:
                show_error(win, "SUPRA",
                           "El problema visible difiere de la ficha archivada. "
                           "Recuperación o primer envío no autorizado.")
                return
            if existing["remote_state"] == "NOT_ATTEMPTED":
                # A click alone must not accidentally turn a restored local
                # intent into a network operation. The explicit confirmation
                # happens before any remote reservation or marker.
                visible_problem_before_dialog = getattr(win, "problem", None)
                if not _confirm_first_prepared_dispatch(win, existing):
                    return
                # QMessageBox runs a nested Qt event loop. Signals and other
                # actions may replace/mutate the active sheet during consent.
                # Authorizing an OLD session must not reserve any POST.
                if (
                    getattr(win, "invent_sheet", None) is not sheet
                    or sheet.get("run_id") != existing["run_id"]
                    or sheet.get("query") != existing["problema"]
                    or getattr(win, "problem", None) != visible_problem_before_dialog
                ):
                    show_error(win, "SUPRA", "La sesión cambió durante la "
                               "confirmación. No se reserva ningún envío.")
                    return
                try:
                    from ..dossier_batch import reservar_primer_envio_preparado
                    from ..integrations.supra_client import SupraClientConfig

                    origin = SupraClientConfig.from_env().endpoint
                    reservation = reservar_primer_envio_preparado(
                        existing["batch_id"], sheet["run_id"], sheet["query"],
                        endpoint=origin,
                    )
                except (OSError, ValueError, TypeError) as exc:
                    show_error(win, "SUPRA",
                               f"Primer envío no autorizado: {exc}")
                    return
                _queue_reserved_supra_safely(
                    win, sheet, reservation["dossiers"],
                    batch_id=reservation["batch_id"],
                    path=reservation["path"],
                    endpoint=reservation["endpoint"],
                )
                return
            if existing["remote_state"] not in ("UNKNOWN", "READBACK_OBSERVED"):
                show_error(win, "SUPRA", "Estado remoto original no admitido.")
                return
            if (
                getattr(win, "_supra_submission_token", None) is not None
                and getattr(win, "_supra_submission_sheet", None) is sheet
            ):
                show_error(win, "SUPRA", "Lote UNKNOWN con worker original activo. "
                           "No se inicia otra operación remota.")
                return
            sheet["dossier_batch_id"] = existing["batch_id"]
            sheet["dossier_remote_state"] = existing["remote_state"]
            sheet["dossiers"] = existing["dossiers"]
            sheet["dossiers_path"] = existing["dossiers_path"]
            # No proposal reconstruction or POST: GET exactly this PREPARED
            # batch, even if the archived sheet has zero interpretable entries.
            _start_supra_batch_get(win, sheet, existing["batch_id"])
            return
    if not sheet or not sheet.get("entries"):
        show_error(win, "SUPRA", "Genera candidatos con Inventar antes de desarrollar.")
        return
    from ..invention_acceptance import propuestas_para_supra
    from ..invention_lineage import bind_entry_to_sheet

    if not isinstance(sheet.get("query"), str) or not sheet["query"].strip():
        show_error(win, "SUPRA", "No hay problema válido para asociar al dossier.")
        return

    # Fail before any dossier write or SUPRA worker; a malformed PROPUESTA
    # must not be masked by another valid candidate in the same batch.
    try:
        propuestas = propuestas_para_supra(sheet["entries"])
    except ValueError as exc:
        show_error(win, "SUPRA", f"No se puede desarrollar el lote: {exc}")
        return
    if not propuestas:
        show_error(
            win,
            "SUPRA",
            "Sin propuestas interpretadas: los candidatos están PENDIENTES "
            "(se requiere modelo) y no hay mecanismo que desarrollar.",
        )
        return
    from ..supra_dossier import preparar_dossier
    from ..dossier_batch import guardar_lote_dossiers, marcar_envio_incierto
    from ..integrations.supra_client import SupraClientConfig

    dossier_payloads: list[dict[str, Any]] = []
    try:
        # Build the whole batch before the first filesystem write.
        dossier_payloads = [
            preparar_dossier(
                bind_entry_to_sheet(sheet, entry),
                sheet["query"],
                ficha_bloqueo=sheet.get("ficha_bloqueo"),
            )
            for entry in propuestas
        ]
        batch = guardar_lote_dossiers(dossier_payloads)
        dossier_payloads = batch["dossiers"]
        path = batch["path"]
    except (TypeError, ValueError, OSError) as exc:
        show_error(win, "SUPRA", f"No se pudo preparar o preservar el dossier: {exc}")
        return

    sheet["dossiers"] = [item["dossier_id"] for item in dossier_payloads]
    sheet["dossiers_path"] = str(path)
    sheet["dossier_batch_id"] = batch["batch_id"]
    sheet["dossier_remote_state"] = batch["remote_state"]
    if batch["remote_state"] != "NOT_ATTEMPTED":
        if (
            getattr(win, "_supra_submission_token", None) is not None
            and getattr(win, "_supra_submission_sheet", None) is sheet
        ):
            show_error(win, "SUPRA",
                       "Lote UNKNOWN con envío ya reservado; el worker original "
                       "sigue activo. No se ejecuta otra operación remota.")
            return
        if batch["remote_state"] in ("UNKNOWN", "READBACK_OBSERVED"):
            # Explicit second click = GET-only reconciliation for this batch.
            # Never enter the submission/POST path for a reserved run_id.
            _start_supra_batch_get(win, sheet, batch["batch_id"])
            return
        show_error(win, "SUPRA", "Estado de lote no autorizable para reenvío.")
        return
    try:
        endpoint = SupraClientConfig.from_env().endpoint.rstrip("/")
        if not marcar_envio_incierto(batch["batch_id"], endpoint=endpoint):
            show_error(win, "SUPRA", "El envío ya fue reservado; no se duplica.")
            return
    except (TypeError, ValueError, OSError) as exc:
        show_error(win, "SUPRA", f"No se autorizó el envío del lote: {exc}")
        return
    _queue_reserved_supra_safely(
        win, sheet, dossier_payloads,
        batch_id=batch["batch_id"], path=str(path), endpoint=endpoint,
    )


def _queue_reserved_supra_safely(
    win: Any, sheet: dict[str, Any], dossiers: list[dict[str, Any]],
    *, batch_id: str, path: str, endpoint: str,
) -> None:
    """A failed Qt/presentation launch cannot undo the durable reservation.

    Whether the pool accepted the worker is UNKNOWN after an exception, so
    never retry POST. Release the UI token and permit only journal-bound GET
    recovery on the next explicit click. A late worker callback is ignored.
    """
    try:
        _start_reserved_supra_submission(
            win, sheet, dossiers,
            batch_id=batch_id, path=path, endpoint=endpoint,
        )
    except Exception as exc:  # noqa: BLE001 — Qt pool can fail after reservation
        if getattr(win, "_supra_submission_sheet", None) is sheet:
            win._supra_submission_token = None
            win._supra_submission_sheet = None
        if getattr(win, "invent_sheet", None) is sheet:
            sheet["dossier_remote_state"] = "UNKNOWN"
            sheet["dossier_batch_id"] = batch_id
            sheet["dossiers"] = [d["dossier_id"] for d in dossiers]
            show_error(
                win, "SUPRA",
                "El lote quedó reservado como UNKNOWN antes del error de "
                f"arranque ({exc}). No se repetirá POST; recuperar solo por GET.",
            )


def _start_reserved_supra_submission(
    win: Any, sheet: dict[str, Any], dossier_payloads: list[dict[str, Any]],
    *, batch_id: str, path: str, endpoint: str,
) -> None:
    """Use the SAME worker for fresh and explicitly resumed first sends.

    Caller MUST have fsynced REMOTE_UNKNOWN first. The worker never regenerates
    any original dossier and cannot be invoked by journal lookup alone.
    """
    sheet["dossiers"] = [item["dossier_id"] for item in dossier_payloads]
    sheet["dossiers_path"] = str(path)
    sheet["dossier_batch_id"] = batch_id
    sheet["dossier_remote_state"] = "UNKNOWN"
    win._supra_batch_recovery_token = None
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.dossier_output.setPlainText(
            json.dumps(dossier_payloads, ensure_ascii=False, indent=2)
        )
        candidates.supra_output.clear()
        candidates.show_output_tab(candidates.dossier_output)
    r = win.refs
    r["ideaSummary"].setText(
        f"{len(dossier_payloads)} dossier(s) SUPRA preparados · enviando al servicio real…"
    )
    set_chip(r["ideaEstadoChip"], "SUPRA pendiente", "exploracion")
    _activity(
        win,
        "cyan",
        f"Desarrollar con SUPRA: {len(dossier_payloads)} dossier(s) preservados -> {path}",
    )

    # A background operation must never rewrite a later Inventar session or a
    # newer SUPRA submission from the same sheet. Bind both signal callbacks.
    # A new explicit SUPRA submission supersedes any old restore request.
    win._supra_restore_token = None
    submission_token = object()
    win._supra_submission_token = submission_token
    win._supra_submission_sheet = sheet
    expected_run_id = sheet.get("run_id")
    worker = Worker(
        lambda: _execute_supra_dossiers(
            dossier_payloads, batch_id=batch_id,
            expected_endpoint=endpoint,
        )
    )
    worker.signals.done.connect(
        lambda report: _on_supra_dossiers_done(
            win, report, expected_sheet=sheet,
            submission_token=submission_token, expected_run_id=expected_run_id,
        )
    )
    worker.signals.fail.connect(
        lambda message: _on_supra_dossiers_failed(
            win, message, expected_sheet=sheet,
            submission_token=submission_token, expected_run_id=expected_run_id,
        )
    )
    _start_worker(win, worker)


def _load_latest_supra(client: Any | None = None) -> dict[str, Any]:
    """Product recovery through canonical LIST/GET and receipt-bound local data."""
    from ..dossier_workflow import DossierWorkflow
    with DossierWorkflow(client=client) as workflow:
        return workflow.recover_latest().report(_supra_lookup_read)


def _supra_restore_callback_current(
    win: Any,
    token: object,
    sheet: Any,
    packet: Any,
    problem: Any,
    run_id: Any,
) -> bool:
    """Ignore responses from an older restore or a different active session."""
    return (
        getattr(win, "_supra_restore_token", None) is token
        and getattr(win, "invent_sheet", None) is sheet
        and getattr(win, "packet", None) is packet
        and getattr(win, "problem", None) == problem
        and (
            not isinstance(sheet, dict)
            or sheet.get("run_id") == run_id
        )
    )


def _on_supra_restore_done(
    win: Any,
    report: dict[str, Any],
    *,
    restore_token: object | None = None,
    expected_sheet: Any = None,
    expected_packet: Any = None,
    expected_problem: Any = None,
    expected_run_id: Any = None,
) -> None:
    if restore_token is not None:
        if not _supra_restore_callback_current(
            win, restore_token, expected_sheet, expected_packet,
            expected_problem, expected_run_id,
        ):
            return
        win._supra_restore_token = None
    if report.get("empty"):
        _activity(win, "blue", "SUPRA disponible · sin proyecto previo que recuperar")
        from .dossier_workflow_view import apply_dossier_report
        apply_dossier_report(win, report)
        return
    candidates = getattr(win, "candidates", None)
    dossier = report.get("dossier")
    if candidates is not None:
        if dossier:
            candidates.dossier_output.setPlainText(
                json.dumps(dossier, ensure_ascii=False, indent=2)
            )
        else:
            # Missing/mismatched local evidence must not leave another case's
            # dossier visible beside this recovered project's remote receipt.
            candidates.dossier_output.clear()
        candidates.supra_output.setPlainText(
            json.dumps(report, ensure_ascii=False, indent=2, default=str)
        )
        select_supra_tab(candidates)
        candidates.show_state_only()
    read = report["read"]
    win.refs["ideaTitle"].setText(f"SUPRA recuperado · {report['project_id']}")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText(
            f"SUPRA previo: {read['status']} · {read['scientific_status']} · "
            f"{_artifact_text(read)}"
        )
    win.refs["ideaSummary"].setText(
        f"Resultado PREVIO recuperado mediante GET de {_provenance_text(read)} · "
        f"status {read['status']} · stage {read['stage']} · "
        f"copia durable {_artifact_text(read)} · {_planning_status_text(read)}"
    )
    set_chip(
        win.refs["ideaEstadoChip"],
        f"SUPRA previo {read['status']} · GET",
        "exploracion",
    )
    win.nav["navSupra"].set_state("done", "resultado previo recuperado mediante GET")
    _activity(
        win,
        "cyan",
        f"Reapertura: proyecto {report['project_id']} recuperado mediante GET; "
        f"fuente {read['status_source']}, artefacto {read['persisted_artifact_status']}",
    )
    from .dossier_workflow_view import apply_dossier_report
    apply_dossier_report(win, report)
    reveal_supra_viewport(win)


def _on_supra_restore_failed(
    win: Any,
    message: str,
    *,
    restore_token: object | None = None,
    expected_sheet: Any = None,
    expected_packet: Any = None,
    expected_problem: Any = None,
    expected_run_id: Any = None,
) -> None:
    if restore_token is not None:
        if not _supra_restore_callback_current(
            win, restore_token, expected_sheet, expected_packet,
            expected_problem, expected_run_id,
        ):
            return
        win._supra_restore_token = None
    _activity(win, "amber", f"No se pudo recuperar SUPRA al reabrir: {message[:120]}")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText("SUPRA · recuperación NO CONFIRMADA")
    show_error(win, "Recuperación SUPRA", message)


def on_restore_latest_supra(win: Any) -> None:
    """Start non-blocking recovery after launcher connected the real endpoint."""
    restore_token = object()
    # Restore-latest and batch-specific reconciliation are different queries:
    # the most recently requested UI surface wins, without deleting evidence.
    win._supra_batch_recovery_token = None
    win._supra_restore_token = restore_token
    expected_sheet = getattr(win, "invent_sheet", None)
    expected_packet = getattr(win, "packet", None)
    expected_problem = getattr(win, "problem", None)
    expected_run_id = (
        expected_sheet.get("run_id") if isinstance(expected_sheet, dict) else None
    )
    context = {
        "restore_token": restore_token,
        "expected_sheet": expected_sheet,
        "expected_packet": expected_packet,
        "expected_problem": expected_problem,
        "expected_run_id": expected_run_id,
    }
    worker = Worker(_load_latest_supra)
    worker.signals.done.connect(
        lambda report: _on_supra_restore_done(win, report, **context)
    )
    worker.signals.fail.connect(
        lambda message: _on_supra_restore_failed(win, message, **context)
    )
    _start_worker(win, worker)


# ---------------------------------------------------------------------------
# Retro OBSERVED + memoria de outcomes + técnicas del canon (cadena G en UI)
# ---------------------------------------------------------------------------
def on_retro(win: Any) -> None:
    """Registrar un resultado OBSERVED (mismo canal que `criba retro`)."""
    win.nav["navRetro"].setChecked(True)
    from .dialogs import ask_retro

    try:
        data = ask_retro(win)
    finally:
        win.nav["navRetro"].setChecked(False)
    if not data:
        return
    _register_retro_for_test(
        win,
        tecnica=data["tecnica"],
        familia=data["familia"],
        resultado=data["resultado"],
        perfil=data["perfil"],
    )
    _activity(win, "blue", f"Outcome OBSERVED registrado: {data['tecnica']} → {data['resultado']}")
    _suggest(win, None)


def on_memoria(win: Any) -> None:
    """Panel de solo lectura de la memoria de outcomes."""
    win.nav["navMemoria"].setChecked(True)
    from .dialogs import show_outcome_memory

    try:
        show_outcome_memory(win)
    finally:
        win.nav["navMemoria"].setChecked(False)
    _suggest(win, None)


def on_red(win: Any) -> None:
    """Panel de Red de Ideas — grafo de relaciones entre ideas generadas."""
    win.nav["navRed"].setChecked(True)
    try:
        if not win.packet or not win.packet.get("innovation", {}).get("ideas"):
            show_error(win, "Red de Ideas", "Genera primero ideas (pestaña Generar).")
            return
        from ..scoring.network import IdeaNetwork

        ideas = win.packet["innovation"]["ideas"]
        network = IdeaNetwork()
        network.build_from_ideas(ideas)
        summary = network.summary()
        win.content_label.setText("Red de Ideas")
        win.content_sub.setText(
            f"Nodos: {summary['n_ideas']} | Relaciones: {summary['n_relationships']} | "
            f"Familias: {summary['n_families']}"
        )
    finally:
        win.nav["navRed"].setChecked(False)
    _suggest(win, None)


def _supra_health() -> dict[str, Any]:
    from ..integrations import SupraClient

    with SupraClient() as client:
        return {
            "endpoint": client.config.endpoint,
            "health": client.health().model_dump(),
        }


# ---------------------------------------------------------------------------
# M2 · SLICE VERTICAL REAL: CRIBA core -> dossier -> SUPRA real -> GET -> UI
# ---------------------------------------------------------------------------
def _selected_idea(win: Any) -> dict[str, Any] | None:
    """The REAL core idea the user selected, or the top-ranked one.

    If an explicit selection disappeared, do not export an unrelated candidate.
    The initial first candidate is only available when there was no selection.
    """
    packet = getattr(win, "packet", None)
    if not packet:
        return None
    ideas = (packet.get("innovation") or {}).get("ideas") or []
    if not ideas:
        return None
    selected = getattr(win._ctx, "selected_candidate_id", None) if hasattr(win, "_ctx") else None
    if selected is not None:
        for idea in ideas:
            if isinstance(idea, dict) and str(idea.get("id")) == str(selected):
                return idea
        return None
    first = ideas[0]
    return first if isinstance(first, dict) else None


def _prepare_dossier_for_selected_idea(win: Any) -> dict[str, Any]:
    """Export the displayed interpretation; keep core-only compatibility."""
    from ..supra_dossier import preparar_dossier, preparar_dossier_desde_idea

    sheet = getattr(win, "invent_sheet", None)
    if sheet is not None:
        if sheet.get("query") != win.problem:
            raise ValueError("la interpretación pertenece a otro objetivo; vuelve a interpretar")
        entries = sheet.get("entries") or []
        index = win.candidates.interpretation_index
        if type(index) is not int or not 0 <= index < len(entries):
            raise ValueError("no hay una interpretación seleccionada")
        entry = entries[index]
        from ..invention_acceptance import exigir_entrada_interpretada

        # Keep the original strict field checks below for explicit diagnostics,
        # but also reject contradictory status/error and internal state.
        exigir_entrada_interpretada(entry, para_supra=True)
        for field in ("candidate_id", "hipotesis", "mecanismo", "prueba_concreta"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f"propuesta interpretada sin {field}")
        protocol = entry.get("prueba")
        if not isinstance(protocol, dict):
            raise ValueError("propuesta interpretada sin prueba declarada")
        for field in (
            "metrica", "baseline", "umbral", "condicion_fracaso",
            "alternativa_explicativa", "resultado_favorable_mecanismo",
            "resultado_favorable_alternativa",
        ):
            if not isinstance(protocol.get(field), str) or not protocol[field].strip():
                raise ValueError(f"prueba interpretada sin {field}; no se rellena")
        from ..invention_lineage import bind_entry_to_sheet

        bound_entry = bind_entry_to_sheet(sheet, entry)
        return preparar_dossier(
            bound_entry, sheet["query"], ficha_bloqueo=sheet.get("ficha_bloqueo")
        )

    idea = _selected_idea(win)
    if idea is None:
        raise ValueError("no hay candidatos del núcleo: pulsa «Generar ideas» antes de SUPRA")
    return preparar_dossier_desde_idea(idea, str(getattr(win, "problem", "") or ""))


def _execute_supra_vertical(
    dossier: dict[str, Any], project_id: str, client: Any | None = None,
) -> dict[str, Any]:
    """Product workflow; retain callback projection and planning-only defaults."""
    from ..dossier_workflow import DossierWorkflow
    with DossierWorkflow(client=client) as workflow:
        return workflow.submit(dossier, project_id).report(_supra_lookup_read)


def _execute_reserved_supra_vertical(
    intent: Any, dossier: dict[str, Any], first_send: bool,
) -> dict[str, Any]:
    """The persisted intent admits one first send; every repeat is GET-only."""
    from ..dossier_batch import _endpoint_identity
    from ..dossier_workflow import DossierWorkflow
    from ..supra_vertical_intent import verify_vertical_readback

    with DossierWorkflow() as workflow:
        client = workflow.http()
        if _endpoint_identity(client.config.endpoint) != intent.endpoint:
            raise ValueError("El origen SUPRA cambió: no se consulta ni se reenvía.")
        if first_send:
            report = _execute_supra_vertical(dossier, intent.project_id, client=client)
        else:
            report = workflow.recover(intent.project_id).report(_supra_lookup_read)
        if report.get("project_id") != intent.project_id:
            raise ValueError("La lectura no corresponde al proyecto reservado.")
        verify_vertical_readback(intent, report.get("dossier"))
        return report


def _provenance_text(read: dict[str, Any]) -> str:
    """Say where the served posture came from, in the words a reader sees.

    M3: the previous text said "leído del estado persistido" for every answer,
    including one served from SUPRA's in-process cache. That is the same
    unverified provenance claim K1 fixed on the server, reproduced one layer up
    in the interface, and the interface is what the user actually reads.
    """
    return (
        "el estado persistido"
        if read.get("status_source") == "PERSISTED_STATE"
        else "la caché del proceso SUPRA (copia durable sin verificar)"
    )


def _artifact_text(read: dict[str, Any]) -> str:
    """State the verdict on the durable copy, without softening it."""
    if read.get("persisted_artifact_status") == "UNVERIFIABLE":
        detail = {
            "CORRUPT_JSON": "JSON CORRUPTO",
            "INCOMPATIBLE_SCHEMA": "ESQUEMA INCOMPATIBLE",
            "UNREADABLE": "ARTEFACTO NO LEGIBLE",
        }.get(str(read.get("persisted_artifact_error_kind")))
        return f"NO VERIFICABLE ({detail})" if detail else "NO VERIFICABLE (CAUSA NO INFORMADA)"
    return {
        "VERIFIED_FROM_ARTIFACT": "verificada desde el artefacto",
        "MATCHES_CACHE": "verificada contra la caché",
        "DIVERGES_FROM_CACHE": "DIVERGE de la caché",
        "UNVERIFIABLE": "NO VERIFICABLE",
        "MISSING": "AUSENTE",
    }.get(str(read.get("persisted_artifact_status")), "no declarada")


def _planning_status_text(read: dict[str, Any]) -> str:
    """Expose planning limits; never infer relevance from a schema or a 2xx."""
    receipt = read.get("receipt") or {}
    context = receipt.get("interpretacion") or {}
    provenance = context.get("provenance") or {}
    assessment = provenance.get("planning_assessment") or {}
    origin = assessment.get("content_origin", "UNKNOWN")
    text = f"origen {origin} · pertinencia UNKNOWN · prueba propuesta, no validada"
    if read.get("workflow_status") == "BLOCKED":
        text += (f" · bloqueo {read.get('block_reason_kind', 'UNKNOWN')}: "
                 f"{read.get('block_reason', 'UNKNOWN')}")
    return text


def _supra_vertical_context_current(win: Any, context: dict[str, Any]) -> bool:
    """Bind callbacks to one submission, active session and selected candidate."""
    if getattr(win, "_supra_vertical_token", None) is not context["token"]:
        return False
    if getattr(win, "invent_sheet", None) is not context["sheet"]:
        return False
    if getattr(win, "packet", None) is not context["packet"]:
        return False
    if getattr(win, "problem", None) != context["problem"]:
        return False
    sheet = context["sheet"]
    if sheet is not None:
        if not isinstance(sheet, dict) or sheet.get("run_id") != context["run_id"]:
            return False
        entries = sheet.get("entries")
        candidates = getattr(win, "candidates", None)
        index = getattr(candidates, "interpretation_index", None)
        if (
            not isinstance(entries, list)
            or type(index) is not int
            or index != context["selected_index"]
            or not 0 <= index < len(entries)
        ):
            return False
        return entries[index] == context["candidate_snapshot"]
    selected = _selected_idea(win)
    return selected == context["candidate_snapshot"]


def _supra_vertical_consume_if_current(
    win: Any, context: dict[str, Any] | None
) -> bool:
    """Ignore stale and duplicate signals without modifying a newer run."""
    if context is None:
        return True  # Compatibility with direct legacy callback consumers.
    if not _supra_vertical_context_current(win, context):
        if getattr(win, "_supra_vertical_token", None) is context["token"]:
            win._supra_vertical_token = None
            win._supra_vertical_running = False
        return False
    win._supra_vertical_token = None
    win._supra_vertical_running = False
    return True


def _on_supra_vertical_done(
    win: Any, report: dict[str, Any], *, context: dict[str, Any] | None = None
) -> None:
    """Show only the matching SUPRA read-back. BLOCKED stays BLOCKED."""
    if context is not None and (
        not isinstance(report, dict)
        or report.get("project_id") != context["project_id"]
    ):
        _on_supra_vertical_failed(
            win, "SUPRA devolvió una identidad de proyecto diferente.",
            context=context,
        )
        return
    if not _supra_vertical_consume_if_current(win, context):
        return
    win._supra_vertical_running = False
    r = win.refs
    read = report["read"]
    receipt = read.get("receipt") or {}
    r["ideaTitle"].setText(f"SUPRA {report['project_id']}")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText(
            f"SUPRA actual: {read['status']} · {read['scientific_status']} · "
            f"{_artifact_text(read)}"
        )
    r["ideaSummary"].setText(
        f"SUPRA leído de {_provenance_text(read)} ({read['status_source']}): "
        f"status {read['status']} · stage {read['stage']} · "
        f"workflow {read['workflow_status']} · "
        f"verification {read['verification_status']} · "
        f"scientific {read['scientific_status']} · "
        f"sandbox {read['secure_sandbox_status']} · "
        f"dossier {read['criba_planning_receipt_status']} · "
        f"mecanismo CRIBA {read['criba_mechanism_execution_status']} · "
        f"copia durable {_artifact_text(read)} · {_planning_status_text(read)}"
    )
    if receipt:
        set_chip(
            r["ideaEstadoChip"],
            f"SUPRA {read['status']} ·Receipt preservado",
            "exploracion",
        )
    else:
        set_chip(r["ideaEstadoChip"], f"SUPRA {read['status']} ·Sin receipt", "exploracion")
    # El chip es el indicador de estado del panel. Sin encenderlo, el estado
    # real se escribía en un widget oculto y no llegaba a verse: el arranque
    # llama a set_detail_empty(True), que oculta el chip porque aún no hay
    # candidato. Se llama al método DECLARADO del widget, no a un getattr
    # inventado (un _reveal_state inexistente convertía el bug en un no-op
    # silencioso y la prueba pasaba igual, porque text() lee también lo oculto).
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.supra_output.setPlainText(
            json.dumps(report, ensure_ascii=False, indent=2, default=str)
        )
        select_supra_tab(candidates)
        candidates.show_state_only()
    _activity(
        win,
        "cyan",
        f"SUPRA real {report['endpoint']}: {read['status']}/{read['stage']} "
        f"(verificación {read['verification_status']}, científico "
        f"{read['scientific_status']}); estado leído de "
        f"{_provenance_text(read)}, copia durable {_artifact_text(read)}",
    )
    win.nav["navSupra"].set_state("done", f"{read['status']}/{read['stage']}")
    from .dossier_workflow_view import apply_dossier_report
    apply_dossier_report(win, report)
    reveal_supra_viewport(win)


def _on_supra_vertical_failed(
    win: Any, message: str, *, context: dict[str, Any] | None = None
) -> None:
    """Failure from a stale session cannot overwrite a newer run."""
    if not _supra_vertical_consume_if_current(win, context):
        return
    win._supra_vertical_running = False
    win.nav["navSupra"].set_state("error", "SUPRA no disponible")
    set_chip(win.refs["ideaEstadoChip"], "SUPRA no confirmado", "exploracion")
    # El fallo Tambien tiene que verse: un chip de error escrito sobre un
    # widget oculto seria un fallo silencioso, que es peor que no avisar.
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.show_state_only()
    win.refs["ideaSummary"].setText("Dossier local preservado · ejecución SUPRA NO CONFIRMADA")
    _activity(win, "error", f"SUPRA no confirmado: {message.splitlines()[0][:120]}")
    status_label = getattr(getattr(win, "right_panel", None), "supra_result_status", None)
    if status_label is not None:
        status_label.setText("SUPRA · NO CONFIRMADO, sin lectura válida")
    show_error(win, "SUPRA", message)


def on_supra_vertical(win: Any) -> None:
    """One real vertical slice, pressed from the interface.

    CRIBA core (real) -> dossier (real) -> SupraClient (real) -> SUPRA API
    (real) -> persistence -> GET -> this window. No mock anywhere on the path.
    """
    from ..integrations.supra_client import SupraClientConfig
    from ..supra_vertical_intent import reserve_or_load_vertical_intent

    if getattr(win, "_supra_vertical_running", False):
        return  # Do not overlap another standalone attempt in this window.
    if not getattr(win, "problem", ""):
        show_error(win, "SUPRA", "Define primero el problema base (Nueva idea).")
        return
    sheet = getattr(win, "invent_sheet", None)
    packet = getattr(win, "packet", None)
    try:
        dossier = _prepare_dossier_for_selected_idea(win)
        if isinstance(sheet, dict):
            kind, run_id = "interpretation", sheet.get("run_id")
        else:
            kind = "core"
            run_id = packet.get("activation_id") if isinstance(packet, dict) else None
        if not isinstance(run_id, str):
            raise ValueError("La sesión no tiene un identificador de ejecución exacto.")
        intent, dossier, first_send = reserve_or_load_vertical_intent(
            source_kind=kind, run_id=run_id, dossier=dossier,
            endpoint=SupraClientConfig.from_env().endpoint,
        )
    except Exception as exc:  # noqa: BLE001 — motivo real sin despacho ambiguo
        show_error(win, "SUPRA", f"No se pudo preparar o preservar el intento: {exc}")
        return

    # Freeze the visible snapshot used for this intent. An unfinished optional
    # rewrite must not replace its packet while the original receipt is pending.
    _discard_enhancement(win)
    win._supra_restore_token = None
    project_id = intent.project_id
    candidates = getattr(win, "candidates", None)
    if candidates is not None:
        candidates.dossier_output.setPlainText(json.dumps(dossier, ensure_ascii=False, indent=2))
        candidates.supra_output.clear()
        candidates.show_output_tab(candidates.dossier_output)
    r = win.refs
    operation = "enviando planificación" if first_send else "consultando el intento sin reenviar"
    r["ideaSummary"].setText(
        f"Dossier {dossier['dossier_id']} preservado · {operation} ({project_id})…"
    )
    set_chip(r["ideaEstadoChip"], "SUPRA pendiente", "exploracion")
    _activity(
        win,
        "cyan",
        f"SUPRA {operation}: dossier {dossier['dossier_id']} / proyecto {project_id}",
    )
    win.nav["navSupra"].set_state("running", operation)
    selected = (
        sheet["entries"][win.candidates.interpretation_index]
        if isinstance(sheet, dict) else _selected_idea(win)
    )
    context = {
        "token": object(),
        "project_id": project_id,
        "sheet": sheet,
        "packet": getattr(win, "packet", None),
        "problem": getattr(win, "problem", None),
        "run_id": sheet.get("run_id") if isinstance(sheet, dict) else None,
        "selected_index": (
            win.candidates.interpretation_index if isinstance(sheet, dict) else None
        ),
        "candidate_snapshot": deepcopy(selected),
    }
    win._supra_vertical_token = context["token"]
    win._supra_vertical_context = context
    worker = Worker(lambda: _execute_reserved_supra_vertical(intent, dossier, first_send))
    _connect_view_result(
        win, worker, lambda: True,
        lambda report: _on_supra_vertical_done(win, report, context=context),
        lambda message: _on_supra_vertical_failed(win, message, context=context),
    )
    win._supra_vertical_running = True
    try:
        _start_worker(win, worker)
    except Exception as exc:  # noqa: BLE001 — durable intent remains GET-only
        worker.signals.fail.emit(str(exc))


def _set_supra_health_text(win: Any, value: str) -> None:
    label = getattr(getattr(win, "right_panel", None), "supra_health_status", None)
    if label is not None:
        label.setText(value)


def _supra_health_text(health: dict[str, Any]) -> str:
    """Identify the healthy service and declare what the storage answer means.

    ``/health`` reports ``storage`` as a mode plus its durability.  A missing or
    malformed block is said to be undeclared instead of assuming a durable
    filesystem.  Health is still not file verification.
    """
    parts = ["SUPRA · servicio saludable"]
    version = health.get("version")
    if isinstance(version, str) and version.strip():
        parts.append(f"v{version.strip()}")
    storage = health.get("storage")
    mode = storage.get("mode") if isinstance(storage, dict) else None
    durability = storage.get("durability") if isinstance(storage, dict) else None
    if isinstance(mode, str) and mode.strip():
        detail = f"almacenamiento {mode.strip()}"
        if isinstance(durability, str) and durability.strip():
            detail += f" ({durability.strip()})"
        parts.append(detail)
    else:
        parts.append("almacenamiento no declarado")
    parts.append("salud, no verificación de archivo")
    return " · ".join(parts)


def _on_supra_health(win: Any, report: dict[str, Any]) -> None:
    health = report.get("health")
    if (not isinstance(health, dict) or health.get("status") != "healthy"
            or health.get("service") != "supra-agentic-taskmaster"):
        _on_supra_health_failed(win, "La respuesta no acredita un servicio SUPRA saludable.")
        return
    _set_supra_health_text(win, _supra_health_text(health))
    win.nav["navSupra"].setChecked(False)
    _activity(win, "cyan", "SUPRA: salud del servicio confirmada.")
    _suggest(win, None)


def _on_supra_health_failed(win: Any, message: str) -> None:
    win.nav["navSupra"].setChecked(False)
    _set_supra_health_text(win, "SUPRA · salud no confirmada")
    _activity(win, "amber", "SUPRA: salud del servicio no confirmada.")
    show_error(win, "SUPRA", message)
    _suggest(win, None)


def on_supra(win: Any) -> None:
    """Check health in a dedicated view; do not overwrite any dossier/candidate."""
    win._supra_restore_token = None  # An older automatic restore cannot take over.
    token = object()
    win._supra_health_token = token
    win.nav["navSupra"].setChecked(True)
    _set_supra_health_text(win, "SUPRA · comprobando salud del servicio…")
    worker = Worker(_supra_health)
    _connect_view_result(
        win, worker, lambda: getattr(win, "_supra_health_token", None) is token,
        lambda report: _on_supra_health(win, report),
        lambda message: _on_supra_health_failed(win, message),
    )
    try:
        _start_worker(win, worker)
    except Exception as exc:  # noqa: BLE001 — report failure on the same UI path
        worker.signals.fail.emit(str(exc))


def on_tecnicas(win: Any) -> None:
    """Router + ejecución de técnicas del canon (mismos servicios que la CLI)."""
    win.nav["navTecnicas"].setChecked(True)
    from .dialogs import show_tecnicas

    try:
        show_tecnicas(win)
    finally:
        win.nav["navTecnicas"].setChecked(False)
    _suggest(win, None)


def _register_retro_for_test(
    _win: Any,
    *,
    tecnica: str,
    familia: str,
    resultado: str,
    perfil: str,
) -> None:
    """Ruta de trabajo de on_retro separada del diálogo (testeable).

    Misma validación que el CLI: técnica y familia no vacías.
    """
    from ..cli import _normalize_tecnica_id
    from ..intelligence.outcome_store import CHANNEL_OBSERVED, default_store

    if not tecnica.strip() or not familia.strip():
        raise ValueError("técnica y familia son obligatorias")
    canon = ""
    try:
        from ..intelligence.registry import TechniqueRegistry

        canon = TechniqueRegistry().canon_version or ""
    except Exception:  # noqa: BLE001 — sin canon, etiqueta vacía (como CLI)
        canon = ""
    default_store().record(
        profile=perfil,
        family=familia,
        technique_id=_normalize_tecnica_id(tecnica),
        channel=CHANNEL_OBSERVED,
        outcome=resultado,
        canon_version=canon,
    )


def _memory_rows_for_test(_win: Any) -> list[dict[str, Any]]:
    from ..intelligence.outcome_store import default_store

    return default_store().summary()


def _run_technique_for_test(
    _win: Any,
    *,
    technique_id: str,
    problem: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    from ..intelligence.execution import execute_technique
    from ..intelligence.registry import TechniqueRegistry

    return execute_technique(TechniqueRegistry(), technique_id, problem, params=params)
