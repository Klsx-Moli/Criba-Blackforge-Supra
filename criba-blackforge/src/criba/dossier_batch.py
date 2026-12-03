"""Crash-recoverable local dossier batches; never auto-retry an uncertain POST.

The journal is a durable *local intention*, not proof of remote execution or
scientific evidence. All transitions share the dossier JSONL advisory lock.
"""
from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any, TypeGuard, cast
from uuid import uuid4

from . import supra_dossier as sd
from .json_guard import require_bounded_json_nesting

SCHEMA = "criba-dossier-batch/1"
JOURNAL = "dossier_batches.jsonl"
DISPATCH_POLICY = "criba-single-worker-dispatch/1"


def _exact(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _canonical(value: Any) -> bytes:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    require_bounded_json_nesting(payload)
    return payload


def _fingerprint(dossiers: list[dict[str, Any]]) -> str:
    return hashlib.sha256(_canonical([sd._contexto(p) for p in dossiers])).hexdigest()


def _validate(dossiers: list[dict[str, Any]]) -> tuple[str | None, str]:
    if not isinstance(dossiers, list) or not dossiers:
        raise ValueError("batch requires at least one dossier")
    if any(not isinstance(p, dict) for p in dossiers):
        raise ValueError("batch dossier must be object")
    ids = [p.get("dossier_id") for p in dossiers]
    candidates = [p.get("candidate_id") for p in dossiers]
    if any(not _exact(i) for i in ids + candidates):
        raise ValueError("batch identities must be exact text")
    if len(set(ids)) != len(ids) or len(set(candidates)) != len(candidates):
        raise ValueError("batch identities must be unique")
    problems = {p.get("problema") for p in dossiers}
    if len(problems) != 1 or not all(_exact(x) for x in problems):
        raise ValueError("batch problem must be exact and identical")
    runs = [p.get("run_id") for p in dossiers]
    if any(r not in (None, "") and not _exact(r) for r in runs):
        raise ValueError("batch run_id malformed")
    if any(r != runs[0] for r in runs):
        raise ValueError("batch run_id mismatch")
    if any(p.get("estado") != "SUPRA_EJECUCION_PENDIENTE" for p in dossiers):
        raise ValueError("batch contains non-pending dossier")
    _canonical(dossiers)
    return cast(str | None, runs[0] or None), cast(str, next(iter(problems)))


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("batch journal duplicate JSON key")
        result[key] = value
    return result


def _bad_constant(value: str) -> None:
    raise ValueError(f"nonfinite batch journal value: {value}")


def _events(path: Path) -> list[dict[str, Any]]:
    """Fail closed on a torn/corrupt journal, preserving bytes for recovery."""
    if not path.exists():
        return []
    raw = path.read_bytes()
    # A JSON-complete but unterminated tail is not a fsynced JSONL event.
    # The F26 forensic reader already refuses it; production must agree.
    if raw and not raw.endswith(b"\n"):
        raise ValueError("batch journal corrupt: unterminated final JSONL record")
    lines = raw.splitlines(keepends=True)
    result: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        try:
            require_bounded_json_nesting(line)
            rec = json.loads(line, object_pairs_hook=_unique_pairs,
                             parse_constant=_bad_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            # _append_historial inserts a newline after a torn tail, so
            # skipping the tail would make the next replay reject our own
            # append. Never silently convert a torn prefix to trusted history.
            raise ValueError("batch journal corrupt: manual forensic recovery required") from exc
        if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
            raise ValueError("batch journal schema mismatch")
        result.append(rec)
    return result


def _state(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    batches: dict[str, dict[str, Any]] = {}
    runs: dict[str, str] = {}
    for event in events:
        key, kind = event.get("batch_id"), event.get("event")
        if not _exact(key):
            raise ValueError("invalid batch journal identity")
        if kind == "PREPARED":
            if key in batches:
                raise ValueError("duplicate batch preparation")
            dossiers = event.get("dossiers")
            if not isinstance(dossiers, list):
                raise ValueError("batch requires at least one dossier")
            run, problem = _validate(dossiers)
            if event.get("run_id") != run or event.get("problema") != problem:
                raise ValueError("batch intent lineage mismatch")
            if event.get("fingerprint") != _fingerprint(dossiers):
                raise ValueError("batch intent payload mismatch")
            if run:
                if run in runs and runs[run] != key:
                    raise ValueError("same run_id spans conflicting batch intents")
                runs[run] = key
                if key != _batch_id(run, problem):
                    raise ValueError("batch id does not match run")
            batches[key] = {"intent": event, "committed": False,
                            "remote": "NOT_ATTEMPTED", "endpoint": None,
                            "dispatch_started": False,
                            "dispatch_policy": None,
                            "partial_readbacks": {}}
        elif key not in batches:
            raise ValueError("orphan batch event")
        else:
            batch = batches[key]
            if kind == "LOCAL_COMMITTED" and not batch["committed"]:
                batch["committed"] = True
            elif (kind == "REMOTE_UNKNOWN" and batch["committed"]
                  and batch["remote"] == "NOT_ATTEMPTED"):
                ep = event.get("endpoint")
                policy = event.get("dispatch_policy")
                if policy not in (None, DISPATCH_POLICY):
                    raise ValueError("unknown remote dispatch policy")
                if policy is not None and (
                    ep is None or batch["intent"]["run_id"] is None
                ):
                    raise ValueError("remote dispatch policy requires bound run and endpoint")
                batch["endpoint"] = _endpoint_identity(ep) if ep is not None else None
                batch["dispatch_policy"] = policy
                batch["remote"] = "UNKNOWN"
            elif (kind == "REMOTE_DISPATCH_STARTED"
                  and batch["remote"] == "UNKNOWN"
                  and not batch["dispatch_started"]
                  and batch["endpoint"] is not None):
                # Intermediate F24 journals may have a fsynced worker-start
                # marker but not yet have the versioned reservation policy.
                # Replay them for GET/read-only forensics, NEVER authorize POST.
                if (event.get("endpoint") != batch["endpoint"]
                        or event.get("fingerprint") != batch["intent"]["fingerprint"]):
                    raise ValueError("remote dispatch start lineage mismatch")
                batch["dispatch_started"] = True
                if (batch["dispatch_policy"] != DISPATCH_POLICY
                        or batch["intent"]["run_id"] is None):
                    batch["legacy_dispatch_unversioned"] = True
            elif (kind == "REMOTE_PARTIAL_READBACK_OBSERVED"
                  and batch["remote"] == "UNKNOWN"
                  and batch["committed"]
                  and batch["endpoint"] is not None):
                if (event.get("evidence_version") != "criba-batch-partial-readback/1"
                        or event.get("endpoint") != batch["endpoint"]
                        or event.get("fingerprint") != batch["intent"]["fingerprint"]):
                    raise ValueError("partial readback lineage mismatch")
                row = event.get("run")
                identity = row.get("dossier_id") if isinstance(row, dict) else None
                source = next(
                    (d for d in batch["intent"]["dossiers"]
                     if d["dossier_id"] == identity), None,
                )
                if source is None or identity in batch["partial_readbacks"]:
                    raise ValueError("partial readback duplicate or foreign identity")
                minimal = _verified_readbacks([source], [row])[0]
                batch["partial_readbacks"][identity] = minimal
            elif kind == "REMOTE_READBACK_OBSERVED" and batch["remote"] == "UNKNOWN":
                if event.get("evidence_version") is None:
                    # Phase13/14 evidence does not prove top-level execution
                    # channels. Preserve history but require a new verified GET.
                    batch["legacy_readback_unverified"] = True
                    continue
                if event.get("evidence_version") != "criba-batch-readback/2":
                    raise ValueError("unknown remote evidence version")
                if event.get("endpoint") != batch["endpoint"] or batch["endpoint"] is None:
                    raise ValueError("remote readback endpoint mismatch")
                _verified_readbacks(batch["intent"]["dossiers"], event.get("runs"))
                batch["remote"] = "READBACK_OBSERVED"
            else:
                raise ValueError("out-of-order or repeated batch event")
    return batches


def _batch_id(run: str, problem: str) -> str:
    return "batch-" + hashlib.sha256(_canonical([run, problem])).hexdigest()



def _endpoint_identity(value: object) -> str:
    """Identity of configured SUPRA origin, excluding credentials and paths."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("SUPRA endpoint must be exact")
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise ValueError("SUPRA endpoint is not a bare HTTP(S) origin")
    return value.rstrip("/")


def _verified_readbacks(
    dossiers: list[dict[str, Any]], runs: object,
) -> list[dict[str, Any]]:
    """Verify complete persisted planning receipts, return minimal audit facts."""
    from .integrations.supra_client import _dossier_payload_fingerprint

    if not isinstance(runs, list) or len(runs) != len(dossiers):
        raise ValueError("readback must cover entire batch")
    by_id = {d["dossier_id"]: d for d in dossiers}
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    fields = (
        ("dossier_id", "criba_dossier_id"),
        ("candidate_id", "criba_candidate_id"),
        ("claim_id", "claim_id"),
        ("mechanism_version", "mechanism_version"),
        ("protocol_version", "protocol_version"),
    )
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("readback row must be an object")
        identity = run.get("dossier_id")
        if not isinstance(identity, str) or identity not in by_id or identity in seen:
            raise ValueError("readback identity does not cover exact batch")
        seen.add(identity)
        dossier = by_id[identity]
        read = run.get("read")
        if not isinstance(read, dict):
            raise ValueError("readback missing")
        receipt = read.get("receipt")
        if not isinstance(receipt, dict):
            raise ValueError("readback receipt missing")
        project = "astram2-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        if (run.get("project_id") != project
                or read.get("status_source") != "PERSISTED_STATE"
                or read.get("persisted_artifact_status") != "VERIFIED_FROM_ARTIFACT"
                or read.get("scientific_status") != "NOT_VALIDATED"
                or read.get("criba_mechanism_execution_status") != "NOT_EXECUTED"
                or read.get("criba_planning_receipt_status") != "PRESERVED_NOT_EXECUTED"
                or any(receipt.get(remote) != dossier.get(local) for local, remote in fields)
                or receipt.get("receipt_scope") != "PLANNED_DISCRIMINANT_PROTOCOL_ONLY"
                or receipt.get("execution_status") != "NOT_EXECUTED"
                or receipt.get("scientific_status") != "NOT_VALIDATED"
                or receipt.get("integration_version") != "criba-supra/1"
                or receipt.get("payload_fingerprint") != _dossier_payload_fingerprint(dossier)):
            raise ValueError("readback does not bind persisted planning dossier")
        # Do not store remote free text, subjective claims, or provider secrets.
        results.append({
            "dossier_id": identity,
            "project_id": project,
            "read": {
                "receipt": {
                    **{remote: receipt[remote] for _, remote in fields},
                    "receipt_scope": receipt["receipt_scope"],
                    "execution_status": receipt["execution_status"],
                    "scientific_status": receipt["scientific_status"],
                    "integration_version": receipt["integration_version"],
                    "payload_fingerprint": receipt["payload_fingerprint"],
                },
                "status_source": "PERSISTED_STATE",
                "persisted_artifact_status": "VERIFIED_FROM_ARTIFACT",
                "scientific_status": "NOT_VALIDATED",
                "criba_mechanism_execution_status": "NOT_EXECUTED",
                "criba_planning_receipt_status": "PRESERVED_NOT_EXECUTED",
            },
        })
    return results


def _event(kind: str, key: str, **extra: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "event": kind, "batch_id": key, **extra}


def _save_under_lock(directory: Path, key: str,
                     batches: dict[str, dict[str, Any]]) -> dict[str, Any]:
    batch = batches[key]
    dossiers = batch["intent"]["dossiers"]
    history_path = directory / "dossiers.jsonl"
    existing, ambiguous, _ = sd._leer_historial(history_path)
    # Preflight all identities before any append, avoiding avoidable partial commits.
    for dossier in dossiers:
        identity = dossier["dossier_id"]
        if identity in ambiguous or (identity in existing and
                                     sd._contexto(existing[identity]) != sd._contexto(dossier)):
            raise ValueError("batch dossier_id collides with historical content")
    for dossier in dossiers:
        identity = dossier["dossier_id"]
        if identity not in existing:
            sd._append_historial(history_path, dossier)
            existing[identity] = dossier
    if not batch["committed"]:
        sd._append_historial(directory / JOURNAL, _event("LOCAL_COMMITTED", key))
        batch["committed"] = True
    return {"batch_id": key, "dossiers": json.loads(_canonical(dossiers)),
            "remote_state": batch["remote"]}


def _exigir_historial_dossiers_integro_para_post(directory: Path) -> None:
    """Never use the permissive legacy JSONL reader as POST authority.

    The ordinary dossier reader can skip malformed historical rows so that
    forensic recovery remains possible. A *new remote POST*, however, must
    refuse a corrupt-but-parseable source instead of silently trusting only
    its intact prefix. This function is read-only and runs under the lock.
    """
    path = directory / "dossiers.jsonl"
    if not path.exists():
        return
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                raise ValueError("dossier history unterminated before POST")
            try:
                require_bounded_json_nesting(line)
                value = json.loads(
                    line, object_pairs_hook=_unique_pairs,
                    parse_constant=_bad_constant,
                )
            except (UnicodeDecodeError, ValueError, RecursionError,
                    OverflowError) as exc:
                raise ValueError("dossier history corrupt before POST") from exc
            if not isinstance(value, dict) or not _exact(value.get("dossier_id")):
                raise ValueError("dossier history invalid identity before POST")


def comprobar_autorizacion_envio_dossier(
    dossier: dict[str, Any], directory: Path | None = None, *,
    batch_dispatch_id: str | None = None,
    endpoint: str | None = None,
) -> None:
    """Enforce the shared journal boundary for all product POST entrypoints.

    Standalone callers may send only dossiers not owned by a PREPARED batch.
    A batch worker must first have durably claimed its single dispatch, then
    submit exactly a dossier from the original intent to the bound endpoint.
    Read-only check: it neither claims a dispatch nor authorizes retries.
    Recheck immediately before POST because health performs external I/O.
    """
    if not isinstance(dossier, dict) or not _exact(dossier.get("dossier_id")):
        raise ValueError("invalid dossier identity at remote dispatch boundary")
    identity = dossier["dossier_id"]
    run_id = dossier.get("run_id")
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        _exigir_historial_dossiers_integro_para_post(directory)
        state = _state(_events(directory / JOURNAL))
        owners = []
        for key, item in state.items():
            originals = item["intent"]["dossiers"]
            if (any(d["dossier_id"] == identity for d in originals)
                    or (_exact(run_id) and item["intent"]["run_id"] == run_id)):
                owners.append((key, item))
        if not owners:
            if batch_dispatch_id is not None:
                raise ValueError("claimed batch lacks submitted dossier")
            return
        if batch_dispatch_id is None:
            raise ValueError("batch-managed dossier cannot use standalone POST")
        if len(owners) != 1 or owners[0][0] != batch_dispatch_id:
            raise ValueError("batch dispatch identity or lineage mismatch")
        _key, batch = owners[0]
        if (not batch["committed"] or batch["remote"] != "UNKNOWN"
                or not batch["dispatch_started"]
                or batch["dispatch_policy"] != DISPATCH_POLICY
                or not _exact(endpoint)
                or batch["endpoint"] != _endpoint_identity(endpoint)):
            raise ValueError("batch worker has no valid claimed dispatch authority")
        original = next(
            (d for d in batch["intent"]["dossiers"] if d["dossier_id"] == identity),
            None,
        )
        if original is None or _canonical(original) != _canonical(dossier):
            raise ValueError("submitted dossier differs from original batch intent")
        stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        if (identity in ambiguous or identity not in stored
                or sd._contexto(original) != sd._contexto(stored[identity])):
            raise ValueError("batch-managed dossier history missing or changed")


def guardar_lote_dossiers(dossiers: list[dict[str, Any]],
                          directory: Path | None = None) -> dict[str, Any]:
    """Fsync intent, replay missing dossiers, fsync commit. No remote calls.

    Repreparing an existing run with new random dossier IDs reuses the original
    durable IDs. Conflicting contents for that run are rejected, not overwritten.
    """
    run, problem = _validate(dossiers)
    fingerprint = _fingerprint(dossiers)
    key = _batch_id(run, problem) if run else "legacy-batch-" + uuid4().hex
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        previous = batches.get(key)
        if previous is not None:
            if previous["intent"]["fingerprint"] != fingerprint:
                raise ValueError("run_id reused with conflicting batch content")
        else:
            if run and any(b["intent"]["run_id"] == run for b in batches.values()):
                raise ValueError("same run_id cannot span distinct problems/batches")
            intent = _event("PREPARED", key, run_id=run, problema=problem,
                            fingerprint=fingerprint,
                            dossiers=json.loads(_canonical(dossiers)))
            sd._append_historial(directory / JOURNAL, intent)
            batches[key] = {"intent": intent, "committed": False,
                            "remote": "NOT_ATTEMPTED"}
        result = _save_under_lock(directory, key, batches)
        result["replayed"] = previous is not None
        result["path"] = str(directory / "dossiers.jsonl")
        return result


def buscar_lote_por_sesion(
    run_id: str, problema: str, directory: Path | None = None,
) -> dict[str, Any] | None:
    """Find a durable PREPARED intent by exact run and problem, without POST.

    Archive snapshots saved *before* a remote reservation lack batch fields.
    The journal, not a reconstructed dossier or archived UI hint, determines
    whether this run already has a reserved remote attempt.

    Returns None only if this run has no PREPARED record. A conflicting
    problem, invalid/ambiguous replay, incomplete local commit or altered
    dossier is never silently reclassified as a new batch.
    """
    if not _exact(run_id) or not _exact(problema):
        raise ValueError("session lookup requires exact run_id and problem")
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        state = _state(_events(directory / JOURNAL))
        found = [
            (key, batch)
            for key, batch in state.items()
            if batch["intent"]["run_id"] == run_id
        ]
        if not found:
            return None
        if len(found) != 1:
            raise ValueError("ambiguous run_id in batch journal")
        key, batch = found[0]
        intent = batch["intent"]
        if intent["problema"] != problema:
            raise ValueError("archived session problem conflicts with batch journal")
        if batch["committed"]:
            stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
            if any(
                d["dossier_id"] in ambiguous
                or d["dossier_id"] not in stored
                or sd._contexto(stored[d["dossier_id"]]) != sd._contexto(d)
                for d in intent["dossiers"]
            ):
                raise ValueError("batch journal references missing or changed local dossier history")
        return {
            "batch_id": key,
            "remote_state": batch["remote"],
            "committed": batch["committed"],
            "run_id": run_id,
            "problema": problema,
            "dossiers": [d["dossier_id"] for d in intent["dossiers"]],
            "dossiers_path": str(directory / "dossiers.jsonl"),
        }


def recuperar_lotes_pendientes(directory: Path | None = None) -> list[str]:
    """Resume local-only pending intents across restarts. Never issue POST."""
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        restored: list[str] = []
        for key, batch in batches.items():
            if not batch["committed"]:
                _save_under_lock(directory, key, batches)
                restored.append(key)
        return restored


def reservar_primer_envio_preparado(
    batch_id: str, run_id: str, problema: str, *,
    endpoint: str, directory: Path | None = None,
) -> dict[str, Any]:
    """Atomically reserve ONE initial POST from an original fsynced PREPARED.

    Explicit operator action is a caller/UI contract; this function does not
    prompt, call a provider, execute a mechanism or retry UNKNOWN. It replays
    journal lineage and verifies all original dossier bytes under the same
    lock that writes REMOTE_UNKNOWN. Dossiers returned are the original
    immutable-intent snapshot, never reconstructed from current UI proposals.
    """
    if not all(_exact(v) for v in (batch_id, run_id, problema)):
        raise ValueError("first dispatch requires exact batch/run/problem")
    origin = _endpoint_identity(endpoint)
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        batch = batches.get(batch_id)
        if batch is None:
            raise ValueError("first dispatch batch is absent from original journal")
        intent = batch["intent"]
        if (intent["run_id"] != run_id or intent["problema"] != problema
                or batch_id != _batch_id(run_id, problema)):
            raise ValueError("first dispatch conflicts with PREPARED lineage")
        if not batch["committed"]:
            raise ValueError("first dispatch local commit is incomplete")
        if batch["remote"] != "NOT_ATTEMPTED":
            raise ValueError("first dispatch already reserved; GET-only recovery required")
        original = intent["dossiers"]
        stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        if any(
            d["dossier_id"] in ambiguous
            or d["dossier_id"] not in stored
            or sd._contexto(stored[d["dossier_id"]]) != sd._contexto(d)
            for d in original
        ):
            raise ValueError("first dispatch original local dossier history changed")
        # No remote transport can start before this fsynced write-ahead marker.
        sd._append_historial(
            directory / JOURNAL,
            _event("REMOTE_UNKNOWN", batch_id, endpoint=origin,
                   dispatch_policy=DISPATCH_POLICY),
        )
        return {
            "batch_id": batch_id, "run_id": run_id, "problema": problema,
            "dossiers": json.loads(_canonical(original)),
            "path": str(directory / "dossiers.jsonl"),
            "endpoint": origin,
            "remote_state": "UNKNOWN",
            "reserved": True,
        }


def marcar_envio_incierto(
    batch_id: str, directory: Path | None = None, *, endpoint: str | None = None,
) -> bool:
    """Write-ahead remote UNKNOWN. False means NEVER automatically re-POST."""
    if not _exact(batch_id):
        raise ValueError("batch_id invalid")
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        batch = batches.get(batch_id)
        if batch is None or not batch["committed"]:
            raise ValueError("batch has no durable local commit")
        if batch["intent"]["run_id"] is None:
            raise ValueError("remote batch requires original run_id")
        if batch["remote"] != "NOT_ATTEMPTED":
            return False
        # A forged LOCAL_COMMITTED marker must not authorize remote dispatch.
        stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        for dossier in batch["intent"]["dossiers"]:
            identity = dossier["dossier_id"]
            if (identity in ambiguous or identity not in stored
                    or sd._contexto(stored[identity]) != sd._contexto(dossier)):
                raise ValueError("local dossier history is not committed")
        # New remote reservations cannot be unbound. Phase13/14 records remain
        # readable but are never silently assigned today's endpoint.
        bound_endpoint = _endpoint_identity(endpoint)
        sd._append_historial(directory / JOURNAL,
                            _event("REMOTE_UNKNOWN", batch_id, endpoint=bound_endpoint,
                                   dispatch_policy=DISPATCH_POLICY))
        return True


def reclamar_inicio_envio_remoto(
    batch_id: str, dossiers: list[dict[str, Any]],
    directory: Path | None = None, *, endpoint: str | None = None,
) -> list[dict[str, Any]]:
    """Claim a single worker dispatch before any external transport.

    The durable REMOTE_UNKNOWN reservation alone does not prevent two
    independently scheduled workers from posting the same original batch.
    This second fsynced event prevents more than one *worker attempt* across
    retries and restarts, without claiming that any HTTP POST occurred.
    A crash after the claim leaves UNKNOWN and requires GET-only recovery.
    """
    if not _exact(batch_id):
        raise ValueError("remote dispatch requires exact batch id")
    origin = _endpoint_identity(endpoint)
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        batch = batches.get(batch_id)
        if (batch is None or not batch["committed"]
                or batch["remote"] != "UNKNOWN"
                or batch.get("dispatch_started")):
            raise ValueError("remote dispatch already claimed or not pending UNKNOWN")
        if batch.get("dispatch_policy") != DISPATCH_POLICY:
            # Historical UNKNOWN may already have POSTed before this event
            # existed. An unversioned marker cannot be promoted to a new POST.
            raise ValueError("historical UNKNOWN has no single-worker dispatch authority")
        if batch["endpoint"] != origin:
            raise ValueError("remote dispatch endpoint differs from journal")
        original = batch["intent"]["dossiers"]
        if (not isinstance(dossiers, list)
                or _canonical(dossiers) != _canonical(original)):
            raise ValueError("remote dispatch payload differs from original PREPARED")
        stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        if any(
            d["dossier_id"] in ambiguous
            or d["dossier_id"] not in stored
            or sd._contexto(stored[d["dossier_id"]]) != sd._contexto(d)
            for d in original
        ):
            raise ValueError("remote dispatch local dossier history changed")
        # Detached source owned by the worker. Later mutations to the input
        # list cannot change the exact on-wire payload after the fsynced claim.
        safe_payload: list[dict[str, Any]] = json.loads(_canonical(original))
        sd._append_historial(
            directory / JOURNAL,
            _event("REMOTE_DISPATCH_STARTED", batch_id, endpoint=origin,
                   fingerprint=batch["intent"]["fingerprint"]),
        )
        return safe_payload


def registrar_readback_parcial(
    batch_id: str, run: dict[str, Any],
    directory: Path | None = None, *, endpoint: str | None = None,
) -> bool:
    """Persist ONE verified GET planning receipt without confirming the batch.

    No remote calls, no POST, no mechanism execution. A partial observation
    NEVER changes remote=UNKNOWN into READBACK_OBSERVED. Exact duplicates are
    idempotent; conflicting observations and orphan IDs fail closed.
    """
    if not _exact(batch_id):
        raise ValueError("partial readback batch id invalid")
    origin = _endpoint_identity(endpoint)
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        batch = batches.get(batch_id)
        if batch is None or not batch["committed"]:
            raise ValueError("partial readback has no committed local intent")
        if batch["endpoint"] != origin:
            raise ValueError("partial readback endpoint mismatch")
        if batch["remote"] == "READBACK_OBSERVED":
            # Complete v2 historical evidence is already stronger than an
            # additional standalone partial marker. This does not mean that
            # the current GET has been verified.
            return False
        if batch["remote"] != "UNKNOWN":
            raise ValueError("partial readback requires an uncertain remote batch")
        identity = run.get("dossier_id") if isinstance(run, dict) else None
        original = next(
            (d for d in batch["intent"]["dossiers"]
             if d["dossier_id"] == identity), None,
        )
        if original is None:
            raise ValueError("partial readback dossier not in original batch")
        history, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        if any(
            d["dossier_id"] in ambiguous
            or d["dossier_id"] not in history
            or sd._contexto(history[d["dossier_id"]]) != sd._contexto(d)
            for d in batch["intent"]["dossiers"]
        ):
            raise ValueError("partial readback local dossier history changed")
        minimal = _verified_readbacks([original], [run])[0]
        old = batch["partial_readbacks"].get(identity)
        if old is not None:
            if old != minimal:
                raise ValueError("partial readback conflicts with prior receipt")
            return False
        sd._append_historial(
            directory / JOURNAL,
            _event("REMOTE_PARTIAL_READBACK_OBSERVED", batch_id,
                   endpoint=origin,
                   evidence_version="criba-batch-partial-readback/1",
                   fingerprint=batch["intent"]["fingerprint"], run=minimal),
        )
        return True


def marcar_readback_observado(
    batch_id: str, runs: list[dict[str, Any]],
    directory: Path | None = None, *, endpoint: str | None = None,
) -> None:
    """Persist only fully bound GET evidence; no scientific promotion.

    A legacy unbound Phase13 marker never authorizes this transition.
    """
    if not _exact(batch_id):
        raise ValueError("batch_id invalid")
    directory = sd._dossiers_dir(directory)
    with sd._historial_exclusive(directory):
        batches = _state(_events(directory / JOURNAL))
        batch = batches.get(batch_id)
        if batch is None or batch["remote"] != "UNKNOWN":
            raise ValueError("remote attempt not pending UNKNOWN")
        if batch["endpoint"] is None or _endpoint_identity(endpoint) != batch["endpoint"]:
            raise ValueError("remote endpoint is unbound or changed")
        stored, ambiguous, _ = sd._leer_historial(directory / "dossiers.jsonl")
        if any(d["dossier_id"] in ambiguous or d["dossier_id"] not in stored or
               sd._contexto(stored[d["dossier_id"]]) != sd._contexto(d)
               for d in batch["intent"]["dossiers"]):
            raise ValueError("local history changed before remote reconciliation")
        minimal = _verified_readbacks(batch["intent"]["dossiers"], runs)
        sd._append_historial(
            directory / JOURNAL,
            _event("REMOTE_READBACK_OBSERVED", batch_id, endpoint=batch["endpoint"],
                   evidence_version="criba-batch-readback/2", runs=minimal),
        )
