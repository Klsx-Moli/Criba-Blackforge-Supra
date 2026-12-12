"""Packaged History acceptance over deterministic CRIBA and an isolated SQLite file."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QListWidget, QMessageBox, QPushButton
from shadow_bundle_probe import BundleProbe

HISTORY_QUERY = "Organizar la entrega de libros usados para la biblioteca escolar."
BAD_ID = "history-probe-mismatched-identity"
BAD_QUERY = "Historial de prueba: la consulta ajena no debe activarse."


def _digest(packet_json: str) -> str:
    return hashlib.sha256(packet_json.encode("utf-8")).hexdigest()


class HistoryBundleProbe(BundleProbe):
    """Two process phases. All fixtures and database reads are independently scoped."""

    def _database(self) -> Path:
        root = self.home.resolve(strict=True)
        path = self.home / "criba.sqlite3"
        if path.is_symlink() or Path(self.window.store.path).resolve() != root / path.name:
            raise RuntimeError("History probe requires the canonical isolated database")
        return path

    def _rows(self) -> list[tuple[str, str, str]]:
        uri = self._database().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("History probe database did not pass SQLite quick_check")
            return db.execute(
                "SELECT id, query, packet_json FROM sessions ORDER BY id"
            ).fetchall()

    def begin(self) -> None:
        try:
            from criba.model_config import load_model_settings, model_config_path

            configured = model_config_path()
            if (not configured.resolve().is_relative_to(self.home.resolve())
                    or load_model_settings(configured).enabled):
                raise RuntimeError("History probe requires isolated, model-disabled profiles")
            self.report["app"] = "PACKAGED_EXE" if getattr(sys, "frozen", False) else "SOURCE"
            self.report["transport"] = "NO_PROVIDER_SQLITE_LOCAL"
            self.report["acceptance_surface"] = "Qt widgets with real connected actions"
            self.report["model_calls"] = "DETERMINISTIC_NO_MODEL"
            if self.mode == "history-reopen":
                self._reopen()
                return
            if self._rows():
                raise RuntimeError("The save probe requires an empty isolated history")
            if self.window.problem or self.window.packet is not None:
                raise RuntimeError("The save probe requires a fresh session")
            header = self.window.header.problem_input
            header.setText(HISTORY_QUERY)
            header.returnPressed.emit()
            if self.window.problem != HISTORY_QUERY:
                raise RuntimeError("Shadow header didn't set the real problem")
            self.stage = "GENERATE"
            self._click(self.window.topcards.btn_gen)
            self.timer.start()
        except Exception as exc:
            self.fail(exc)

    def _click(self, button: QPushButton) -> None:
        if not button.isVisibleTo(self.window) or not button.isEnabled():
            raise RuntimeError(f"History path control unavailable: {button.objectName()}")
        button.click()

    def poll(self) -> None:
        try:
            if time.monotonic() - self.started > 25:
                raise TimeoutError(f"History probe timed out in {self.stage}")
            win = self.window
            if win.errorBanner.isVisibleTo(win):
                raise RuntimeError(f"Unexpected user-visible error in {self.stage}")
            if win._live_workers:
                return
            if self.stage == "GENERATE":
                if win.packet is None or not win.packet.get("innovation", {}).get("ideas"):
                    raise RuntimeError("Deterministic CRIBA did not produce ideas")
                self.stage = "EVALUATE"
                self._click(win.topcards.btn_eval)
            elif self.stage == "EVALUATE":
                if win.candidates.model.rowCount() < 1:
                    raise RuntimeError("Evaluation was not rendered")
                self._start_locked_save()
            elif self.stage == "SAVE":
                self._check_save()
        except Exception as exc:
            self.fail(exc)

    def _start_locked_save(self) -> None:
        # The independent holder auto-releases even if the GUI regresses or exits.
        database = self._database()
        ready = Event()
        self.writer_released = Event()
        self.writer_errors: list[str] = []

        def hold() -> None:
            try:
                with closing(sqlite3.connect(database, timeout=1.0)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    ready.set()
                    time.sleep(1.2)
                    db.rollback()
            except sqlite3.Error as exc:
                self.writer_errors.append(str(exc))
            finally:
                ready.set()
                self.writer_released.set()

        Thread(target=hold, daemon=True).start()
        if not ready.wait(2.0) or self.writer_errors or self.writer_released.is_set():
            raise RuntimeError("History writer lock was not held")
        self.ident = self.window.packet["activation_id"]
        self.stage = "SAVE"
        self.timer_observed_s: float | None = None
        self.save_started = time.monotonic()

        def sample() -> None:
            if not self.writer_released.is_set():
                self.timer_observed_s = time.monotonic() - self.save_started

        QTimer.singleShot(40, sample)
        self._click(self.window.candidates.save_idea)
        self.click_return_s = time.monotonic() - self.save_started
        if self.click_return_s >= 0.6 or self.ident in self.window.saved_ids:
            raise RuntimeError("Save click blocked Qt or acknowledged an uncommitted row")
        progress = self.app.activeModalWidget()
        if not isinstance(progress, QDialog) or progress.parent() is not self.window:
            raise RuntimeError("Saving did not expose a user-visible progress dialog")
        if self._rows():
            raise RuntimeError("SQLite row appeared while its writer was locked")

    def _check_save(self) -> None:
        rows = self._rows()
        if self.writer_errors or len(rows) != 1 or rows[0][:2] != (self.ident, HISTORY_QUERY):
            raise RuntimeError("The save did not persist exactly one data row")
        packet = json.loads(rows[0][2])
        if (packet["activation_id"] != self.ident or self.ident not in self.window.saved_ids
                or self.window.candidates.save_idea.isEnabled()):
            raise RuntimeError("Persisted packet, visual acknowledgement and button disagree")
        if self.timer_observed_s is None or self.timer_observed_s >= 0.6:
            raise RuntimeError("Qt heartbeat did not run during the actual SQLite contention")
        self.report.update(
            status="BUNDLED_HISTORY-SAVE_PASS",
            session_id=self.ident,
            query=HISTORY_QUERY,
            packet_sha256=_digest(rows[0][2]),
            click_return_s=round(self.click_return_s, 3),
            timer_in_writer_lock_s=round(self.timer_observed_s, 3),
            rows=1,
        )
        self.screenshot("saved")
        self.finish(0)

    def _choose(self, ident: str, *, reject: bool = False) -> None:
        errors: list[Exception] = []
        observed: list[str] = []

        def drive() -> None:
            history = self.app.activeModalWidget()
            if not isinstance(history, QDialog):
                errors.append(RuntimeError("History button didn't open its dialog"))
                return
            try:
                if history.parent() is not self.window:
                    raise RuntimeError("History modal doesn't belong to the app window")
                listing = history.findChild(QListWidget)
                index = next(
                    i for i in range(listing.count())
                    if listing.item(i).data(Qt.ItemDataRole.UserRole) == ident
                )
                listing.setCurrentRow(index)
                button = next(b for b in history.findChildren(QPushButton)
                              if b.text() == "Cargar como idea activa")
                if reject:
                    def acknowledge() -> None:
                        message = self.app.activeModalWidget()
                        if isinstance(message, QMessageBox) and message.parent() is history:
                            if (message.windowTitle() == "Historial no verificable"
                                    and "Identidad" in message.text()):
                                observed.append(message.windowTitle())
                            message.accept()
                        if history.isVisible():
                            history.reject()
                    QTimer.singleShot(60, acknowledge)
                self._click(button)
            except Exception as exc:
                errors.append(exc)
                history.reject()

        QTimer.singleShot(0, drive)
        self._click(self.window.sidebar.buttons["navHistorial"])
        if errors:
            raise errors[0]
        if bool(observed) != reject:
            raise RuntimeError("Expected mismatch warning was not shown")
        if reject:
            self.report["mismatch_warning"] = observed[0]

    def _reopen(self) -> None:
        self.stage = "REOPEN"
        original = json.loads((self.directory / "history-save-report.json").read_text("utf-8"))
        ident = original.get("session_id")
        before = self._rows()
        indexed = {row[0]: row[1:] for row in before}
        healthy = indexed.get(ident)
        if (original.get("status") != "BUNDLED_HISTORY-SAVE_PASS" or len(before) != 2
                or healthy is None or healthy[0] != HISTORY_QUERY
                or original.get("packet_sha256") != _digest(healthy[1])
                or indexed.get(BAD_ID) != (BAD_QUERY, healthy[1])):
            raise RuntimeError("Reopen requires exact healthy row and synthetic mismatch")
        if self.window.problem or self.window.packet is not None:
            raise RuntimeError("Reopen phase must start a fresh process/session")
        self._choose(ident)
        restored = self.window.packet
        if (restored != json.loads(healthy[1]) or self.window.problem != HISTORY_QUERY
                or self.window.candidates.save_idea.isEnabled()):
            raise RuntimeError("History did not restore the saved packet as an immutable record")
        self._choose(BAD_ID, reject=True)
        if self.window.packet is not restored or self.window.problem != HISTORY_QUERY:
            raise RuntimeError("Mismatched archive replaced the active session")
        if self._rows() != before:
            raise RuntimeError("History attempted to mutate durable data on read")
        self.report.update(
            status="BUNDLED_HISTORY-REOPEN_PASS", session_id=ident, query=HISTORY_QUERY,
            packet_sha256=original["packet_sha256"], restored_after_new_process=True,
            same_snapshot_save_disabled=True, rows_unchanged=True, mismatch_rejected=True,
        )
        self.screenshot("restored")
        self.finish(0)
