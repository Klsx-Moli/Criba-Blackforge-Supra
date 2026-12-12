"""Dossier de avance tipo SUPRA (astra!.txt paso 4) — sin ejecutar SUPRA.

Contrato de exportación versionado: un candidato seleccionado se convierte en
un dossier con PRUEBA DISCRIMINANTE — la observación que haría abandonar la
propuesta o cambiar su mecanismo ANTES de construir un prototipo costoso.

Regla de honestidad (megaprompt §7, SUPRA): sin experimento ejecutado el
estado es ``SUPRA_EJECUCION_PENDIENTE`` — NUNCA PASS. El resultado observado
se registra aparte y alimenta ``lecciones_previas`` (paso 5: aprendizaje sobre
mecanismos y condiciones), cerrando el circuito con trazabilidad.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from .json_guard import require_bounded_json_nesting
from typing import Any, TypeGuard

from .profile_paths import profile_root
from uuid import uuid4

DOSSIER_RESULT_SEMANTICS_VERSION = 3


def _exact_identity_text(value: object) -> TypeGuard[str]:
    """Identity text is exact authority; never coerce or trim it implicitly."""
    return isinstance(value, str) and bool(value) and value == value.strip()


def _text(source: dict[str, Any], key: str, limit: int = 400) -> str:
    """Read one declared field as bounded text, or fail loudly.

    A missing source field is UNKNOWN, and UNKNOWN is never a placeholder.
    Callers use this so a dossier cannot be completed with invented content.
    """
    value = source.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"dossier source field is missing: {key}")
    return value.strip()[:limit]


def _axis_moves(idea: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Parse the engine's declared ``difference_signature`` into axis moves.

    Measured format: ``(eje:antes→después|eje2:antes2→después2)``. These are the
    concrete before/after pairs the engine claims the cross mutates; they are
    what an observation has to show to discriminate the mechanism from the
    rival explanation. An unparsable signature is an error, never a guess.
    """
    signature = _text(idea, "difference_signature", 600)
    moves: list[tuple[str, str, str]] = []
    for part in signature.strip("()").split("|"):
        chunk = part.strip()
        if not chunk:
            continue
        if ":" not in chunk:
            raise ValueError(f"difference_signature axis has no before/after: {chunk}")
        axis, _, values = chunk.partition(":")
        before, arrow, after = values.partition("→")
        if not arrow or not before.strip() or not after.strip():
            raise ValueError(f"difference_signature axis is not a move: {chunk}")
        moves.append((axis.strip(), before.strip(), after.strip()))
    if not moves:
        raise ValueError("difference_signature declares no axis move")
    return moves


def _movements_text(moves: list[tuple[str, str, str]]) -> str:
    return "; ".join(f"{axis}: {before} → {after}" for axis, before, after in moves)


