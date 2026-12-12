"""CRIBA session ownership and save regressions, without real providers."""
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from criba.ui import actions  # noqa: E402
from PySide6.QtCore import QThread  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    window_class = import_module("shadow_window").ShadowWindow
    w = window_class(database=str(tmp_path / "shadow-test.sqlite3"))
    qtbot.addWidget(w)
    w.show()
    return w


@pytest.fixture
def held_workers(monkeypatch):
    entries = []
    monkeypatch.setattr(actions, "_start_worker", lambda _w, worker, mode="": (
        entries.append((mode, worker))
    ))
    return entries


def test_new_problem_cancel_leaves_previous_session_and_no_error(window, monkeypatch):
    from criba.ui import dialogs

    actions.on_nueva_idea_no_dialog(window, "A: turnos de panadería")
    monkeypatch.setattr(dialogs, "ask_problem", lambda _w: None)
    monkeypatch.setattr(actions, "show_error", lambda *_a: pytest.fail("Cancel is not blank."))
    actions.on_nueva_idea(window)
    assert window.problem == "A: turnos de panadería"


def test_generar_freezes_input_and_never_accepts_old_terminal_a_b_a(
    window, monkeypatch, held_workers,
):
    seen = []
    applied = []
    monkeypatch.setattr(actions, "_generate_criba_packet", lambda problem: (
        seen.append(problem) or {"problem": problem}
    ))
    monkeypatch.setattr(actions, "_on_generated", lambda _w, packet: applied.append(packet))
    monkeypatch.setattr(actions, "_launch_generation_enhancement", lambda *_: None)
    monkeypatch.setattr(actions, "on_operation_error", lambda *_: pytest.fail("Stale error shown."))

    actions.on_nueva_idea_no_dialog(window, "A: horario de recogida")
    actions.on_generar(window)
    first = held_workers[-1][1]
    actions.on_generar(window)
    assert len(held_workers) == 1
    actions.on_nueva_idea_no_dialog(window, "B: menos desperdicio")
    first.run()
    assert seen == ["A: horario de recogida"]
    assert applied == []
    actions.on_nueva_idea_no_dialog(window, "A: horario de recogida")
    actions.on_generar(window)
    second = held_workers[-1][1]
    first.signals.fail.emit("respuesta antigua")
    first.signals.done.emit({"problem": "A, viejo"})
    assert applied == []
    second.run()
    second.signals.done.emit({"problem": "un segundo terminal"})
    assert applied == [{"problem": "A: horario de recogida"}]


def test_worker_result_crosses_to_gui_thread(window, monkeypatch, qtbot):
    threads = []
    monkeypatch.setattr(actions, "_generate_criba_packet", lambda _p: {"fake": True})
    monkeypatch.setattr(actions, "_on_generated", lambda *_a: (
        threads.append(QThread.currentThread())
    ))
    monkeypatch.setattr(actions, "_launch_generation_enhancement", lambda *_: None)
    actions.on_nueva_idea_no_dialog(window, "Menos desperdicio al cerrar")
    actions.on_generar(window)
    qtbot.waitUntil(lambda: len(threads) == 1)
    assert threads == [QApplication.instance().thread()]


def test_enrichment_owns_detached_copy_and_cannot_overwrite_new_session(
    window, monkeypatch, held_workers,
):
    initial = {"ideas": [{"title": "Original"}],
               "semantic_generation": {"status": "pending"}}
    actions.on_nueva_idea_no_dialog(window, "A: reducir sobrantes")
    window.packet = initial
    monkeypatch.setattr(actions, "_render_generation_model_status", lambda *_: None)
    def enrich(detached):
        assert detached is not initial and detached["ideas"] is not initial["ideas"]
        detached["ideas"][0]["title"] = "Nueva redacción"
        detached["semantic_generation"]["status"] = "ok"

    monkeypatch.setattr(actions, "_enhance_packet_async", enrich)
    actions._launch_generation_enhancement(window, initial)
    worker = held_workers[-1][1]
    result = worker.fn()
    assert initial["ideas"][0]["title"] == "Original"
    actions.on_nueva_idea_no_dialog(window, "B: ajustar horarios")
    worker.signals.done.emit(result)
    assert window.problem == "B: ajustar horarios"
    assert window.packet is None
    assert initial["ideas"][0]["title"] == "Original"


