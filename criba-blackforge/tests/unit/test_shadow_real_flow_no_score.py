"""Real-flow Qt offscreen tests for Shadow: Evaluate / Historial / New idea.

These tests drive the REAL ShadowWindow buttons and workers (no direct calls to
``_on_evaluated``, no manual table filling, no packet assignment on the second
window). They use a temporary SQLite database and synthetic CRIBA packets whose
ideas carry no convergence and no method/family data, so MCDA cannot fabricate a
score.

Covered flows:
1. EVALUAR  — click the real "Evaluar ideas" button, let its worker finish.
2. HISTORIAL — save a CRIBA packet, reopen with the real Historial dialog.
3. LISTA VACÍA / NUEVA IDEA — measured score, then empty ideas, then new idea.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QListWidget,
    QPushButton,
    QTextEdit,
)

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "src", ROOT / "shadow_ui", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from criba.ui import actions
from shadow_ui.shadow_window import ShadowWindow


# ---------------------------------------------------------------------------
# Synthetic packets
# ---------------------------------------------------------------------------
def _packet_no_score() -> dict:
    """CRIBA packet whose ideas have no convergence and no method/family data.

    MCDA's ``score_idea`` returns ``None`` here (no method resolvable), so the
    producer cannot fabricate a score — the absence is real.
    """
    return {
        "innovation": {
            "ideas": [
                {
                    "id": "i1",
                    "title": "Idea sin convergencia",
                    "description": "Descripción de prueba sin datos MCDA",
                    # No "convergence", no "method_ids", no "family".
                },
                {
                    "id": "i2",
                    "title": "Otra idea sin datos",
                    "description": "Otra descripción sin datos MCDA",
                    "convergence": {},
                },
            ],
            "real_divergent_count": 2,
        },
        "metrics": {"divergence": 42},
        "activation_id": "criba-noconv-0001",
        "original_query": "Problema de prueba sin puntuación",
        "timestamp": datetime.now().isoformat(),
        "selected_current": {"id": "i1"},
    }


def _packet_measured(score: float = 0.75) -> dict:
    """CRIBA packet with a real measured value_score."""
    return {
        "innovation": {
            "ideas": [
                {
                    "id": "i1",
                    "title": "Idea con score medido",
                    "description": "Descripción con puntuación real",
                    "convergence": {"value_score": score, "novelty": 0.5},
                }
            ],
            "real_divergent_count": 1,
        },
        "metrics": {"divergence": 42},
        "activation_id": "criba-measured-0001",
        "original_query": "Problema con puntuación medida",
        "timestamp": datetime.now().isoformat(),
        "selected_current": {"id": "i1"},
    }


def _packet_empty_ideas() -> dict:
    """CRIBA packet with zero ideas."""
    return {
        "innovation": {"ideas": [], "real_divergent_count": 0},
        "metrics": {"divergence": 0},
        "activation_id": "criba-empty-0001",
        "original_query": "Problema sin ideas",
        "timestamp": datetime.now().isoformat(),
        "selected_current": {"id": ""},
    }


def _packet_absent_score_valid_conv() -> dict:
    """Score absent but convergence (novelty) present and valid.

    The convergence must NOT be turned into absence just because the score is
    missing — the two metrics are independent.
    """
    return {
        "innovation": {
            "ideas": [
                {
                    "id": "i1",
                    "title": "Idea sin score con convergencia",
                    "description": "D",
                    "convergence": {"novelty": 0.6},
                }
            ],
            "real_divergent_count": 1,
        },
        "metrics": {"divergence": 42},
        "activation_id": "criba-absent-conv-0001",
        "original_query": "Problema sin score con convergencia",
        "timestamp": datetime.now().isoformat(),
        "selected_current": {"id": "i1"},
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _make_db() -> str:
    tmpdir = Path(tempfile.mkdtemp(prefix="criba_realflow_"))
    return str(tmpdir / "shadow.sqlite3")


def _wait_for_workers(win, qapp, timeout_ms: int = 8000) -> None:
    """Pump the event loop until the window has no live workers (or timeout)."""
    loop = QEventLoop()
    poll = QTimer(loop)
    deadline = QTimer(loop)
    poll.timeout.connect(lambda: loop.quit() if not win._live_workers else None)
    deadline.timeout.connect(loop.quit)
    poll.start(10)
    deadline.start(timeout_ms)
    loop.exec()
    poll.stop()
    deadline.stop()
    qapp.processEvents()


def _click_and_wait(button, win, qapp) -> None:
    """Click a real button that starts a worker, then wait for completion."""
    button.click()
    _wait_for_workers(win, qapp)


def _load_packet(win, packet, qapp) -> None:
    """Load a CRIBA packet through the real post-generation handler.

    ``_on_generated`` is exactly what runs when generation finishes: it stores
    the packet and enables the "Evaluar ideas" button. This mirrors the real
    app state without faking the evaluation itself.
    """
    actions._on_generated(win, packet)
    qapp.processEvents()


@pytest.fixture
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


# ---------------------------------------------------------------------------
# 1. EVALUAR — real button + real worker
# ---------------------------------------------------------------------------
def test_evaluar_real_button_no_score(qapp) -> None:
    """Click the real 'Evaluar ideas' button on a no-score packet.

    The worker runs ``_build_ranking_rows`` and emits ``done`` → ``_on_evaluated``.
    We never call ``_on_evaluated`` ourselves nor fill the table manually.
    """
    database = _make_db()
    win = ShadowWindow(database=database)
    try:
        # Load an ordinary CRIBA packet (no score, no MCDA data) via the real
        # post-generation handler (enables the "Evaluar ideas" button).
        win.problem = "Problema de prueba para evaluar sin score"
        _load_packet(win, _packet_no_score(), qapp)

        # Real button click → real worker.
        _click_and_wait(win.topcards.btn_eval, win, qapp)

        # Table: two rows, both "No evaluado" in the score column.
        model = win.candidates.model
        assert model.rowCount() == 2, f"Expected 2 rows, got {model.rowCount()}"
        for r in range(2):
            cell = model.data(model.index(r, 2), 0)  # COL_SCORE, DisplayRole
            assert cell == "No evaluado", f"Row {r} score cell: {cell!r}"

        # Card: no score, no fake "Alto impacto".
        assert win.topcards.score_val.text() == "No evaluado"
        gauge = win.refs["scoreGauge"]
        assert gauge.percentile == "Sin evaluar", gauge.percentile
        assert "Alto impacto" not in str(gauge.percentile)

        # Footer + controls coherent.
        assert win.footerSegs["fsIdeas"].value == "2"
        assert win.nav["navEvaluar"].isEnabled()
        assert win.nav["navRed"].isEnabled()
    finally:
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 2. HISTORIAL — real dialog button on a second window
# ---------------------------------------------------------------------------
def test_historial_real_dialog_no_score(qapp) -> None:
    """Save a CRIBA no-score packet, reopen via the real Historial dialog.

    The second window never has ``packet`` assigned and we never simulate the
    load result: the real dialog button drives the load.
    """
    database = _make_db()
    first = ShadowWindow(database=database)
    saved_sessions = None
    try:
        first.problem = "Problema para historial sin score"
        _load_packet(first, _packet_no_score(), qapp)
        _click_and_wait(first.topcards.btn_eval, first, qapp)

        # Save the evaluated CRIBA packet through the real store.
        ident = first.store.save(
            first.packet["original_query"],
            first.packet,
            {"gui": True, "screen": "innovacion"},
        )
        first.saved_ids.add(ident)
        saved_sessions = first.store.list_sessions()
        assert len(saved_sessions) == 1
    finally:
        first.close()
        qapp.processEvents()

    second = ShadowWindow(database=database)
    timer = QTimer()
    timer.setSingleShot(True)

    def _load_first_history_row() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog), "Historial dialog did not open"
        entries = dialog.findChild(QListWidget)
        assert entries is not None and entries.count() == 1
        entries.setCurrentRow(0)
        button = next(
            b for b in dialog.findChildren(QPushButton)
            if b.text() == "Cargar como idea activa"
        )
        button.click()

    timer.timeout.connect(_load_first_history_row)
    timer.start(80)
    try:
        # Real Historial sidebar button → real dialog → real load.
        second.sidebar.buttons["navHistorial"].click()

        # Session identity restored.
        assert second.packet is not None
        assert second.packet["activation_id"] == "criba-noconv-0001"
        assert second.problem == "Problema de prueba sin puntuación"

        # No-score view.
        model = second.candidates.model
        assert model.rowCount() == 2
        for r in range(2):
            cell = model.data(model.index(r, 2), 0)
            assert cell == "No evaluado", f"Row {r} score cell: {cell!r}"
        assert second.topcards.score_val.text() == "No evaluado"
        assert second.refs["scoreGauge"].percentile == "Sin evaluar"

        # No re-generation / re-save: history is unchanged.
        assert second.store.list_sessions() == saved_sessions
    finally:
        timer.stop()
        second.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 3. LISTA VACÍA + NUEVA IDEA
# ---------------------------------------------------------------------------
def test_empty_ideas_then_new_idea(qapp) -> None:
    """Measured score → empty ideas → new idea.

    Asserts the card does not keep the previous score/label, that a new idea
    returns to "No evaluado", and that a real 0.0 still renders as a number.
    """
    database = _make_db()
    win = ShadowWindow(database=database)
    try:
        # (a) Measured score first.
        win.problem = "Problema con score"
        _load_packet(win, _packet_measured(0.75), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        assert win.topcards.score_val.text() == "0.75"
        assert win.candidates.model.rowCount() == 1

        # (b) Empty ideas → ranking empty, card must NOT keep previous score.
        _load_packet(win, _packet_empty_ideas(), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        assert win.candidates.model.rowCount() == 0, "Empty ideas must yield 0 rows"
        assert win.topcards.score_val.text() == "No evaluado", (
            f"Card kept stale score: {win.topcards.score_val.text()!r}"
        )

        # (c) New idea → back to "No evaluado" (real button + dialog).
        timer = QTimer()
        timer.setSingleShot(True)

        def _fill_problem_dialog() -> None:
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, QDialog), "Nueva idea dialog did not open"
            editor = dialog.findChild(QTextEdit)
            assert editor is not None
            editor.setPlainText("Nuevo problema base tras lista vacía")
            ok = next(
                b for b in dialog.findChildren(QPushButton)
                if b.text() == "Definir problema"
            )
            ok.click()

        timer.timeout.connect(_fill_problem_dialog)
        timer.start(80)
        try:
            win.topcards.btn_nueva.click()
        finally:
            timer.stop()
        qapp.processEvents()

        assert win.topcards.score_val.text() == "No evaluado", (
            f"Nueva idea should reset to 'No evaluado', got {win.topcards.score_val.text()!r}"
        )

        # (d) A real 0.0 still renders as a number (measured zero).
        _load_packet(win, _packet_measured(0.0), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        assert win.topcards.score_val.text() == "0.00", (
            f"Measured 0.0 must show as number, got {win.topcards.score_val.text()!r}"
        )
    finally:
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 4. TABLE-LEVEL transition: measured → absent → measured zero
# ---------------------------------------------------------------------------
def test_table_transition_measured_absent_zero(qapp) -> None:
    """Verify the three score columns (score / convergence / impact) at each step.

    Goes beyond the card: asserts the real RankingModel cells so a stale or fake
    value cannot hide in the table.
    """
    from criba.ui.ranking import COL_CONV, COL_IMPACT, COL_SCORE

    database = _make_db()
    win = ShadowWindow(database=database)
    try:
        # (a) Measured 0.75 / novelty 0.5.
        win.problem = "tabla transición"
        _load_packet(win, _packet_measured(0.75), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        model = win.candidates.model
        assert [model.data(model.index(0, c), 0) for c in (COL_SCORE, COL_CONV, COL_IMPACT)] == [
            "0.75", "50%", "Alto",
        ]

        # (b) Absent → every column says "No evaluado", no fake impact.
        _load_packet(win, _packet_no_score(), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        model = win.candidates.model
        for r in range(model.rowCount()):
            for c in (COL_SCORE, COL_CONV, COL_IMPACT):
                assert model.data(model.index(r, c), 0) == "No evaluado", (
                    f"Row {r} col {c} should be 'No evaluado', got {model.data(model.index(r, c), 0)!r}"
                )

        # (c) Measured 0.0 → "0.00" / "50%" / "Bajo" (a real measurement).
        _load_packet(win, _packet_measured(0.0), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        model = win.candidates.model
        assert [model.data(model.index(0, c), 0) for c in (COL_SCORE, COL_CONV, COL_IMPACT)] == [
            "0.00", "50%", "Bajo",
        ]
    finally:
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 5. i18n: "No evaluado" (ES) / "Not evaluated" (EN)
# ---------------------------------------------------------------------------
def test_i18n_no_evaluado_es_en(qapp) -> None:
    """The absent-score text follows the active language in table and card."""
    from criba.ui import i18n
    from criba.ui.ranking import COL_SCORE

    database = _make_db()
    win = ShadowWindow(database=database)
    prev = i18n.lang()
    try:
        i18n.set_lang("es")
        win.problem = "i18n"
        _load_packet(win, _packet_no_score(), qapp)
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        assert win.candidates.model.data(win.candidates.model.index(0, COL_SCORE), 0) == "No evaluado"
        assert win.topcards.score_val.text() == "No evaluado"

        i18n.set_lang("en")
        # Table recomputes on demand; card needs a re-evaluation to relabel.
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        assert win.candidates.model.data(win.candidates.model.index(0, COL_SCORE), 0) == "Not evaluated"
        assert win.topcards.score_val.text() == "Not evaluated"
    finally:
        i18n.set_lang(prev)
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 6. Full E2E: Nueva idea → Generar → Evaluar (real buttons + workers)
# ---------------------------------------------------------------------------
def test_full_e2e_nueva_generar_evaluar(qapp, monkeypatch) -> None:
    """Drive the whole happy path with real buttons and the deterministic engine.

    The background enhance worker is patched to a no-op so the test never touches
    a provider (offline). Generation itself is deterministic and produces a real
    CRIBA packet; evaluation then runs through the real worker.
    """
    # Keep the enhance worker from attempting any provider connection.
    monkeypatch.setattr(actions, "_enhance_packet_async", lambda _packet: None)

    database = _make_db()
    win = ShadowWindow(database=database)
    try:
        # 1) Nueva idea (non-interactive variant of the real dialog path).
        actions.on_nueva_idea_no_dialog(win, "Reducir errores de registro de almacenamiento")
        assert win.problem
        assert win.topcards.score_val.text() == "No evaluado"

        # 2) Generar ideas — real button + real worker.
        _click_and_wait(win.topcards.btn_gen, win, qapp)
        assert win.packet is not None, "generation produced no packet"
        ideas = win.packet["innovation"]["ideas"]
        assert len(ideas) > 0

        # 3) Evaluar ideas — real button + real worker.
        _click_and_wait(win.topcards.btn_eval, win, qapp)
        model = win.candidates.model
        assert model.rowCount() == len(ideas)
        # Every generated idea is evaluated (has a convergence score), so the
        # card shows a number, never "No evaluado", and never a fake "Top %"
        # without a measurement.
        card = win.topcards.score_val.text()
        assert card != "No evaluado", "generated ideas should carry a real score"
        float(card)  # must be a real number
        assert win.refs["scoreGauge"].percentile.startswith("Alto impacto")
        assert win.nav["navEvaluar"].isEnabled()
        assert win.nav["navRed"].isEnabled()
    finally:
        win.close()
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 7. i18n card relabel WITHOUT re-evaluation (fails only on the card)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. i18n: a measured 0.0 stays a number across lang switch
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 9. No i18n listener leak: open/close several windows, switch language
# ---------------------------------------------------------------------------