def _entry_desde_idea(idea: dict[str, Any], problema: str) -> dict[str, Any]:
    """Build the dossier entry from a REAL deterministic CRIBA idea.

    Measured against ``criba.engine.activate`` on 2026-10-02: every field this
    reads is present on 295/295 ideas across three problems, and every field
    below has exactly one declared source. Nothing is invented and nothing is
    defaulted, because SUPRA's validated schema requires all eight protocol
    obligations to be non-empty and a filler string would convert a missing
    declaration into a declared one.

    The epistemology is preserved end to end: the engine marks its own output
    ``MECHANISM_PROPOSED_UNVALIDATED``, the dossier keeps
    ``SUPRA_EJECUCION_PENDIENTE`` and the protocol keeps ``NO_EJECUTADA``. What
    this function adds is a *declared representation-level* protocol — never
    a result or proof of relevance to the user's objective. Axis changes are
    not by themselves observations of functional behaviour.
    """
    moves = _axis_moves(idea)
    causal_variables = idea.get("causal_variables")
    if not isinstance(causal_variables, dict):
        raise ValueError("idea has no causal_variables")
    evidencia = causal_variables.get("evidencia_requerida")
    if not isinstance(evidencia, str) or not evidencia.strip():
        raise ValueError("idea has no causal_variables.evidencia_requerida")
    si_falla = causal_variables.get("si_falla")
    if not isinstance(si_falla, str) or not si_falla.strip():
        raise ValueError("idea has no causal_variables.si_falla")

    # H1 is what the engine claims; H2 is the assumption it says the mechanism
    # breaks, which is precisely the explanation that must be discriminated.
    hipotesis = _text(idea, "expected_effect", 800)
    alternativa = _text(idea, "broken_assumption", 1200)
    firma = _movements_text(moves)

    return {
        "candidate_id": _text(idea, "id", 256),
        "interpretacion_provenance": {"interpreter_backend": "deterministic_core"},
        "claim_id": None,
        "hipotesis": hipotesis,
        "mecanismo": _text(idea, "mechanism_causal", 2000),
        "prueba_concreta": _text(idea, "mechanism_explanation", 600),
        "observable": (
            f"los ejes declarados cambian de valor: {firma} "
            f"(evidencia requerida: {evidencia.strip()})"
        ),
        "alternativa_explicativa": alternativa,
        "resultado_favorable_mecanismo": (
            f"los ejes {firma} adoptan el valor 'después' y el efecto declarado "
            f"se observa: {hipotesis}"
        ),
        "resultado_favorable_alternativa": (
            f"los ejes permanecen en 'antes' y el supuesto se sostiene sin cambio: "
            f"{alternativa}"
        ),
        "regla_decision": (
            f"adoptar el mecanismo solo si el observable confirma {firma}; "
            f"si los ejes no cambian, la explicación alternativa gana y el "
            f"mecanismo se descarta"
        ),
        "condicion_fracaso": (
            f"eje sin el movimiento declarado, o fallo observado como "
            f"{si_falla.strip()[:200]}"
        ),
        "evidencia_requerida": evidencia.strip()[:400],
        "supuestos": [
            str(idea.get("rupture") or "").strip(),
            str(idea.get("known_space_element") or "").strip(),
        ],
        "causal_claim": str(idea.get("causal_claim") or "").strip(),
    }


