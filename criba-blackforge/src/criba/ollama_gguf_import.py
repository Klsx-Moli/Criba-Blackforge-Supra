"""Explicit, single-file GGUF import into the loopback Ollama service."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import stat
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

_HOST = "127.0.0.1"
_PORT = 11434
_CHUNK = 1024 * 1024
_PROGRESS_STEP = 16 * _CHUNK
_RESPONSE_LIMIT = 4 * _CHUNK
_MAX_FILE = 96 * 1024**3
_TAG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}:[a-z0-9][a-z0-9_-]{0,62}", re.ASCII)
_SHARD = re.compile(r"\d+-of-\d+\.gguf$", re.IGNORECASE | re.ASCII)


class OllamaImportError(RuntimeError):
    """Import could not be completed or verified."""


def _check_path(path: Path) -> os.stat_result:
    raw = str(path)
    windows = PureWindowsPath(raw)
    if (
        not path.is_absolute()
        or raw.startswith(("//", "\\"))
        or ".." in path.parts
        or (
            os.name == "nt"
            and (
                len(windows.drive) != 2
                or ":" in raw[2:]
                or any(item.is_reserved() for item in (windows, *windows.parents))
            )
        )
    ):
        raise OllamaImportError(
            "Selecciona una ruta local absoluta; no se admiten rutas UNC o de dispositivo."
        )
    if sys.platform == "win32":
        # A drive-letter mapping can still be a UNC share. Allow only local
        # storage, including removable disks (the typical GGUF USB workflow).
        import ctypes

        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        get_drive_type.argtypes = (ctypes.c_wchar_p,)
        get_drive_type.restype = ctypes.c_uint
        drive_type = get_drive_type(windows.anchor)
        if drive_type not in {2, 3, 5, 6}:  # removable, fixed, optical, RAM disk
            raise OllamaImportError("Selecciona una unidad local; no se admiten unidades de red.")
    if path.suffix.casefold() != ".gguf" or _SHARD.search(path.name):
        raise OllamaImportError("Selecciona un archivo .gguf único; no se importan GGUF divididos.")
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OllamaImportError("No se admiten enlaces simbólicos ni puntos de reanálisis.")
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise OllamaImportError("La carpeta del GGUF no es válida.")
    if not stat.S_ISREG(info.st_mode) or not 4 < info.st_size <= _MAX_FILE:
        raise OllamaImportError("El GGUF debe ser un archivo regular de hasta 96 GiB.")
    return info


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _same_opened_file(path_info: os.stat_result, opened_info: os.stat_result) -> bool:
    if not stat.S_ISREG(opened_info.st_mode):
        return False
    if os.name == "nt":
        # CPython/NTFS can return different ctime through lstat and fstat.
        # Compare cross-source file IDs and modification metadata, then
        # monitor full path-to-path and descriptor-to-descriptor identities.
        return (
            path_info.st_ino != 0
            and opened_info.st_ino != 0
            and _identity(path_info)[:-1] == _identity(opened_info)[:-1]
        )
    return _identity(path_info) == _identity(opened_info)


def _check_file(
    path: Path,
    source: BinaryIO,
    original_path: os.stat_result,
    original_opened: os.stat_result,
) -> None:
    if (
        _identity(os.fstat(source.fileno())) != _identity(original_opened)
        or _identity(_check_path(path)) != _identity(original_path)
    ):
        raise OllamaImportError("El archivo GGUF cambió durante la importación.")


def _file_chunks(
    source: BinaryIO,
    size: int,
    deadline: float,
    check_cancelled: Callable[[], None],
) -> Iterator[bytes]:
    remaining = size
    while remaining:
        check_cancelled()
        if time.monotonic() > deadline:
            raise OllamaImportError("Se agotó el tiempo de lectura del GGUF.")
        chunk = source.read(min(remaining, _CHUNK))
        if not chunk:
            raise OllamaImportError("El archivo GGUF cambió durante la importación.")
        remaining -= len(chunk)
        yield chunk
    check_cancelled()
    if source.read(1):
        raise OllamaImportError("El archivo GGUF cambió durante la importación.")


def _exchange(
    method: str,
    route: str,
    *,
    body: bytes | Iterator[bytes] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(_HOST, _PORT, timeout=timeout)
    try:
        conn.request(method, route, body=body, headers=headers or {})
        response = conn.getresponse()
        # HEAD does not carry a body. For every other response, bound bytes
        # even if Ollama omitted a length or used chunked encoding.
        data = b"" if method == "HEAD" else response.read(_RESPONSE_LIMIT + 1)
        if len(data) > _RESPONSE_LIMIT:
            raise OllamaImportError("La respuesta de Ollama supera el límite admitido.")
        return response.status, data
    except (OSError, http.client.HTTPException) as exc:
        raise OllamaImportError(
            f"Ollama local no completó la petición ({type(exc).__name__})."
        ) from exc
    finally:
        conn.close()


def _json_object(raw: bytes) -> dict[str, object]:
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise OllamaImportError("Ollama no devolvió una respuesta JSON válida.") from exc
    if not isinstance(result, dict) or result.get("error"):
        raise OllamaImportError("Ollama no confirmó la operación.")
    return result


def _check_service_version() -> None:
    """Sanity-check the expected API shape, not the listener's identity."""
    status, raw = _exchange("GET", "/api/version")
    if status != 200:
        raise OllamaImportError(f"Ollama local no ofreció la versión (HTTP {status}).")
    version = _json_object(raw).get("version")
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][A-Za-z0-9.+-]{1,64})?", version
    ):
        raise OllamaImportError("El servicio local no devolvió una versión reconocible de Ollama.")


