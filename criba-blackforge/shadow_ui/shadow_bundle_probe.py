"""Opt-in bundled Windows acceptance probe.

Runs only in an isolated temporary profile via verify_shadow_windows.py.
Exercises *packaged* Qt widgets, real deterministic CRIBA, HTTP SUPRA,
disk state and a second process restore. Never uses a mocked transport,
pretends a screenshot is a human visual review, or activates BLACKFORGE.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import tempfile
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QImage

PROBLEM = "Reducir errores de registros de almacén sin aumentar tiempos de inspección."
MAX_RUNTIME_S = 150.0
SOURCE_FIXTURE_QUERY = "Organizar la rampa de un almacén de prueba."
TRIZ_PROBLEM = "Reducir el peso de una caja reutilizable sin perder rigidez."
TRIZ_INPUT = {"principle_numbers": [23, 3], "tradeoff": {
    "improve": "Reducir peso", "protect": "Conservar rigidez",
}}


def drive_triz_sidebar(window: Any) -> dict[str, Any]:
    """Exercise the real modal and return the JSON that the user sees."""
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton, QTextEdit

    app = QApplication.instance()
    if app is None:
        raise RuntimeError("Modal probe requires a Qt application")
    sidebar = window.sidebar.buttons["navTecnicas"]
    if not (sidebar.isVisibleTo(window) and sidebar.isEnabled()):
        raise RuntimeError("Técnicas is unavailable")
    observed: dict[str, Any] = {}
    errors: list[Exception] = []
    drive = QTimer(window)
    drive.setSingleShot(True)

    def visit() -> None:
        dialog = app.activeModalWidget()
        if dialog is None:
            errors.append(RuntimeError("Técnicas did not open a modal"))
            return
        try:
            if dialog.parent() is not window:
                raise RuntimeError("Técnicas modal does not belong to Shadow")
            picker = dialog.findChild(QComboBox)
            index = picker.findData("T057")
            if index < 0 or picker.findData("T058") != -1:
                raise RuntimeError("Unexpected TRIZ canon exposure")
            picker.setCurrentIndex(index)
            entry = next(x for x in dialog.findChildren(QLineEdit)
                         if x.placeholderText().startswith("Problema/entrada"))
            entry.setText(TRIZ_PROBLEM)
            output, params = dialog.findChildren(QTextEdit)
            run = next(x for x in dialog.findChildren(QPushButton)
                       if x.text() == "Ejecutar técnica")
            params.setPlainText(json.dumps(TRIZ_INPUT, ensure_ascii=False))
            run.click()
            observed["rendered"] = json.loads(output.toPlainText())
            params.setPlainText("null")
            run.click()
            observed["invalid_message"] = output.toPlainText()
        except (AttributeError, StopIteration, TypeError, ValueError, RuntimeError) as exc:
            errors.append(exc)
        finally:
            dialog.close()

    drive.timeout.connect(visit)
    drive.start(0)
    try:
        sidebar.click()
    finally:
        drive.stop()
        drive.deleteLater()
    if errors:
        raise RuntimeError("Packaged TRIZ modal failed") from errors[0]
    if not observed or sidebar.isChecked():
        raise RuntimeError("Técnicas panel did not complete its real interaction")
    return observed



def verify_rendered_image(
    window: Any, destination: Path, min_colors: int = 14
) -> dict[str, Any]:
    """Widget painting evidence; never a claim of physical desktop visibility."""
    window.repaint()
    picture = window.grab()
    if picture.isNull() or picture.width() < 900 or picture.height() < 600:
        raise RuntimeError("Qt did not paint an adequately sized main window")
    image = picture.toImage().convertToFormat(QImage.Format.Format_RGB32)
    colors: set[int] = set()
    for row in range(5, image.height(), max(1, image.height() // 17)):
        for col in range(5, image.width(), max(1, image.width() // 31)):
            colors.add(int(image.pixel(col, row)))
    if len(colors) < min_colors:
        raise RuntimeError(f"Screen surface looks blank or monotone ({len(colors)} sampled colors)")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not picture.save(str(destination), "PNG"):
        raise RuntimeError("Qt grab PNG could not be written")
    payload = destination.read_bytes()
    if len(payload) < 10000:
        raise RuntimeError(f"Suspiciously small Qt screenshot ({len(payload)} bytes)")
    return {
        "source": "QWidget.grab (Qt paint buffer, not independent screen capture)",
        "width": picture.width(), "height": picture.height(),
        "sampled_distinct_colors": len(colors),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
        "desktop_visual_acceptance": "NOT_VERIFIED",
    }


def restored_provenance_is_honest(summary: str) -> bool:
    """Accept a disk GET OR a truthful cache GET with the durable copy checked.

    SUPRA's LIST can warm the cache before the subsequent GET during reload;
    after restart the authoritative path is still tested against the disk
    artifact. Reject claims that mislabel cache as direct disk provenance.
    """
    if "Resultado PREVIO recuperado mediante GET" not in summary:
        return False
    if "la caché del proceso SUPRA" in summary:
        return "copia durable verificada contra la caché" in summary
    if "el estado persistido" in summary:
        return "copia durable verificada desde el artefacto" in summary
    return False


def _read_project(endpoint: str, project_id: str) -> dict[str, Any]:
    # Independent acceptance readback must contact the local artifact service
    # directly, not a redirected service or an environment-configured proxy.
    try:
        parsed = urllib.parse.urlsplit(endpoint)
        port = parsed.port
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or port is None
            or not 1 <= port <= 65535
        ):
            raise ValueError("not a local HTTP endpoint")
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", project_id) is None:
            raise ValueError("invalid project ID")
    except ValueError as exc:
        raise RuntimeError("Invalid local SUPRA readback target") from exc

    path = "/api/v1/projects/" + project_id + "?artifact_only=true"
    connection = http.client.HTTPConnection(parsed.hostname, port, timeout=8)
    try:
        connection.request("GET", path, headers={"Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"SUPRA read returned {response.status}")
            # This probe uses a small synthetic dossier, not an unlimited stream.
            limit = 16 * 1024 * 1024
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeError("SUPRA readback exceeds the probe response limit")
            payload = json.loads(raw)
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError("SUPRA readback transport failed") from exc
    finally:
        connection.close()
    if not isinstance(payload, dict) or not isinstance(payload.get("posture"), dict):
        raise RuntimeError("SUPRA GET did not return project posture")
    if (
        payload.get("project_id") != project_id
        or payload["posture"].get("project_id") != project_id
        or payload.get("artifact_read_contract") != "supra-artifact-read/1"
        or payload.get("status_source") != "PERSISTED_STATE"
        or payload.get("persisted_artifact_status") != "VERIFIED_FROM_ARTIFACT"
        or payload.get("persisted_artifact_error_kind") is not None
    ):
        raise RuntimeError("SUPRA GET did not confirm the requested durable artifact")
    return payload


class BundleProbe(QObject):
    def __init__(self, app: Any, window: Any, home: Path, mode: str) -> None:
        super().__init__(window)
        self.app, self.window, self.home, self.mode = app, window, home, mode
        self.stage = "START"
        self.started = time.monotonic()
        self.report: dict[str, Any] = {
            "mode": mode, "status": "IN_PROGRESS",
            "transport": "REAL_HTTP", "app": "PACKAGED_EXE",
            "model_calls": "NONE_REQUIRED", "scientific_advantage": "NOT_ESTABLISHED",
            "desktop_visual_acceptance": "NOT_VERIFIED",
        }
        self.directory = home / "bundle-verification"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.timer = QTimer(self)
        self.timer.setInterval(180)
        self.timer.timeout.connect(self.poll)
        QTimer.singleShot(350, self.begin)

    def screenshot(self, kind: str) -> None:
        self.report[f"image_{kind}"] = verify_rendered_image(
            self.window, self.directory / f"shadow-{self.mode}-{kind}.png"
        )

    def begin(self) -> None:
        try:
            self.screenshot("initial")
            if self.mode == "journey":
                self.window.header.problem_input.setText(PROBLEM)
                self.window.header.problem_input.returnPressed.emit()
                if self.window.problem != PROBLEM:
                    raise RuntimeError("header submit did not update the canonical CRIBA problem")
                if not self.window.topcards.btn_gen.isEnabled():
                    raise RuntimeError(
                        "real Generate button is not enabled after problem submission"
                    )
                self.window.topcards.btn_gen.click()
                self.stage = "GENERATE"
            elif self.mode == "restore":
                self.stage = "RESTORE"
            elif self.mode == "sources":
                self.begin_sources()
            elif self.mode == "techniques":
                self.stage = "TECHNIQUES"
                self.report.update(drive_triz_sidebar(self.window))
                self.report.update(status="BUNDLED_TECHNIQUES_OBSERVED", transport="NONE")
                self.finish(0)
                return
            else:
                raise ValueError("unsupported probe mode")
            self.timer.start()
        except Exception as exc:
            self.fail(exc)

    def poll(self) -> None:
        try:
            if time.monotonic() - self.started > MAX_RUNTIME_S:
                raise TimeoutError(f"Bundle probe timed out in {self.stage}")
            if self.window.errorBanner.isVisibleTo(self.window):
                raise RuntimeError(
                    f"UI error in {self.stage}: {self.window.errorBannerText.text()}"
                )
            if self.stage == "SOURCES":
                self.poll_sources()
            elif self.stage == "GENERATE":
                packet = self.window.packet
                if packet is None or getattr(self.window, "_live_workers", []):
                    return
                ideas = packet.get("innovation", {}).get("ideas", [])
                if not ideas:
                    raise RuntimeError("CRIBA deterministic core generated zero ideas")
                self.report["generated_ideas"] = len(ideas)
                self.screenshot("generated")
                button = self.window.right_panel.supra_e2e
                if not button.isEnabled() or not button.isVisibleTo(self.window):
                    raise RuntimeError("SUPRA dispatch button not active/visible in actual window")
                button.click()
                self.stage = "SUPRA_POST_GET"
            elif self.stage == "SUPRA_POST_GET":
                if getattr(self.window, "_live_workers", []):
                    return
                title = self.window.refs["ideaTitle"].text()
                if not title.startswith("SUPRA astram2"):
                    raise RuntimeError(f"SUPRA button did not render real GET result: {title!r}")
                project_id = title.removeprefix("SUPRA ").strip()
                self.validate_project(project_id, restoring=False)
                self.screenshot("supra")
                self.complete()
            elif self.stage == "RESTORE":
                project_id = os.environ.get("CRIBASHADOW_EXPECTED_PROJECT_ID", "")
                if not project_id:
                    raise RuntimeError("expected project ID missing in isolated restore phase")
                if getattr(self.window, "_live_workers", []):
                    return
                title = self.window.refs["ideaTitle"].text()
                if title != f"SUPRA recuperado · {project_id}":
                    raise RuntimeError(
                        f"Second process did not restore the actual project: {title!r}"
                    )
                summary = self.window.refs["ideaSummary"].text()
                if not restored_provenance_is_honest(summary):
                    raise RuntimeError(f"UI failed to report restored provenance: {summary}")
                self.validate_project(project_id, restoring=True)
                self.screenshot("restored")
                self.complete()
        except Exception as exc:
            self.fail(exc)

    def begin_sources(self) -> None:
        """A missing entry must stay offline even if the click wiring regresses."""
        from criba.intelligence.sources.transport import Transport

        self.source_transport_attempts = 0

        def reject_network(*_args: Any, **_kwargs: Any) -> Any:
            self.source_transport_attempts += 1
            raise RuntimeError("Network disabled in the isolated source probe")

        # Only in the dedicated, isolated EXE process. Never substitute results:
        # source cache, worker, report and document store all remain production.
        Transport._real_sender = staticmethod(reject_network)  # type: ignore[method-assign]
        self.report["transport"] = "CACHE_ONLY_WITH_EGRESS_TRIPWIRE"
        window = self.window
        cards = window.topcards
        window.header.problem_input.setText(SOURCE_FIXTURE_QUERY)
        window.header.problem_input.returnPressed.emit()
        if (
            window.problem != SOURCE_FIXTURE_QUERY
            or cards.sources_profile.currentData() != "general"
            or cards.sources_cache_only.isChecked()
            or not cards.sources_cache_only.isVisibleTo(window)
            or not cards.btn_act.isVisibleTo(window)
        ):
            raise RuntimeError("Unexpected source controls at start of the isolated probe")
        cards.sources_cache_only.click()
        cards.btn_act.click()
        if not window._source_refresh_running:
            raise RuntimeError("Actual source button did not start its refresh")
        self.stage = "SOURCES"

    def poll_sources(self) -> None:
        window = self.window
        if window._source_refresh_running:
            return
        from criba.ui.i18n import t

        report = window.sources_report
        cards = window.topcards
        if (
            not isinstance(report, dict)
            or report.get("offline") is not True
            or report.get("network_acquisition") is not False
            or report.get("state") != "partial"
            or window.sources_updated_at is not None
            or self.source_transport_attempts != 0
            or not cards.sources_cache_only.isChecked()
            or not cards.sources_cache_only.isEnabled()
            or not cards.btn_act.isEnabled()
            or not cards.sources_progress.label.isVisibleTo(window)
            or cards.sources_progress.label.text() != t("sources.partial")
        ):
            raise RuntimeError("Cache-only result was not visibly and honestly reported")
        self.report.update(
            status="BUNDLED_SOURCES_PASS",
            run_id=report.get("run_id"),
            transport_attempts=self.source_transport_attempts,
            visible_partial=True,
        )
        self.screenshot("cache-only")
        self.finish(0)

    def viewport_measurement(self, scroller: Any, label: Any) -> dict[str, Any]:
        """Record actual Qt geometry; never scroll or repair from the probe."""
        if scroller is None or label is None:
            return {"center_visible": False, "reason": "missing_widget"}
        viewport = scroller.viewport()
        rectangle = label.rect()
        mapped = rectangle.translated(label.mapTo(viewport, rectangle.topLeft()))
        view = viewport.rect()
        intersection = mapped.intersected(view)
        visible = label.isVisibleTo(self.window) and not mapped.isEmpty()
        return {
            "label_rect": list(mapped.getRect()),
            "viewport_rect": list(view.getRect()),
            "intersection_rect": list(intersection.getRect()),
            "visible_to_window": bool(visible),
            "center_visible": bool(visible and view.contains(mapped.center())),
            "fully_visible": bool(visible and view.contains(mapped)),
            "scroll_x": scroller.horizontalScrollBar().value(),
            "scroll_y": scroller.verticalScrollBar().value(),
            "scroll_y_max": scroller.verticalScrollBar().maximum(),
        }

    def status_on_screen(self) -> bool:
        return bool(self.viewport_measurement(
            getattr(self.window, "candidates_scroll", None),
            self.window.refs["ideaTitle"],
        )["center_visible"])

    def validate_project(self, project_id: str, *, restoring: bool) -> None:
        if re.fullmatch(r"astram2(?:[0-9a-f]{10}|-[0-9a-f]{32})", project_id) is None:
            raise RuntimeError("project id not issued by canonical M2 flow")
        path = self.home / "supra_state" / f"{project_id}.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size < 100:
            raise RuntimeError("durable SUPRA state artifact not found")
        before = path.read_bytes()
        endpoint = os.environ.get("SUPRA_ENDPOINT", "")
        data = _read_project(endpoint, project_id)
        if path.read_bytes() != before:
            raise RuntimeError("SUPRA artifact changed during read-only validation")
        artifact = json.loads(before)
        if not isinstance(artifact, dict) or artifact.get("project_id") != project_id:
            raise RuntimeError("durable SUPRA artifact identity mismatch")
        posture = data["posture"]
        receipt = posture.get("criba_dossier_receipt")
        if not isinstance(receipt, dict):
            raise RuntimeError("real GET omitted planning receipt")
        if receipt.get("execution_status") != "NOT_EXECUTED":
            raise RuntimeError("planning receipt falsely claims execution")
        if receipt.get("scientific_status") != "NOT_VALIDATED":
            raise RuntimeError("planning receipt falsely claims scientific verification")
        if artifact.get("criba_dossier_receipt") != receipt:
            raise RuntimeError("HTTP receipt does not match the durable artifact")
        if restoring:
            summary = self.window.candidates.supra_output.toPlainText()
            if project_id not in summary:
                raise RuntimeError("restored project not rendered in SUPRA panel")
        else:
            if not self.window.refs["ideaEstadoChip"].isVisibleTo(self.window):
                raise RuntimeError("SUPRA status chip is hidden from actual UI")
        self.report["project_id"] = project_id
        self.report["http_get_status"] = 200
        self.report["artifact_exists"] = True
        self.report["artifact_sha256"] = hashlib.sha256(before).hexdigest()
        self.report["artifact_read_contract"] = data["artifact_read_contract"]
        self.report["receipt_execution_status"] = receipt["execution_status"]
        self.report["receipt_scientific_status"] = receipt["scientific_status"]
        self.report["ui_status_visible"] = self.window.refs["ideaEstadoChip"].isVisibleTo(
            self.window
        )
        center_geometry = self.viewport_measurement(
            getattr(self.window, "candidates_scroll", None), self.window.refs["ideaTitle"],
        )
        self.report["center_geometry"] = center_geometry
        self.report["status_in_viewport"] = center_geometry["center_visible"]
        tabs = self.window.candidates.output_tabs
        output = self.window.candidates.supra_output
        tab_index = tabs.indexOf(output)
        self.report["supra_tab_visible"] = bool(
            tab_index >= 0 and tabs.isTabVisible(tab_index)
            and tabs.currentWidget() is output and output.isVisibleTo(self.window)
        )
        side_status = self.window.right_panel.supra_result_status
        expected_mode = "SUPRA previo:" if restoring else "SUPRA actual:"
        if expected_mode not in side_status.text() or "NOT_VALIDATED" not in side_status.text():
            raise RuntimeError(
                f"right-panel status missing real SUPRA GET facts: {side_status.text()}"
            )
        area = self.window.right_panel_scroll
        side_geometry = self.viewport_measurement(area, side_status)
        self.report["side_geometry"] = side_geometry
        self.report["side_status_in_viewport"] = side_geometry["center_visible"]
        if not self.report["status_in_viewport"]:
            raise RuntimeError("SUPRA status rendered but outside the visible scroll viewport")
        if not self.report["supra_tab_visible"]:
            raise RuntimeError("SUPRA output tab is not available and selected")
        if not self.report["side_status_in_viewport"]:
            raise RuntimeError("SUPRA right-panel status is outside the visible viewport")
        self.report["provenance_source"] = data.get("status_source", "UNKNOWN")

    def complete(self) -> None:
        self.report["status"] = (
            "BUNDLED_JOURNEY_PASS" if self.mode == "journey" else "BUNDLED_RESTORE_PASS"
        )
        self.finish(0)

    def fail(self, exc: BaseException) -> None:
        self.report["status"] = "BUNDLED_JOURNEY_FAIL"
        self.report["failure_stage"] = self.stage
        self.report["error"] = f"{type(exc).__name__}: {exc}"
        self.report["traceback"] = traceback.format_exc()[-2200:]
        try:
            self.screenshot("failure")
        except Exception:
            pass
        self.finish(3)

    def finish(self, exit_code: int) -> None:
        self.timer.stop()
        self.report["elapsed_s"] = round(time.monotonic() - self.started, 2)
        target = self.directory / f"{self.mode}-report.json"
        target.write_text(
            json.dumps(self.report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self.app.exit(exit_code)


def start_bundle_probe(app: Any, window: Any, home: Path, mode: str) -> BundleProbe:
    """Refuse external/mutable user data: this is *only* an isolated CI test."""
    if (home.name != "isolated-state"
            or not home.parent.name.startswith("criba-shadow-release-")
            or os.environ.get("CRIBASHADOW_HOME") != str(home)):
        raise RuntimeError("Bundled probe refuses any non-temporary user-data directory")
    if mode in {"sources", "techniques", "history-save", "history-reopen"}:
        system_temp = Path(tempfile.gettempdir()).resolve()
        if home.is_symlink() or not home.resolve().is_relative_to(system_temp):
            raise RuntimeError("Bundled local probe requires an isolated system-temp profile")
    if mode in {"invention", "invention-restore"}:
        from shadow_invention_probe import InventionProbe

        probe = InventionProbe(app, window, home, mode)
    elif mode in {"history-save", "history-reopen"}:
        from shadow_history_probe import HistoryBundleProbe

        probe = HistoryBundleProbe(app, window, home, mode)
    else:
        probe = BundleProbe(app, window, home, mode)
    window._bundle_probe = probe
    return probe