def preparar_dossier_desde_idea(
    idea: dict[str, Any],
    problema: str,
    *,
    ficha_bloqueo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dossier with a complete discriminant protocol from a core idea.

    ``preparar_dossier`` is the assembler and stays the single place that
    computes versions and identity; this only supplies the entry that a real
    deterministic idea can actually support, so the resulting dossier is
    accepted by SUPRA's validated schema without any field being filled with a
    placeholder.
    """
    entry = _entry_desde_idea(idea, problema)
    return preparar_dossier(
        entry,
        problema,
        ficha_bloqueo=ficha_bloqueo,
        alternativa_explicativa=entry["alternativa_explicativa"],
    )


def _dossiers_dir(override: Path | None = None) -> Path:
    if override is not None:
        return override
    return profile_root() / "dossiers"


def _contexto(dossier: dict[str, Any]) -> dict[str, Any]:
    """La fecha de reexportación no cambia el contenido del experimento."""
    return {k: v for k, v in dossier.items() if k not in ("creado_at", "dossier_id")}


_WINDOWS_HISTORY_LOCK_TIMEOUT_S = 30.0


@contextmanager
def _historial_exclusive(directory: Path) -> Iterator[None]:
    """Cross-process advisory lock for all JSONL read-modify-append writers.

    The sidecar is never unlinked: removing an in-use lock inode can split
    Windows/POSIX coordination into two independent lock domains.
    """
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".dossiers.jsonl.lock").open("a+b") as stream:
        if sys.platform == "win32":
            import msvcrt

            # The CRT can lock byte zero even in an empty sidecar.
            # LK_LOCK retries only ten times with one-second sleeps; under
            # contention that can starve concurrent writers. Retry only lock
            # violations with a monotonic, bounded deadline.
            deadline = time.monotonic() + _WINDOWS_HISTORY_LOCK_TIMEOUT_S
            stream.seek(0)
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Timed out acquiring the dossier journal lock") from exc
                    time.sleep(min(0.025, remaining))
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _append_historial(path: Path, record: dict[str, Any]) -> None:
    """Durable append under _historial_exclusive, separating any torn tail.

    Never remove or rewrite existing bytes, even if a previous partial line
    cannot be decoded. The following complete record starts on a new line.
    """
    payload = json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
    require_bounded_json_nesting(payload)
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.seek(0, os.SEEK_END)
                handle.write(b"\n")
        handle.seek(0, os.SEEK_END)
        handle.write(payload + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


def _leer_historial(
    path: Path,
) -> tuple[dict[str, dict[str, Any]], set[str], list[dict[str, Any]]]:
    dossiers: dict[str, dict[str, Any]] = {}
    ambiguos: set[str] = set()
    resultados: list[dict[str, Any]] = []
    if not path.exists():
        return dossiers, ambiguos, resultados
    # A torn multi-byte UTF-8 tail or malformed row must not mask subsequent
    # intact entries. Reject parseable duplicates and nonfinite tokens, too.
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def nonfinite(value: str) -> None:
        raise ValueError("nonfinite JSON constant")

    with path.open("rb") as stream:
        for line in stream:
            try:
                require_bounded_json_nesting(line)
                rec = json.loads(
                    line, object_pairs_hook=unique, parse_constant=nonfinite
                )
            except (UnicodeDecodeError, ValueError, RecursionError, OverflowError):
                continue
            if not isinstance(rec, dict):
                continue
            identity = rec.get("dossier_id")
            if not isinstance(identity, str) or not identity.strip():
                continue
            if rec.get("tipo") == "resultado_observado":
                resultados.append(rec)
                continue
            if identity in dossiers and _contexto(dossiers[identity]) != _contexto(rec):
                ambiguos.add(identity)
            else:
                dossiers.setdefault(identity, rec)
    return dossiers, ambiguos, resultados



def preparar_dossier(
    entry: dict[str, Any],
    problema: str,
    *,
    ficha_bloqueo: dict[str, Any] | None = None,
    alternativa_explicativa: str = "",
) -> dict[str, Any]:
    """Dossier con prueba discriminante para un candidato PROPUESTA.

    ``alternativa_explicativa``: la otra explicación que la observación debe
    distinguir. Si no se aporta, el dossier lo declara en lugar de inventarla.
    """
    # Preserve legacy/core deterministic dossier construction (no interpreter
    # state), but do not let a declared PENDIENTE/ERROR/forged PROPUESTA
    # bypass the strict boundary by calling the assembler directly.
    if "estado_interpretacion" in entry:
        from .invention_acceptance import exigir_entrada_interpretada

        exigir_entrada_interpretada(entry, para_supra=True)
    bloqueo = ficha_bloqueo or {}
    raw_prueba = entry.get("prueba")
    declarada: dict[str, Any] = raw_prueba if isinstance(raw_prueba, dict) else {}
    prueba_concreta = str(entry.get("prueba_concreta", ""))[:600]
    claim = str(entry.get("hipotesis", ""))[:800]
    mechanism = str(entry.get("mecanismo", ""))
    supuestos = [
        str(item).strip()
        for item in (entry.get("supuestos") or [])
        if str(item).strip()
    ]
    # Solo se reutiliza contenido ya declarado por el intérprete. Si tampoco
    # existe un supuesto alternativo, el campo sigue vacío y el dossier no pasa
    # a SUPRA: nunca se inventa una explicación para satisfacer el schema.
    alternativa = (alternativa_explicativa.strip() or declarada.get("alternativa_explicativa")
                   or (supuestos[0] if supuestos else ""))
    observable = str(
        entry.get("observable") or declarada.get("metrica")
        or entry.get("metrica") or prueba_concreta
    )[:400]
    resultado_mecanismo = str(
        entry.get("resultado_favorable_mecanismo")
        or declarada.get("resultado_favorable_mecanismo") or claim
    )[:400]
    resultado_alternativa = str(
        entry.get("resultado_favorable_alternativa")
        or declarada.get("resultado_favorable_alternativa") or alternativa
    )[:400]
    regla_decision = str(
        entry.get("regla_decision") or declarada.get("umbral") or prueba_concreta
    )[:400]
    prueba = {
        "afirmacion_decisiva": prueba_concreta,
        "alternativa_explicativa": alternativa,
        "intervencion_prueba": prueba_concreta,
        "observable": observable,
        "comparacion": declarada.get("baseline") or (
            "observación que distinga el mecanismo propuesto de la alternativa; "
            "si no hay alternativa declarada, la prueba no es discriminante"
        ),
        "metrica": observable,
        "resultado_favorable_mecanismo": resultado_mecanismo,
        "resultado_favorable_alternativa": resultado_alternativa,
        "regla_decision": regla_decision,
        "condicion_fracaso": str(
            entry.get("condicion_fracaso")
            or declarada.get("condicion_fracaso")
            or "si la observación no discrimina, el dossier no decide"
        )[:400],
        "coste_permisos": "a evaluar por el responsable antes de ejecutar",
        "estado_prueba": "NO_EJECUTADA",
    }

    raw_candidate_id = entry.get("candidate_id", "")
    if raw_candidate_id in (None, ""):
        candidate_id = ""
    elif not _exact_identity_text(raw_candidate_id):
        raise ValueError("candidate_id must be exact non-blank text")
    else:
        candidate_id = raw_candidate_id

    default_claim_id = "claim-" + hashlib.sha256(claim.encode("utf-8")).hexdigest()[:16]
    raw_claim_id = entry.get("claim_id")
    if raw_claim_id in (None, ""):
        claim_id = default_claim_id
    elif not _exact_identity_text(raw_claim_id):
        raise ValueError("claim_id must be exact non-blank text")
    else:
        claim_id = raw_claim_id

    default_mechanism_version = "sha256:" + hashlib.sha256(mechanism.encode("utf-8")).hexdigest()
    raw_mechanism_version = entry.get("mechanism_version")
    if raw_mechanism_version in (None, ""):
        mechanism_version = default_mechanism_version
    elif not _exact_identity_text(raw_mechanism_version):
        raise ValueError("mechanism_version must be exact non-blank text")
    else:
        mechanism_version = raw_mechanism_version

    default_protocol_version = "sha256:" + hashlib.sha256(
        json.dumps(prueba, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    raw_protocol_version = entry.get("protocol_version")
    if raw_protocol_version in (None, ""):
        protocol_version = default_protocol_version
    elif not _exact_identity_text(raw_protocol_version):
        raise ValueError("protocol_version must be exact non-blank text")
    else:
        protocol_version = raw_protocol_version
    delivered = list(entry.get("evidence_delivered", entry.get("evidencia_local_usada", [])))
    documented = list(entry.get("evidence_documented_as_used", []))
    raw_provenance = entry.get("interpretacion_provenance")
    provenance = dict(raw_provenance) if isinstance(raw_provenance, dict) else {}
    if "cross_operational_records" in entry:
        provenance["cross_operational_records"] = deepcopy(entry["cross_operational_records"])
    from .intelligence.invention.triz import catalog_triz_trace

    # Claims supplied by a model/old export are not authority for this field.
    provenance.pop("triz_catalog_trace", None)
    if trace := catalog_triz_trace(entry):
        provenance["triz_catalog_trace"] = trace
    limitations: list[str] = []
    # Exact relational failures are detectable; general semantic relevance is
    # not established by a JSON schema, self-assertion, or lexical overlap.
    def normalize(value: object) -> str:
        return " ".join(str(value).split()).casefold()

    if normalize(alternativa) == normalize(claim) and normalize(claim):
        limitations.append("RIVAL_RESTATES_HYPOTHESIS")
    if normalize(resultado_mecanismo) == normalize(resultado_alternativa):
        limitations.append("PREDICTIONS_NOT_DISTINCT")
    if not (entry.get("observable") or declarada.get("metrica") or entry.get("metrica")):
        limitations.append("NO_DECLARED_OBSERVABLE")
    deterministic = provenance.get("interpreter_backend") == "deterministic_core"
    if deterministic:
        limitations.append("REPRESENTATION_ONLY_NOT_FUNCTIONAL_TEST")
    provenance["planning_assessment"] = {
        "objective_sha256": hashlib.sha256(problema.encode("utf-8")).hexdigest(),
        "content_origin": "GENERATED_DETERMINISTIC" if deterministic else "DECLARED_UNVERIFIED",
        "relevance_status": "UNKNOWN",
        "discriminant_status": "UNKNOWN",
        "semantic_validation": "NOT_VALIDATED",
        "limitations": limitations,
    }
    interpretacion = {
        "provenance": provenance,
        "critica": entry.get("critica") or {},
        "evidencia_citada": entry.get("evidencia_citada") or [],
        "conocimiento_previo": entry.get("conocimiento_previo") or [],
        "incertidumbre": entry.get("incertidumbre") or "",
    }
    return {
        "dossier_id": f"dossier-{uuid4().hex}",
        "candidate_id": candidate_id,
        "run_id": entry.get("run_id", ""),
        "claim_id": claim_id,
        "protocol_version": protocol_version,
        "mechanism_version": mechanism_version,
        "problema": problema[:400],
        "bloqueo": bloqueo.get("bloqueo", ""),
        "origen_bloqueo": bloqueo.get("origen_bloqueo", ""),
        "hipotesis": claim,
        "mecanismo": mechanism,
        "evidence_delivered": delivered,
        "evidence_documented_as_used": documented,
        "evidencia_utilizada": documented,
        **({"interpretacion": interpretacion} if any(interpretacion.values()) else {}),
        "prueba_discriminante": prueba,
        "supuestos": supuestos,
        "estado": "SUPRA_EJECUCION_PENDIENTE",
        "creado_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def guardar_dossier(dossier: dict[str, Any], directory: Path | None = None) -> Path:
    """Serialize identity validation and append across processes."""
    identity = dossier.get("dossier_id")
    if not _exact_identity_text(identity):
        raise ValueError("dossier_id es obligatorio")
    if dossier.get("tipo") == "resultado_observado":
        raise ValueError("usar registrar_resultado para observaciones")
    directory = _dossiers_dir(directory)
    with _historial_exclusive(directory):
        path = directory / "dossiers.jsonl"
        existentes, ambiguos, _ = _leer_historial(path)
        if identity in ambiguos or (
            identity in existentes and _contexto(existentes[identity]) != _contexto(dossier)
        ):
            raise ValueError(
                "dossier_id ambiguo: crear un dossier nuevo para cambiar su contenido"
            )
        if identity not in existentes:
            _append_historial(path, dossier)
        return path


def guardar_dossier_blackforge_reutilizable(
    dossier: dict[str, Any], directory: Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Persist or recover the exact envelope for one BLACKFORGE case revision.

    Identity lookup and durable append share the journal's cross-process lock.
    An older, unambiguous record is reusable; conflicting history needs review.
    """
    from .blackforge_supra_bridge import canonical_sha256, lineage_from_dossier

    lineage = lineage_from_dossier(dossier)
    candidate = dossier.get("candidate_id")
    identity = dossier.get("dossier_id")
    if (
        candidate != f"{lineage.case_id}@{lineage.revision}"
        or not _exact_identity_text(identity)
        or dossier.get("tipo") == "resultado_observado"
    ):
        raise ValueError("Identidad BLACKFORGE no válida")
    directory = _dossiers_dir(directory)
    with _historial_exclusive(directory):
        path = directory / "dossiers.jsonl"
        records, ambiguous, _ = _leer_historial(path)
        matches = [record for record in records.values() if record.get("candidate_id") == candidate]
        if len(matches) > 1 or any(record["dossier_id"] in ambiguous for record in matches):
            raise ValueError("Hay varios dossiers para este caso y revisión; no se reenviará")
        if matches:
            saved = matches[0]
            if canonical_sha256(_contexto(saved)) != canonical_sha256(_contexto(dossier)):
                raise ValueError("El contenido de este caso y revisión cambió; no se reenviará")
            return path, saved
        if identity in records or identity in ambiguous:
            raise ValueError("dossier_id ambiguo: no se reenviará")
        _append_historial(path, dossier)
        return path, dossier


def cargar_dossier(
    dossier_id: str,
    directory: Path | None = None,
) -> dict[str, Any] | None:
    """Load one unambiguous local dossier by identity."""
    if not _exact_identity_text(dossier_id):
        raise ValueError("dossier_id debe ser texto exacto no vacío")
    identity = dossier_id
    path = _dossiers_dir(directory) / "dossiers.jsonl"
    dossiers, ambiguos, _ = _leer_historial(path)
    if identity in ambiguos:
        raise ValueError("dossier_id ambiguo")
    dossier = dossiers.get(identity)
    return dict(dossier) if dossier is not None else None


def cargar_ultimo_dossier(directory: Path | None = None) -> dict[str, Any] | None:
    """Load the newest unambiguous local dossier for Shadow restart recovery."""
    path = _dossiers_dir(directory) / "dossiers.jsonl"
    dossiers, ambiguos, _ = _leer_historial(path)
    for identity, dossier in reversed(list(dossiers.items())):
        if identity not in ambiguos:
            return dict(dossier)
    return None


def _discriminant_protocol_complete(dossier: dict[str, Any]) -> bool:
    """Return True only when the dossier can actually discriminate rival claims."""
    prueba = dossier.get("prueba_discriminante")
    if not isinstance(prueba, dict):
        return False
    required = (
        "afirmacion_decisiva",
        "alternativa_explicativa",
        "intervencion_prueba",
        "observable",
        "resultado_favorable_mecanismo",
        "resultado_favorable_alternativa",
        "regla_decision",
        "condicion_fracaso",
    )
    return bool(str(dossier.get("claim_id") or "").strip()) and all(
        str(prueba.get(field) or "").strip() for field in required
    )


_RECEIPT_FIELDS = (
    "candidate_id",
    "mechanism_version",
    "claim_id",
    "protocol_version",
    "execution_id",
    "observed_result",
    "result_scope",
)

def _normalizar_execution_receipt(receipt: dict[str, Any] | None) -> dict[str, str]:
    """Keep only the non-secret fields needed to verify execution identity."""
    if not isinstance(receipt, dict):
        return {}
    # Execution identity is typed authority, not display data.  Coercing ints,
    # bools, or arbitrary objects to text can make a malformed authoritative
    # receipt collide with a legitimate textual identity (e.g. 1 -> "1").
    return {
        field: value if isinstance((value := receipt.get(field)), str) else ""
        for field in _RECEIPT_FIELDS
    }


def _execution_receipt_matches(
    dossier: dict[str, Any],
    receipt: dict[str, Any] | None,
    *,
    resultado: str,
    execution_id: str,
    protocol_version: str,
) -> bool:
    """Accredit only a receipt that independently binds the full experiment identity."""
    normalized = _normalizar_execution_receipt(receipt)
    identity_fields = ("candidate_id", "mechanism_version", "claim_id", "protocol_version")
    if not all(_exact_identity_text(dossier.get(field)) for field in identity_fields):
        return False
    if not _exact_identity_text(protocol_version) or not _exact_identity_text(execution_id):
        return False
    if dossier["protocol_version"] != protocol_version:
        return False
    expected = {
        "candidate_id": dossier["candidate_id"],
        "mechanism_version": dossier["mechanism_version"],
        "claim_id": dossier["claim_id"],
        "protocol_version": protocol_version,
        "execution_id": execution_id,
        "observed_result": resultado,
        "result_scope": "EXPERIMENTAL_OBSERVATION",
    }
    if not all(expected.values()):
        return False
    return all(normalized.get(field) == value for field, value in expected.items())


def registrar_resultado(
    dossier_id: str,
    resultado: str,
    *,
    condiciones: str = "",
    execution_id: str = "",
    protocol_version: str = "",
    execution_receipt: dict[str, Any] | None = None,
    execution_resolver: Callable[[str], dict[str, Any] | None] | None = None,
    directory: Path | None = None,
) -> dict[str, Any]:
    """Serialize observation revisions against concurrent dossier writers."""
    if resultado not in ("positivo", "negativo", "indeterminado"):
        raise ValueError("resultado debe ser positivo|negativo|indeterminado")
    directory = _dossiers_dir(directory)
    # Never contact an external resolver for a missing or ambiguous dossier.
    # Recheck while locked after resolving: a concurrent writer could have
    # modified the history between these two reads.
    known, ambiguous, _ = _leer_historial(directory / "dossiers.jsonl")
    if dossier_id not in known or dossier_id in ambiguous:
        raise ValueError("el resultado requiere un dossier existente y no ambiguo")
    # Resolver callbacks may invoke other storage paths. Never hold a file
    # lock while calling external/user-provided code: prevent reentrant
    # deadlocks and unbounded provider latency inside the critical section.
    resolved_receipt: dict[str, str] = {}
    if execution_resolver is not None and _exact_identity_text(execution_id):
        try:
            resolved_receipt = _normalizar_execution_receipt(
                execution_resolver(execution_id)
            )
        except Exception:  # A failed lookup never grants accreditation.
            resolved_receipt = {}
    with _historial_exclusive(directory):
        return _registrar_resultado_locked(
            dossier_id, resultado, condiciones=condiciones,
            execution_id=execution_id, protocol_version=protocol_version,
            execution_receipt=execution_receipt, execution_resolver=execution_resolver,
            directory=directory, _resolved_receipt=resolved_receipt,
        )


def _registrar_resultado_locked(
    dossier_id: str,
    resultado: str,
    *,
    condiciones: str = "",
    execution_id: str = "",
    protocol_version: str = "",
    execution_receipt: dict[str, Any] | None = None,
    execution_resolver: Callable[[str], dict[str, Any] | None] | None = None,
    directory: Path | None = None,
    _resolved_receipt: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Record a declared result, accrediting it only to a bound execution.

    A result without a matching execution/protocol identity is preserved as
    ``DECLARED_RESULT`` but is not eligible for ``lecciones_previas``.
    """
    if resultado not in ("positivo", "negativo", "indeterminado"):
        raise ValueError("resultado debe ser positivo|negativo|indeterminado")
    directory = _dossiers_dir(directory)
    path = directory / "dossiers.jsonl"
    dossiers, ambiguos, existing_results = _leer_historial(path)
    if dossier_id not in dossiers or dossier_id in ambiguos:
        raise ValueError("el resultado requiere un dossier existente y no ambiguo")
    dossier = dossiers[dossier_id]
    bound_protocol = str(dossier.get("protocol_version") or "")
    declared_receipt = _normalizar_execution_receipt(execution_receipt)
    resolved_receipt = dict(_resolved_receipt or {})
    execution_identity_valid = _exact_identity_text(execution_id)
    protocol_identity_valid = _exact_identity_text(protocol_version)
    protocol_complete = _discriminant_protocol_complete(dossier)
    accredited = bool(
        protocol_complete
        and execution_identity_valid
        and protocol_identity_valid
        and protocol_version == bound_protocol
        and execution_resolver is not None
        and _execution_receipt_matches(
            dossier,
            resolved_receipt,
            resultado=resultado,
            execution_id=execution_id,
            protocol_version=protocol_version,
        )
    )
    observation_id = ""
    previous_revisions: list[dict[str, Any]] = []
    if execution_identity_valid and protocol_identity_valid:
        observation_id = hashlib.sha256(
            f"{dossier_id}|{execution_id}|{protocol_version}".encode()
        ).hexdigest()
        previous_revisions = [
            item
            for item in existing_results
            if item.get("observation_id") == observation_id
            and item.get("result_semantics_version") == DOSSIER_RESULT_SEMANTICS_VERSION
        ]
    first_registered_at = (
        str(
            previous_revisions[0].get("first_registered_at")
            or previous_revisions[0].get("registrado_at")
            or ""
        )
        if previous_revisions
        else ""
    )
    registered_at = datetime.now(UTC).isoformat(timespec="seconds")
    if not first_registered_at:
        first_registered_at = registered_at

    registro = {
        "observation_id": observation_id,
        "revision_index": len(previous_revisions),
        "first_registered_at": first_registered_at,
        "dossier_id": dossier_id,
        "candidate_id": dossier.get("candidate_id", ""),
        "mechanism_version": dossier.get("mechanism_version", ""),
        "claim_id": dossier.get("claim_id", ""),
        "protocol_version": protocol_version,
        "execution_id": execution_id,
        "resultado": resultado,
        "observed_result": resultado,
        "declared_execution_receipt": declared_receipt,
        "execution_receipt": resolved_receipt,
        "receipt_authority": "EXECUTION_RESOLVER" if accredited else "NONE",
        "result_semantics_version": DOSSIER_RESULT_SEMANTICS_VERSION,
        "protocol_complete": protocol_complete,
        "accreditation": "ACCREDITED_EXECUTION" if accredited else "DECLARED_RESULT",
        "learning_eligible": bool(accredited and resultado in ("positivo", "negativo")),
        "accreditation_reason": (
            "resolved_authoritative_execution_receipt"
            if accredited
            else (
                "incomplete_discriminant_protocol"
                if not protocol_complete
                else "no_authoritative_matching_execution_receipt"
            )
        ),
        "condiciones": condiciones[:400],
        "registrado_at": registered_at,
        "autor": "humano/experimento",
    }
    _append_historial(path, {**registro, "tipo": "resultado_observado"})
    return registro


def lecciones_previas(
    query: str, directory: Path | None = None, limit: int = 3,
    *, execution_resolver: Callable[[str], dict[str, Any] | None] | None = None,
) -> list[str]:
    """Lecciones registradas pertinentes a la consulta (paso 5 del circuito).

    Un resultado elegible vuelve a la búsqueda como aprendizaje trazable y
    acotado: se informa qué se observó en una ejecución acreditada bajo su
    protocolo; no se convierte automáticamente en afirmación causal general.
    """
    path = _dossiers_dir(directory) / "dossiers.jsonl"
    if not path.exists() or limit <= 0:
        return []
    q = (query or "").casefold()
    dossiers, ambiguos, resultados = _leer_historial(path)
    if ambiguos:
        warnings.warn(
            "Historial ambiguo: resultados excluidos del aprendizaje; registros conservados",
            RuntimeWarning,
            stacklevel=2,
        )
    # Latest revision wins for one stable accredited observation identity.
    # Corrections remain in JSONL but never become independent lessons.
    effective_results: dict[str, dict[str, Any]] = {}
    for res in resultados:
        observation_id = str(res.get("observation_id") or "")
        if (
            not observation_id
            or res.get("result_semantics_version") != DOSSIER_RESULT_SEMANTICS_VERSION
        ):
            continue
        effective_results[observation_id] = res

    out: list[str] = []
    for res in effective_results.values():
        identity = res.get("dossier_id", "")
        if identity in ambiguos or identity not in dossiers:
            continue
        if res.get("accreditation") != "ACCREDITED_EXECUTION":
            continue
        if res.get("result_semantics_version") != DOSSIER_RESULT_SEMANTICS_VERSION:
            # Preserve legacy observations but never reactivate old derived
            # lessons after semantic/accreditation rules become stricter.
            continue
        if res.get("receipt_authority") != "EXECUTION_RESOLVER":
            # Legacy/caller-declared receipts are preserved but never promoted
            # to learning evidence after the authoritative-resolver contract.
            continue
        if res.get("learning_eligible") is not True:
            # INDETERMINATE is an observed state, not a learning reward/lesson.
            continue
        # Persisted accreditation records what was accepted at write time; it
        # is not itself authority after restart. Re-resolve the execution on
        # every learning read and fail closed if live authority is unavailable.
        if execution_resolver is None:
            continue
        execution_id = res.get("execution_id")
        protocol_version = res.get("protocol_version")
        if not _exact_identity_text(execution_id) or not _exact_identity_text(protocol_version):
            continue
        try:
            authoritative_receipt = _normalizar_execution_receipt(
                execution_resolver(execution_id)
            )
        except Exception:  # resolver failure cannot reactivate stored evidence
            continue
        d = dossiers[identity]
        if not _execution_receipt_matches(
            d,
            authoritative_receipt,
            resultado=str(res.get("resultado") or ""),
            execution_id=execution_id,
            protocol_version=protocol_version,
        ):
            continue
        if res.get("resultado") not in ("positivo", "negativo", "indeterminado"):
            continue
        problema = str(d.get("problema", "")).casefold()
        if q and not any(w in problema for w in q.split() if len(w) >= 4):
            continue
        out.append(
            f"{res['dossier_id']}: en ejecución acreditada se observó "
            f"'{res['resultado']}' para el contraste del mecanismo "
            f"'{str(d.get('mecanismo', ''))[:120]}' "
            f"(protocolo={res.get('protocol_version', '')[:80]}; "
            f"condiciones: {res.get('condiciones', '')[:120]}). "
            "Alcance: resultado del contraste ejecutado, no causalidad general."
        )
        if len(out) >= limit:
            break
    return out
