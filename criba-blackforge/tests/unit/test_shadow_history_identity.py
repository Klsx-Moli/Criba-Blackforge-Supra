"""New actual Qt controls → actual deterministic CRIBA workers → SQLite → reopen."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

SHADOW_UI = Path(__file__).resolve().parents[2] / "shadow_ui"
if str(SHADOW_UI) not in sys.path:
    sys.path.insert(0, str(SHADOW_UI))

from criba.ui import actions  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTextEdit,
)
from shadow_window import ShadowWindow  # noqa: E402


def click(qtbot, widget):
    assert widget.isEnabled() and widget.isVisible(), widget.objectName()
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton)


def with_modal(qtbot, opener, title, action):
    app = QApplication.instance()
    errors = []
    calls = []

    def drive():
        try:
            dialog = app.activeModalWidget()
            assert isinstance(dialog, QDialog)
            assert dialog.windowTitle() == title, dialog.windowTitle()
            calls.append(title)
            action(dialog)
        except Exception as exc:
            errors.append(exc)
            for widget in app.topLevelWidgets():
                if isinstance(widget, QDialog) and widget.isVisible():
                    widget.reject()

    QTimer.singleShot(40, drive)
    click(qtbot, opener)
    if errors:
        raise errors[0]
    assert calls == [title]


def define(qtbot, win, text, *, cancel=False):
    def act(dialog):
        if cancel:
            qtbot.keyClick(dialog, Qt.Key.Key_Escape)
            return
        editor = dialog.findChild(QTextEdit, "problemEditor")
        assert editor and editor.hasFocus()
        qtbot.keyClicks(editor, text)
        qtbot.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)

    with_modal(qtbot, win.topcards.btn_nueva, "Nueva idea — Problema base", act)


def load(qtbot, win, *, id_=None, empty=False, reject=False):
    warnings = []

    def act(dialog):
        list_widget = dialog.findChild(QListWidget)
        if empty:
            assert list_widget is None
            assert any(
                "Aún no hay ideas guardadas" in v.text() for v in dialog.findChildren(QLabel)
            )
            qtbot.keyClick(dialog, Qt.Key.Key_Escape)
            return
        assert list_widget is not None
        row = next(
            idx
            for idx in range(list_widget.count())
            if list_widget.item(idx).data(Qt.ItemDataRole.UserRole) == id_
        )
        target = list_widget.item(row)
        qtbot.mouseClick(
            list_widget.viewport(),
            Qt.MouseButton.LeftButton,
            pos=list_widget.visualItemRect(target).center(),
        )
        assert list_widget.currentItem() is target
        btn = next(
            x for x in dialog.findChildren(QPushButton) if x.text() == "Cargar como idea activa"
        )
        if reject:

            def confirm():
                error = QApplication.instance().activeModalWidget()
                if (
                    isinstance(error, QMessageBox)
                    and error.windowTitle() == "Historial no verificable"
                ):
                    warnings.append(error.windowTitle())
                    error.accept()
                    dialog.reject()

            QTimer.singleShot(40, confirm)
        click(qtbot, btn)

    with_modal(qtbot, win.sidebar.buttons["navHistorial"], "Historial de ideas", act)
    assert bool(warnings) == reject


def build(qtbot, win):
    click(qtbot, win.topcards.btn_gen)
    qtbot.waitUntil(lambda: isinstance(win.packet, dict) and not win._live_workers, timeout=15000)
    chosen = win.packet
    click(qtbot, win.topcards.btn_eval)
    qtbot.waitUntil(
        lambda: win.candidates.model.rowCount() > 0 and not win._live_workers, timeout=15000
    )
    assert win.packet is chosen
    return chosen


def store_read(db):
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        assert con.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        return con.execute(
            "SELECT id, query, query_hash, packet_json FROM sessions ORDER BY id"
        ).fetchall()
    finally:
        con.close()


def window(qtbot, db):
    win = ShadowWindow(database=str(db))
    qtbot.addWidget(win)
    win.resize(1400, 900)
    win.show()
    qtbot.waitUntil(win.isVisible)
    return win


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    for var, name in (
        ("CRIBASHADOW_HOME", "profile"),
        ("LOCALAPPDATA", "local"),
        ("APPDATA", "roaming"),
        ("CRIBA_MODEL_CONFIG", "empty-models.json"),
    ):
        monkeypatch.setenv(var, str(tmp_path / name))
    monkeypatch.setenv("CRIBA_CATALOG_OFFLINE", "1")
    monkeypatch.setenv("CRIBA_INVENTAR_OFFLINE", "1")
    monkeypatch.setenv("SUPRA_USE_MODEL", "false")


def test_actual_modal_generate_evaluate_save_restart_read_a_b_and_other_db(
    qtbot, tmp_path, isolated_env
):
    db = tmp_path / "first.sqlite3"
    other = tmp_path / "other.sqlite3"
    a = "A ordenar cajas de devoluciones del almacen"
    b = "B reducir desperdicio de pan del mostrador"

    win = window(qtbot, db)
    load(qtbot, win, empty=True)
    define(qtbot, win, a)
    assert win.problem == a and win.packet is None
    pa = build(qtbot, win)
    assert pa["original_query"] == a
    assert win.candidates.view.currentIndex().isValid()
    click(qtbot, win.candidates.save_idea)
    define(qtbot, win, "", cancel=True)
    assert win.problem == a and win.packet is pa

    define(qtbot, win, b)
    assert win.problem == b and win.packet is None and win.invent_sheet is None
    assert win.candidates.model.rowCount() == 0
    assert not win.candidates.view.currentIndex().isValid()
    assert not win.candidates.save_idea.isEnabled()
    assert not win.candidates.supra_output.toPlainText()
    pb = build(qtbot, win)
    assert pb["original_query"] == b and pb["activation_id"] != pa["activation_id"]
    click(qtbot, win.candidates.save_idea)
    win.close()
    records = store_read(db)
    assert len(records) == 2
    for id_, query, query_hash, data in records:
        assert query_hash == hashlib.sha256(query.encode()).hexdigest()
        assert json.loads(data)["activation_id"] == id_
        assert json.loads(data)["original_query"] == query
    assert sorted(x[1] for x in records) == sorted((a, b))

    reopened = window(qtbot, db)
    assert reopened.problem == "" and reopened.packet is None
    load(qtbot, reopened, id_=pa["activation_id"])
    assert reopened.problem == a and reopened.packet["activation_id"] == pa["activation_id"]
    assert not reopened.candidates.save_idea.isEnabled()
    click(qtbot, reopened.topcards.btn_eval)
    qtbot.waitUntil(lambda: not reopened._live_workers, timeout=15000)
    assert not reopened.candidates.save_idea.isEnabled()
    load(qtbot, reopened, id_=pb["activation_id"])
    assert reopened.problem == b and reopened.packet["activation_id"] == pb["activation_id"]
    assert store_read(db) == records
    reopened.close()

    different = window(qtbot, other)
    load(qtbot, different, empty=True)
    assert store_read(other) == []
    assert store_read(db) == records
    different.close()


def test_corrupt_sqlite_packet_does_not_replace_current_candidate(qtbot, tmp_path, isolated_env):
    db = tmp_path / "forensic.sqlite3"
    win = window(qtbot, db)
    define(qtbot, win, "Archive cajas de embalaje reutilizable")
    saved = build(qtbot, win)
    click(qtbot, win.candidates.save_idea)

    define(qtbot, win, "Actual organizar turnos de una biblioteca escolar")
    active = build(qtbot, win)
    with sqlite3.connect(db) as con:
        con.execute(
            "UPDATE sessions SET packet_json=? WHERE id=?", ('{"broken":', saved["activation_id"])
        )
    before = store_read(db)
    load(qtbot, win, id_=saved["activation_id"], reject=True)
    assert win.packet is active and win.problem == active["original_query"]
    assert store_read(db) == before
    win.close()


def test_different_valid_cri_packet_in_archived_row_does_not_replace_active_window(
    qtbot, tmp_path, isolated_env
):
    db = tmp_path / "mismatch.sqlite3"
    win = window(qtbot, db)
    define(qtbot, win, "Archive cajas de embalaje reutilizable")
    saved = build(qtbot, win)
    click(qtbot, win.candidates.save_idea)

    define(qtbot, win, "Distinto organizar turnos de una biblioteca escolar")
    other = build(qtbot, win)
    with sqlite3.connect(db) as con:
        con.execute(
            "UPDATE sessions SET packet_json=? WHERE id=?",
            (json.dumps(other, ensure_ascii=False), saved["activation_id"]),
        )
    define(qtbot, win, "Actual reducir ruido del comedor escolar")
    current = build(qtbot, win)
    before = store_read(db)
    load(qtbot, win, id_=saved["activation_id"], reject=True)
    assert win.packet is current and win.problem == current["original_query"]
    assert store_read(db) == before
    win.close()


def test_altered_view_of_verified_archive_is_conflict_not_noop_or_overwrite(
    qtbot, tmp_path, isolated_env
):
    db = tmp_path / "changed-view.sqlite3"
    win = window(qtbot, db)
    define(qtbot, win, "Archive cajas de embalaje reutilizable")
    saved = build(qtbot, win)
    click(qtbot, win.candidates.save_idea)
    load(qtbot, win, id_=saved["activation_id"])
    before = store_read(db)
    assert not win.candidates.save_idea.isEnabled()
    actions.on_guardar(win)  # Test a repeated callback queued before the button disabled.
    assert not win.errorBanner.isVisibleTo(win)
    assert store_read(db) == before

    win.packet["metrics"]["divergence"] = 727
    actions.on_guardar(win)
    assert win.errorBanner.isVisibleTo(win)
    assert "histórica" in win.errorBannerText.text()
    assert "UNIQUE" not in win.errorBannerText.text()
    assert store_read(db) == before
    win.close()


@pytest.mark.parametrize(
    "change",
    [{"id": "mismatch"}, {"query": "different"}, {"query_hash": "wrong"}, {"current_id": "wrong"}],
)
def test_archive_row_identity_invariants(change):
    from criba.ui.dialogs import criba_history_fingerprint, verify_criba_history

    packet = {
        "activation_id": "act_TEST",
        "original_query": "Synthetic actual objective",
        "selected_current": {"id": "current_1"},
    }
    row = {
        "id": packet["activation_id"],
        "query": packet["original_query"],
        "query_hash": hashlib.sha256(packet["original_query"].encode()).hexdigest(),
        "current_id": packet["selected_current"]["id"],
        "packet": packet,
    }
    assert verify_criba_history(row) == (row["id"], criba_history_fingerprint(packet))
    with pytest.raises(ValueError, match="Identidad"):
        verify_criba_history(row | change)