def _tags() -> set[str]:
    status, raw = _exchange("GET", "/api/tags")
    if status != 200:
        raise OllamaImportError(f"Ollama local no ofreció la lista de modelos (HTTP {status}).")
    entries = _json_object(raw).get("models")
    if not isinstance(entries, list):
        raise OllamaImportError("Ollama devolvió una lista de modelos inválida.")
    tags = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise OllamaImportError("Ollama devolvió un modelo inválido.")
        fields = {entry[key] for key in ("name", "model") if isinstance(entry.get(key), str)}
        if len(fields) != 1 or not next(iter(fields)).strip():
            raise OllamaImportError("Ollama devolvió un nombre de modelo ambiguo.")
        tags.update(fields)
    return tags


def _require_new(model: str) -> None:
    for name in _tags():
        normalized = name.casefold().removeprefix("registry.ollama.ai/").removeprefix("library/")
        if ":" not in normalized:
            normalized += ":latest"
        if model == normalized:
            raise OllamaImportError("Ya existe esa etiqueta en Ollama; elige una nueva.")


def import_gguf(
    path: Path,
    model: str,
    *,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> str:
    """Import one GGUF into local Ollama; return the exact listed tag.

    Call only after explicit user consent, on a background worker. This can
    write a blob and a manifest in Ollama; it neither starts nor activates a
    model. Ollama offers no atomic create-if-absent: use a fresh random tag.
    Progress reports bytes processed (not acknowledged by the service) for
    verify, upload or reuse. Create is indeterminate and cannot be cancelled
    once dispatched. Callbacks run in the calling worker thread.
    """

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise OllamaImportError(
                "Importación cancelada. Esta solicitud no creó ninguna etiqueta. "
                "Puede quedar un blob parcial en Ollama; no se realiza un borrado automático."
            )

    def notify(phase: str, done: int, total: int) -> None:
        if progress is not None:
            progress(phase, done, total)

    def report_chunks(phase: str, chunks: Iterator[bytes], total: int) -> Iterator[bytes]:
        processed = 0
        last_report = 0
        notify(phase, 0, total)
        for chunk in chunks:
            yield chunk
            processed += len(chunk)
            if processed < total and processed - last_report >= _PROGRESS_STEP:
                notify(phase, processed, total)
                last_report = processed

    check_cancelled()
    if not _TAG.fullmatch(model):
        raise OllamaImportError("Indica una etiqueta local nueva con formato nombre:etiqueta.")
    path = Path(path)
    try:
        original = _check_path(path)
        # O_NONBLOCK also avoids hanging on a POSIX FIFO substituted between
        # the lstat and open; the opened descriptor must match before reading.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as source:
            opened = os.fstat(source.fileno())
            if not _same_opened_file(original, opened):
                raise OllamaImportError("El archivo GGUF cambió durante la importación.")
            _check_file(path, source, original, opened)
            if source.read(4) != b"GGUF":
                raise OllamaImportError("El archivo no tiene una cabecera GGUF válida.")
            check_cancelled()
            _check_service_version()
            check_cancelled()
            _require_new(model)
            source.seek(0)
            deadline = time.monotonic() + 1800
            sha = hashlib.sha256()
            total = original.st_size
            for chunk in report_chunks(
                "verify", _file_chunks(source, total, deadline, check_cancelled), total
            ):
                sha.update(chunk)
            _check_file(path, source, original, opened)
            notify("verify", total, total)
            check_cancelled()
            digest = "sha256:" + sha.hexdigest()
            route = "/api/blobs/" + digest
            status, _ = _exchange("HEAD", route)
            if status not in (200, 404):
                raise OllamaImportError(f"Ollama rechazó comprobar el blob (HTTP {status}).")

            source.seek(0)
            recheck = hashlib.sha256()

            phase = "upload" if status == 404 else "reuse"

            def verified_chunks() -> Iterator[bytes]:
                for chunk in report_chunks(
                    phase, _file_chunks(source, total, deadline, check_cancelled), total
                ):
                    recheck.update(chunk)
                    yield chunk
                _check_file(path, source, original, opened)
                if recheck.digest() != sha.digest():
                    raise OllamaImportError("El contenido GGUF cambió durante la importación.")
                notify(phase, total, total)

            check_cancelled()
            if status == 404:
                uploaded, _ = _exchange(
                    "POST",
                    route,
                    body=verified_chunks(),
                    timeout=120,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(original.st_size),
                    },
                )
                if uploaded != 201:
                    raise OllamaImportError(
                        f"Ollama no confirmó la escritura del blob (HTTP {uploaded})."
                    )
            else:
                for _ in verified_chunks():
                    pass
            check_cancelled()
            # Recheck immediately before create: upload may have taken minutes.
            _require_new(model)
            _check_file(path, source, original, opened)
    except OSError as exc:
        raise OllamaImportError(
            f"No se pudo leer el archivo GGUF local ({type(exc).__name__})."
        ) from exc

    request = json.dumps(
        {
            "model": model,
            "files": {"model.gguf": digest},
            "stream": False,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    check_cancelled()
    notify("create", 0, 0)
    check_cancelled()
    try:
        result, raw = _exchange(
            "POST",
            "/api/create",
            body=request,
            headers={"Content-Type": "application/json"},
            timeout=120,
        )
        if result != 200 or _json_object(raw).get("status") != "success":
            raise OllamaImportError(f"Ollama no confirmó la creación (HTTP {result}).")
        if model not in _tags():
            raise OllamaImportError("La etiqueta exacta no aparece en los modelos locales.")
    except OllamaImportError as exc:
        raise OllamaImportError(
            f"No se pudo confirmar la importación de {model}. "
            "Ollama pudo haber creado la etiqueta: "
            "comprueba la lista local antes de volver a intentarlo. "
            f"{exc}"
        ) from exc
    return model