def test_deterministic_history_replaces_invention_before_saving_to_sqlite(
    window, monkeypatch,
):
    from criba.ui import dialogs

    query = "B: reducir sobrantes de pan"
    actions.on_nueva_idea_no_dialog(window, "A: organizar reparto")
    window.invent_sheet = {"query": "A: organizar reparto", "entries": []}
    window.candidates.raw_output.setPlainText("Ficha A, no se debe conservar")
    historical = actions._generate_criba_packet(query)
    monkeypatch.setattr(dialogs, "show_history", lambda _w: {"packet": historical})
    actions.on_historial(window)
    assert window.problem == query and window.packet is historical
    assert window.invent_sheet is None
    assert "Ficha A" not in window.candidates.raw_output.toPlainText()
    actions.on_guardar(window)
    assert len(window.saved_ids) == 1
    row = window.store.get(next(iter(window.saved_ids)))
    assert row["query"] == query and row["packet"]["original_query"] == query


def test_explicit_missing_candidate_does_not_export_first_idea():
    win = SimpleNamespace(
        _ctx=SimpleNamespace(selected_candidate_id="removed"),
        packet={"innovation": {"ideas": [{"id": "present"}]}},
    )
    assert actions._selected_idea(win) is None
    win._ctx.selected_candidate_id = None
    assert actions._selected_idea(win) == {"id": "present"}


def test_shadow_close_invalidates_queued_work(window, held_workers, monkeypatch):
    actions.on_nueva_idea_no_dialog(window, "A: cambiar horario sin presentar resultado")
    actions.on_generar(window)
    worker = held_workers[-1][1]
    monkeypatch.setattr(actions, "_on_generated", lambda *_: pytest.fail("Window closed."))
    window.close()
    worker.signals.done.emit({"packet": "late"})
    assert getattr(window, "_cbs_view_work", None) is None


def test_supra_health_does_not_overwrite_candidate_or_apply_stale_answer(window, held_workers):
    title = window.content_label.text()
    subtitle = window.content_sub.text()
    actions.on_supra(window)
    first = held_workers[-1][1]
    actions.on_supra(window)
    second = held_workers[-1][1]
    good = {
        "health": {
            "status": "healthy",
            "service": "supra-agentic-taskmaster",
            "version": "1.0.0",
            "storage": {
                "mode": "CONFIGURED_FILESYSTEM",
                "durability": "depends-on-configured-filesystem",
            },
        }
    }
    first.signals.done.emit(good)
    assert "comprobando" in window.right_panel.supra_health_status.text()
    second.signals.done.emit(good)
    text = window.right_panel.supra_health_status.text()
    assert "saludable" in text
    assert "CONFIGURED_FILESYSTEM" in text
    assert "depends-on-configured-filesystem" in text
    assert window.content_label.text() == title
    assert window.content_sub.text() == subtitle


def test_supra_health_declares_missing_storage_instead_of_assuming_durable(
    window, held_workers,
):
    actions.on_supra(window)
    worker = held_workers[-1][1]
    worker.signals.done.emit(
        {"health": {"status": "healthy", "service": "supra-agentic-taskmaster"}}
    )
    text = window.right_panel.supra_health_status.text()
    assert "saludable" in text
    assert "almacenamiento no declarado" in text


def test_supra_health_rejects_a_different_service_identity(window, monkeypatch):
    errors = []
    monkeypatch.setattr(
        actions, "show_error", lambda _win, title, message: errors.append((title, message))
    )
    actions._on_supra_health(
        window, {"health": {"status": "healthy", "service": "otro-servicio"}}
    )
    assert errors and errors[0][0] == "SUPRA"
    assert "no confirmada" in window.right_panel.supra_health_status.text()


