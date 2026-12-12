"""A durable one-shot intent for the desktop's standalone SUPRA plan.

Reopening or clicking again can only read the original project. This journal
does not authorize a retry, change origins, or validate the mechanism.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import supra_dossier as sd
from .dossier_batch import _endpoint_identity

_SCHEMA = "criba-supra-vertical-intent/1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROJECT = re.compile(r"astram2-[0-9a-f]{32}")
_DOSSIER_ID = re.compile(r"dossier-[0-9a-f]{32}")
_MAX_RECORD_BYTES = 16_384


@dataclass(frozen=True, slots=True)
class VerticalIntent:
    source_key: str
    endpoint: str
    project_id: str
    dossier_id: str
    content_digest: str


def _digest(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _exact_identifier(value: object) -> str:
    if (
        not isinstance(value, str) or not value or value != value.strip()
        or len(value) > 400 or any(ord(char) < 32 for char in value)
    ):
        raise ValueError("Identidad de sesión o candidata no exacta.")
    return value


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Intento de SUPRA ambiguo.")
        value[key] = item
    return value


def _read_intent(path: Path, source_key: str) -> VerticalIntent:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Archivo de intento de SUPRA no verificable.")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_RECORD_BYTES + 1)
    if len(raw) > _MAX_RECORD_BYTES:
        raise ValueError("Registro de intento de SUPRA fuera de límite.")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "source_key", "endpoint", "project_id",
                          "dossier_id", "content_digest"}
        or value["schema"] != _SCHEMA or value["source_key"] != source_key
        or not isinstance(value["project_id"], str)
        or not _PROJECT.fullmatch(value["project_id"])
        or not isinstance(value["dossier_id"], str)
        or not _DOSSIER_ID.fullmatch(value["dossier_id"])
        or not isinstance(value["content_digest"], str)
        or not _DIGEST.fullmatch(value["content_digest"])
    ):
        raise ValueError("Registro de intento de SUPRA incompatible o ambiguo.")
    origin = _endpoint_identity(value["endpoint"])
    if origin != value["endpoint"]:
        raise ValueError("Origen de intento de SUPRA no canónico.")
    return VerticalIntent(
        source_key, origin, value["project_id"], value["dossier_id"], value["content_digest"],
    )


def _write_intent(path: Path, intent: VerticalIntent) -> None:
    marker = {
        "schema": _SCHEMA, "source_key": intent.source_key, "endpoint": intent.endpoint,
        "project_id": intent.project_id, "dossier_id": intent.dossier_id,
        "content_digest": intent.content_digest,
    }
    # Exclusive publication is intentional: if a process crashes in the middle
    # of writing, a truncated marker is an ambiguity, never a new POST permit.
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(marker, stream, sort_keys=True, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    # POSIX needs directory persistence in addition to the file data. Do not
    # pretend that Windows offers a portable directory fsync in Python.
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def reserve_or_load_vertical_intent(
    *, source_kind: str, run_id: str, dossier: dict[str, Any], endpoint: str,
    directory: Path | None = None,
) -> tuple[VerticalIntent, dict[str, Any], bool]:
    """Return original durable intent/dossier and whether one first send is reserved.

    A deliberate, differently identified run may start another intent. A repeat
    on the same candidate and run, including after restart, never gets a second
    POST permit. A historical journal created by an old version is not inferred.
    """
    if source_kind not in {"core", "interpretation"}:
        raise ValueError("Origen de sesión vertical inválido.")
    if not isinstance(dossier, dict):
        raise ValueError("Dossier vertical inválido.")
    key = _digest([source_kind, _exact_identifier(run_id),
                   _exact_identifier(dossier.get("candidate_id"))])
    trial_id = _exact_identifier(dossier.get("dossier_id"))
    if not _DOSSIER_ID.fullmatch(trial_id):
        raise ValueError("Identidad de dossier vertical inválida.")
    origin = _endpoint_identity(endpoint)
    content = _digest(sd._contexto(dossier))
    root = sd._dossiers_dir(directory)
    markers = root / "vertical_intents"
    if markers.is_symlink():
        raise ValueError("Directorio de intentos de SUPRA no verificable.")
    path = markers / f"{key}.json"
    with sd._historial_exclusive(markers):
        if os.path.lexists(path):
            original = _read_intent(path, key)
            if original.endpoint != origin:
                raise ValueError(
                    "Cambió el origen SUPRA; no se consulta ni se reenvía otro origen."
                )
            if original.content_digest != content:
                raise ValueError(
                    "El contenido cambió para la intención ya reservada; no se reenvía."
                )
            stored = sd.cargar_dossier(original.dossier_id, directory=directory)
            if not isinstance(stored, dict) or _digest(sd._contexto(stored)) != content:
                raise ValueError("Dossier original no verificable; no se reenvía.")
            return original, stored, False
        # Always preserve the identifiable local dossier before exposing any
        # transport permit. A crash here can leave a local-only dossier, not a
        # duplicate remote effect, because the first POST is still unreserved.
        if directory is None:
            sd.guardar_dossier(dossier)
        else:
            sd.guardar_dossier(dossier, directory=directory)
        intent = VerticalIntent(
            key, origin, "astram2-" + uuid4().hex, trial_id, content,
        )
        _write_intent(path, intent)
        return intent, dossier, True


def verify_vertical_readback(intent: VerticalIntent, dossier: Any) -> None:
    """Refuse a different or unverifiable dossier even when HTTP returned OK."""
    if (
        not isinstance(dossier, dict)
        or dossier.get("dossier_id") != intent.dossier_id
        or _digest(sd._contexto(dossier)) != intent.content_digest
    ):
        raise ValueError("La lectura no vinculó el dossier original preservado.")
