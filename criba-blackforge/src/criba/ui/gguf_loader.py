"""Shadow's explicit GGUF pick, runtime choice, and local activation flow."""

from __future__ import annotations

import stat
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QStandardPaths, Qt, QThreadPool, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..model_config import ModelProfile, load_model_settings
from .actions import Worker, _connect_view_result, _start_worker
from .i18n import t
from .model_settings_dialog import open_model_settings


def _file_size(path: Path) -> int:
    if path.suffix.casefold() != ".gguf" or path.is_symlink():
        raise ValueError("Selecciona un archivo .gguf local, no un enlace.")
    with path.open("rb") as stream:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size < 24 or stream.read(4) != b"GGUF":
            raise ValueError("El archivo seleccionado no parece un GGUF válido.")
        return st.st_size


class _ImportProgress(QDialog):
    """Offer cooperative cancellation without abandoning an in-flight write."""

    def reject(self) -> None:
        if self.pending:
            self.request_cancel()
        else:
            super().reject()

    def closeEvent(self, event) -> None:
        if self.pending:
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)


def _import_dialog(parent: QWidget, path: Path, tag: str) -> tuple[bool, str]:
    from ..ollama_gguf_import import OllamaImportError, import_gguf

    dialog = _ImportProgress(parent)
    dialog.setWindowTitle("Importar en Ollama local")
    dialog.setMinimumWidth(420)
    layout = QVBoxLayout(dialog)
    label = QLabel("Comprobando Ollama local y el archivo GGUF…")
    label.setWordWrap(True)
    layout.addWidget(label)
    progress = QProgressBar(dialog)
    progress.setRange(0, 0)
    layout.addWidget(progress)
    cancel_btn = QPushButton("Solicitar cancelación", dialog)
    layout.addWidget(cancel_btn)
    dialog.pending = True
    dialog.pool = QThreadPool.globalInstance()
    cancelled = Event()
    result = (False, "No se pudo confirmar la importación. Revisa Ollama antes de repetir.")

    def request_cancel() -> None:
        if not cancel_btn.isEnabled():
            return
        cancelled.set()
        cancel_btn.setEnabled(False)
        label.setText(
            "Cancelación solicitada. Se aplica antes del registro cuando Ollama responda."
        )

    dialog.request_cancel = request_cancel
    cancel_btn.clicked.connect(request_cancel)

    def report(event: tuple[str, int, int]) -> None:
        phase, done, total = event
        if phase == "create":
            cancel_btn.setEnabled(False)
            progress.setRange(0, 0)
            label.setText(
                "Ollama está registrando y comprobando la etiqueta. No desconectes el equipo."
            )
        elif not cancelled.is_set():
            phases = {
                "verify": "Calculando SHA-256 del archivo",
                "upload": "Copiando el GGUF al almacén local",
                "reuse": "Revalidando el archivo antes de reutilizar la copia local",
            }
            progress.setRange(0, 1000)
            progress.setValue((done * 1000) // total if total else 0)
            progress.setFormat("%p %")
            label.setText(
                f"{phases.get(phase, 'Importando')} · "
                f"{done / 1048576:,.0f}/{total / 1048576:,.0f} MiB"
            )

    def task() -> tuple[bool, str]:
        try:
            return True, import_gguf(
                path,
                tag,
                cancelled=cancelled.is_set,
                progress=lambda phase, done, total: worker.signals.progress.emit(
                    (phase, done, total)
                ),
            )
        except OllamaImportError as exc:
            return False, str(exc)

    def complete(value: tuple[bool, str]) -> None:
        nonlocal result
        result = value
        dialog.pending = False
        dialog.accept()

    worker = Worker(task)
    _connect_view_result(
        dialog,
        worker,
        lambda: dialog.pending,
        complete,
        lambda _detail: complete(result),
        report,
    )
    link = QTimer(dialog)
    link.setSingleShot(True)

    def start() -> None:
        try:
            _start_worker(dialog, worker)
        except RuntimeError:
            complete(result)

    link.timeout.connect(start)
    link.start(0)
    try:
        dialog.exec()
        return result
    finally:
        dialog.deleteLater()


def open_gguf_loader(parent: QWidget) -> bool:
    """Select a file, choose the runtime, and activate only on explicit save."""
    if getattr(parent, "_cbs_view_work", None) is not None:
        QMessageBox.information(
            parent, "Cargar modelo", "Espera a que termine el trabajo en curso."
        )
        return False

    places = QStandardPaths.StandardLocation
    start = ""
    for location in (places.DownloadLocation, places.DocumentsLocation, places.HomeLocation):
        path = QStandardPaths.writableLocation(location)
        if path and Path(path).is_dir():
            start = path
            break
    chosen, _ = QFileDialog.getOpenFileName(
        parent,
        t("model.gguf.title"),
        start,
        "Modelos GGUF (*.gguf *.GGUF)",
    )
    if not chosen:
        return False
    path = Path(chosen)
    try:
        if not path.is_file():
            raise ValueError("El archivo no existe o no es un archivo normal.")
        size = _file_size(path)
    except (OSError, ValueError):
        QMessageBox.warning(parent, "Cargar modelo", "No se pudo leer un archivo GGUF válido.")
        return False

    llama, ollama = t("model.gguf.llama"), t("model.gguf.ollama")
    engine, accepted = QInputDialog.getItem(
        parent,
        t("model.gguf.choose"),
        t("model.gguf.runtime"),
        [llama, ollama],
        0,
        False,
    )
    if not accepted:
        return False
    token = uuid4().hex
    name = path.stem[:100]
    if engine == llama:
        profile = ModelProfile(
            name=name,
            model=f"criba-gguf-{token[:16]}",
            gguf_path=str(path),
            auto_start=False,
        )
    elif engine == ollama:
        tag = f"criba-local:import-{token}"
        confirm = QMessageBox(parent)
        confirm.setWindowTitle("Importar GGUF en Ollama")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setIcon(QMessageBox.Icon.Question)
        confirm.setText(
            f"¿Copiar {path.name} ({size / 1_048_576:,.0f} MiB) a tu Ollama local?\n\n"
            f"Nombre nuevo: {tag}\n"
            "Ollama debe estar abierto. No se moverá el original, ni se iniciará "
            "inferencia. Esta copia puede ocupar espacio en otro disco."
        )
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirm.setDefaultButton(QMessageBox.StandardButton.No)
        if confirm.exec() != QMessageBox.StandardButton.Yes:
            return False
        ok, message = _import_dialog(parent, path, tag)
        if not ok:
            QMessageBox.warning(
                parent, "Ollama local · qué hacer ahora",
                f"{message}\n\nSi Ollama está cerrado, ábrelo desde Inicio. "
                "Antes de volver a importar, revisa «Ollama · modelos locales» para "
                "comprobar si la etiqueta ya existe. No se activó ningún perfil.",
            )
            return False
        profile = ModelProfile(
            name=name,
            backend="ollama",
            model=message,
            endpoint="http://127.0.0.1:11434",
            auto_start=False,
        )
        QMessageBox.information(
            parent,
            "GGUF importado",
            "Ollama anuncia el nuevo nombre. Aún no se ha probado el modelo. "
            "Cancelar el perfil no borra el modelo que autorizaste importar.",
        )
    else:
        return False

    if not open_model_settings(parent, draft=profile):
        return False
    settings = load_model_settings()
    return settings.enabled and settings.active_profile_id == profile.id