def test_cancelled_operation_drops_late_progress_but_can_deliver_its_terminal(
    window, held_workers,
):
    called = []
    ticket = actions._begin_criba_view_work(window, "interpret")
    worker = actions.Worker(lambda: {"ok": True})
    actions._launch_criba_view_work(
        window, ticket, worker, lambda v: called.append("done"),
        lambda v: called.append("fail"), lambda v: called.append("progress"),
    )
    actions.on_cancel_inventar(window)
    assert ticket.cancel.is_set()
    worker.signals.progress.emit({"completed": 1})
    worker.signals.done.emit({"partial": True})
    assert called == ["done"]


def test_bad_archived_packet_does_not_replace_valid_session(window, monkeypatch):
    from criba.ui import dialogs

    actions.on_nueva_idea_no_dialog(window, "A: cierre de tienda")
    original = actions._generate_criba_packet(window.problem)
    window.packet = original
    monkeypatch.setattr(dialogs, "show_history", lambda _w: {
        "packet": {"original_query": "B: historial truncado", "innovation": {"ideas": []}},
    })
    messages = []
    monkeypatch.setattr(actions, "show_error", lambda _w, _title, msg: messages.append(msg))
    actions.on_historial(window)
    assert window.packet is original and window.problem.startswith("A:")
    assert messages


def test_new_session_clears_previous_visible_ranking_and_supra_status(window):
    actions.on_nueva_idea_no_dialog(window, "A: comparar jornadas")
    window.packet = actions._generate_criba_packet(window.problem)
    actions._on_evaluated(window, actions._build_ranking_rows(window.packet))
    assert window.candidates.model.rowCount() > 0
    window.right_panel.supra_result_status.setText("Recibo A")
    actions.on_nueva_idea_no_dialog(window, "B: comparar turnos")
    assert window.candidates.model.rowCount() == 0
    assert window._ctx.selected_candidate_id is None
    assert "Recibo A" not in window.right_panel.supra_result_status.text()


def test_save_rejects_sheet_from_other_problem_even_if_present(window, monkeypatch):
    actions.on_nueva_idea_no_dialog(window, "B: vigente")
    window.invent_sheet = {"query": "A: otro", "entries": []}
    monkeypatch.setattr(window.store, "save_invention",
                        lambda *_a, **_kw: pytest.fail("No debe guardar una ficha ajena"))
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _w, _title, msg: errors.append(msg))
    actions.on_guardar(window)
    assert errors and not window.saved_ids


def test_vertical_retry_reuses_project_after_uncertain_terminal(
    window, held_workers, monkeypatch, tmp_path,
):
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    actions.on_nueva_idea_no_dialog(window, "A: conservar el mismo intento de planificación")
    window.packet = actions._generate_criba_packet(window.problem)
    actions.on_supra_vertical(window)
    assert len(held_workers) == 1
    original = window._supra_vertical_context["project_id"]
    held_workers[0][1].signals.fail.emit("respuesta de transporte incierta")
    assert not window._supra_vertical_running
    actions.on_supra_vertical(window)
    assert len(held_workers) == 2  # one planned POST, one GET-only job
    assert window._supra_vertical_context["project_id"] == original
    assert "sin reenviar" in window.refs["ideaSummary"].text()


def test_enrichment_success_publishes_status_for_current_packet(window, monkeypatch, held_workers):
    initial = {"innovation": {"ideas": [{"title": "Original"}]},
               "semantic_generation": {"status": "pending"}}
    actions.on_nueva_idea_no_dialog(window, "Dar visibilidad al estado del enriquecimiento")
    window.packet = initial

    def fake_enrich(value):
        value["innovation"]["ideas"][0]["title"] = "Una redacción de fixture"
        value["semantic_generation"] = {"status": "ok", "enhanced_count": 1, "model": "fixture"}

    monkeypatch.setattr(actions, "_enhance_packet_async", fake_enrich)
    actions._launch_generation_enhancement(window, initial)
    held_workers[-1][1].run()
    assert window.packet is not initial
    assert window.packet["semantic_generation"]["status"] == "ok"
    assert window.packet["innovation"]["ideas"][0]["title"] == "Una redacción de fixture"
    assert initial["innovation"]["ideas"][0]["title"] == "Original"


def test_delayed_evaluate_does_not_replace_restored_history(window, held_workers, monkeypatch):
    from criba.ui import dialogs

    actions.on_nueva_idea_no_dialog(window, "A: cambiar turno de panadería")
    window.packet = actions._generate_criba_packet(window.problem)
    actions.on_evaluar(window)
    old = held_workers[-1][1]
    packet_b = actions._generate_criba_packet("B: congelar el inventario de pan")
    monkeypatch.setattr(dialogs, "show_history", lambda _w: {"packet": packet_b})
    actions.on_historial(window)
    rows_b = window.refs["rankingModel"].rowCount()
    assert window.packet is packet_b and rows_b > 0
    old.signals.done.emit([])
    old.signals.fail.emit("resultado tardío A")
    assert window.packet is packet_b and window.refs["rankingModel"].rowCount() == rows_b
    assert not window.errorBanner.isVisibleTo(window)


def test_history_read_failure_preserves_the_active_packet(window, monkeypatch):
    import sqlite3

    from criba.ui import dialogs

    def cant_read(_w):
        raise sqlite3.OperationalError("simulated failure")

    actions.on_nueva_idea_no_dialog(window, "Conservar el turno confirmado")
    packet = window.packet = actions._generate_criba_packet(window.problem)
    monkeypatch.setattr(dialogs, "show_history", cant_read)
    actions.on_historial(window)
    assert window.packet is packet
    assert window.errorBanner.isVisibleTo(window)
    assert "archivo de sesiones" in window.errorBannerText.text()


def test_vertical_reservation_freezes_optional_rewrite(window, monkeypatch, tmp_path, held_workers):
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    actions.on_nueva_idea_no_dialog(window, "Reducir sobrantes con un horario fijo")
    packet = window.packet = actions._generate_criba_packet(window.problem)

    def fake_enrich(value):
        value["innovation"]["ideas"][0]["title"] = "Una redacción tardía"
        value["semantic_generation"] = {"status": "ok"}

    monkeypatch.setattr(actions, "_enhance_packet_async", fake_enrich)
    actions._launch_generation_enhancement(window, packet)
    enhance = held_workers[-1][1]
    future_packet = enhance.fn()
    actions.on_supra_vertical(window)
    assert window._supra_vertical_running
    enhance.signals.done.emit(future_packet)
    assert window.packet is packet
    assert packet["semantic_generation"] == {"status": "superseded"}
    held_workers[-1][1].signals.fail.emit("respuesta de transporte incierta")
    assert not window._supra_vertical_running
    assert "NO CONFIRMADA" in window.refs["ideaSummary"].text()


def test_real_header_rejects_blank_and_keeps_same_problem_intact(window, qtbot):
    from PySide6.QtCore import Qt

    query = "Conservar el turno confirmado"
    actions.on_nueva_idea_no_dialog(window, query)
    packet = window.packet = actions._generate_criba_packet(query)
    editor = window.header.problem_input
    editor.setText(query)
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    assert window.packet is packet and not window.errorBanner.isVisibleTo(window)

    editor.setText("   ")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    assert window.problem == query and editor.text() == query
    assert window.packet is packet and window.errorBanner.isVisibleTo(window)
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    assert window.packet is packet and not window.errorBanner.isVisibleTo(window)


def test_unrenderable_archived_invention_does_not_clear_current_session(window, monkeypatch):
    from criba.ui import dialogs

    query = "Conservar el turno confirmado"
    actions.on_nueva_idea_no_dialog(window, query)
    packet = window.packet = actions._generate_criba_packet(query)
    broken = {"kind": "invention_sheet", "selected_index": 0, "sheet": {
        "query": "Otro turno", "entries": [{"candidate_id": "valid-identity",
            "estado_interpretacion": "PROPUESTA", "hipotesis": "H", "mecanismo": "M"}],
    }}
    monkeypatch.setattr(dialogs, "show_history", lambda _w: {"packet": broken})
    actions.on_historial(window)
    assert window.packet is packet and window.problem == query
    assert window.errorBanner.isVisibleTo(window)
