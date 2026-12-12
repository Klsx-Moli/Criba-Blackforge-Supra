"""BLACKFORGE cases cross to SUPRA as dossiers; conclusions never self-validate.

One SUPRA authority (C1): BLACKFORGE does not start its own service.  It builds
a dossier from its defensive case and sends it through the canonical
``SupraClient`` used by Shadow.  This module owns the case lineage contract
(C3) and the promotion rule (C4):

* a BLACKFORGE conclusion is ``MECHANISM_PROPOSED_UNVALIDATED`` while its
  evidence was only GENERATED/SIMULATED/DECLARED_EXTERNALLY;
* SUPRA can validate only a case that carries OBSERVED_ACCREDITED evidence and
  whose readback reports verification PASS;
* the scientific status is always its own channel, never merged into the
  workflow verdict.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

EVIDENCE_ORIGINS = (
    "GENERATED",
    "SIMULATED",
    "DECLARED_EXTERNALLY",
    "OBSERVED_ACCREDITED",
)
OBSERVED_ACCREDITED = "OBSERVED_ACCREDITED"

# Honest promotion states.  ``VALIDATED`` exists only for the full proof.
MECHANISM_PROPOSED_UNVALIDATED = "MECHANISM_PROPOSED_UNVALIDATED"
NOT_VALIDATED = "NOT_VALIDATED"
VALIDATED = "VALIDATED"

_PROJECT_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def canonical_sha256(payload: Any) -> str:
    """Digest of the canonical JSON form; identity is never a label."""
    text = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _exact(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be exact non-blank text")
    return value


def _origins(values: list[str] | tuple[str, ...] | set[str]) -> tuple[str, ...]:
    normalized = tuple(sorted({_exact(item, "evidence origin") for item in values}))
    unknown = [item for item in normalized if item not in EVIDENCE_ORIGINS]
    if unknown:
        raise ValueError(f"unknown evidence origin: {unknown[0]}")
    return normalized


@dataclass(frozen=True)
class CaseLineage:
    """What crossed from BLACKFORGE to SUPRA, bound by one fingerprint."""

    case_id: str
    revision: int
    scope: tuple[str, ...]
    authorization: str
    evidence_origins: tuple[str, ...]
    mechanism_version: str
    protocol_version: str
    fingerprint: str

    def payload(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "revision": self.revision,
            "scope": list(self.scope),
            "authorization": self.authorization,
            "evidence_origins": list(self.evidence_origins),
            "mechanism_version": self.mechanism_version,
            "protocol_version": self.protocol_version,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.payload(), "fingerprint": self.fingerprint}


def _lineage_payload(
    *,
    case_id: str,
    revision: int,
    scope: tuple[str, ...],
    authorization: str,
    origins: tuple[str, ...],
    mechanism_version: str,
    protocol_version: str,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "revision": revision,
        "scope": list(scope),
        "authorization": authorization,
        "evidence_origins": list(origins),
        "mechanism_version": mechanism_version,
        "protocol_version": protocol_version,
    }


def build_lineage(
    *,
    case_id: str,
    revision: int,
    scope: tuple[str, ...] | list[str],
    authorization: str,
    evidence_origins: tuple[str, ...] | list[str] | set[str],
    mechanism: str,
    protocol: str,
) -> CaseLineage:
    """Freeze one case identity; every field participates in the fingerprint."""
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be an integer >= 1")
    clean_scope = tuple(_exact(item, "scope item") for item in scope)
    if not clean_scope:
        raise ValueError("scope must name at least one asset or boundary")
    origins = _origins(evidence_origins)
    if not origins:
        raise ValueError("evidence_origins must declare what evidence exists")
    payload = _lineage_payload(
        case_id=_exact(case_id, "case_id"),
        revision=revision,
        scope=clean_scope,
        authorization=_exact(authorization, "authorization"),
        origins=origins,
        mechanism_version=canonical_sha256(_exact(mechanism, "mechanism")),
        protocol_version=canonical_sha256(_exact(protocol, "protocol")),
    )
    return CaseLineage(
        case_id=payload["case_id"],
        revision=payload["revision"],
        scope=clean_scope,
        authorization=payload["authorization"],
        evidence_origins=origins,
        mechanism_version=payload["mechanism_version"],
        protocol_version=payload["protocol_version"],
        fingerprint=canonical_sha256(payload),
    )


def lineage_from_case(case: Any) -> CaseLineage:
    """Lineage of a ``DefensiveCase`` (workflow, authz and evidence included)."""
    plan = getattr(case, "plan", None)
    mechanism = json.dumps(
        plan.to_dict() if plan is not None else {"plan": "NOT_SEALED"},
        ensure_ascii=False, sort_keys=True, default=str,
    )
    pair = case.competing_hypotheses()
    protocol = json.dumps(
        [
            [h.hypothesis_id, h.prediction, h.mechanism]
            for h in (pair or ())
        ]
        or {"hypotheses": "LESS_THAN_TWO"},
        ensure_ascii=False, sort_keys=True,
    )
    authorization = str(getattr(case.authorization, "value", case.authorization))
    live, why = case.authorization_is_live()
    origins = sorted({item.origin.value for item in case.evidence})
    return build_lineage(
        case_id=case.case_id,
        revision=case.revision,
        scope=[*case.assets, *[f"exclusion:{item}" for item in case.exclusions]],
        authorization=f"{authorization}{'' if live else f' ({why})'}",
        evidence_origins=origins or ["GENERATED"],
        mechanism=mechanism,
        protocol=protocol,
    )


def project_id_for_case(case_id: str) -> str:
    """Storage-safe SUPRA project id derived from the case, stable for readback."""
    clean = _PROJECT_ID_UNSAFE.sub("-", case_id).strip("-")[:56]
    if not clean:
        raise ValueError("case_id cannot produce a SUPRA project id")
    return f"bf-{clean}"


def build_case_dossier(
    lineage: CaseLineage,
    *,
    problema: str,
    hipotesis: str,
    mecanismo: str,
    prueba: Mapping[str, str],
    contexto: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """CRIBA dossier envelope carrying the full BLACKFORGE case lineage.

    The SUPRA envelope forbids unknown top-level keys, so the lineage travels
    inside ``interpretacion.provenance`` (a declared diagnostic channel that
    SUPRA preserves verbatim in its planning receipt) and is recoverable with
    :func:`lineage_from_dossier`.
    """
    claim = _exact(hipotesis, "hipotesis")[:800]
    required_proof = (
        "afirmacion_decisiva", "alternativa_explicativa", "intervencion_prueba",
        "observable", "resultado_favorable_mecanismo",
        "resultado_favorable_alternativa", "regla_decision", "condicion_fracaso",
    )
    proof = {field: _exact(prueba.get(field), field)[:400] for field in required_proof}
    proof["estado_prueba"] = "NO_EJECUTADA"
    provenance: dict[str, Any] = {
        "case_lineage": lineage.to_dict(),
        "evidence_origins": list(lineage.evidence_origins),
        "product": "BLACKFORGE",
    }
    if contexto:
        provenance.update(dict(contexto))
    dossier: dict[str, Any] = {
        "dossier_id": f"dossier-{uuid4().hex}",
        "candidate_id": f"{lineage.case_id}@{lineage.revision}",
        "claim_id": "claim-" + hashlib.sha256(claim.encode("utf-8")).hexdigest()[:16],
        "mechanism_version": lineage.mechanism_version,
        "protocol_version": lineage.protocol_version,
        "problema": _exact(problema, "problema")[:400],
        "hipotesis": claim,
        "mecanismo": _exact(mecanismo, "mecanismo")[:800],
        "prueba_discriminante": proof,
        "interpretacion": {"provenance": provenance},
        "estado": "SUPRA_EJECUCION_PENDIENTE",
        "creado_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    return dossier


def lineage_from_dossier(dossier: Mapping[str, Any]) -> CaseLineage:
    """Recover and re-verify the lineage from a dossier or its SUPRA receipt."""
    try:
        raw = dossier["interpretacion"]["provenance"]["case_lineage"]
        origins = dossier["interpretacion"]["provenance"]["evidence_origins"]
    except (KeyError, TypeError) as exc:
        raise ValueError("dossier does not carry a BLACKFORGE case lineage") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("case lineage must be an object")
    clean_scope = tuple(_exact(item, "scope item") for item in raw.get("scope") or ())
    clean_origins = _origins(origins)
    revision = raw.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be an integer >= 1")
    payload = _lineage_payload(
        case_id=_exact(raw.get("case_id"), "case_id"),
        revision=revision,
        scope=clean_scope,
        authorization=_exact(raw.get("authorization"), "authorization"),
        origins=clean_origins,
        mechanism_version=_exact(raw.get("mechanism_version"), "mechanism_version"),
        protocol_version=_exact(raw.get("protocol_version"), "protocol_version"),
    )
    canonical = re.compile(r"^sha256:[0-9a-f]{64}$")
    for field in ("mechanism_version", "protocol_version"):
        if not canonical.fullmatch(payload[field]):
            raise ValueError(f"{field} must be canonical sha256:<64 lowercase hex>")
    if canonical_sha256(payload) != raw.get("fingerprint"):
        raise ValueError("case lineage fingerprint does not match its content")
    return CaseLineage(
        case_id=payload["case_id"],
        revision=payload["revision"],
        scope=clean_scope,
        authorization=payload["authorization"],
        evidence_origins=clean_origins,
        mechanism_version=payload["mechanism_version"],
        protocol_version=payload["protocol_version"],
        fingerprint=raw["fingerprint"],
    )


@dataclass(frozen=True)
class PromotionVerdict:
    status: str
    reason: str
    observed_evidence: bool
    supra_verification: str
    scientific_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "observed_evidence": self.observed_evidence,
            "supra_verification": self.supra_verification,
            "scientific_status": self.scientific_status,
        }


def promotion_verdict(
    lineage: CaseLineage, supra_read: Mapping[str, Any] | None
) -> PromotionVerdict:
    """C4: BLACKFORGE conclusions cannot be promoted without observed evidence.

    The SUPRA channels stay separate: a workflow PASS is not a scientific
    validation and vice versa.
    """
    observed = OBSERVED_ACCREDITED in lineage.evidence_origins
    verification = "NOT_OBSERVED"
    scientific = "NOT_OBSERVED"
    if supra_read is not None:
        verification = str(supra_read.get("verification_status") or "NOT_DECLARED")
        scientific = str(supra_read.get("scientific_status") or "NOT_DECLARED")
    if not observed:
        return PromotionVerdict(
            MECHANISM_PROPOSED_UNVALIDATED,
            "EVIDENCE_ORIGIN_NOT_OBSERVED_ACCREDITED",
            False, verification, scientific,
        )
    if supra_read is None:
        return PromotionVerdict(
            NOT_VALIDATED, "NO_SUPRA_READBACK", True, verification, scientific,
        )
    if verification != "PASS":
        return PromotionVerdict(
            NOT_VALIDATED, f"SUPRA_VERIFICATION_{verification}", True,
            verification, scientific,
        )
    return PromotionVerdict(
        VALIDATED, "OBSERVED_ACCREDITED_EVIDENCE_AND_SUPRA_PASS", True,
        verification, scientific,
    )


def send_case_dossier(
    dossier: Mapping[str, Any],
    lineage: CaseLineage,
    *,
    objective: str,
    transport: Any = None,
) -> dict[str, Any]:
    """Send through the canonical client and read the same project back (C5).

    One SUPRA authority: this uses the same ``SupraClient`` as Shadow, never a
    second service.  The readback keeps the workflow, verification, execution
    and scientific channels separate and the promotion verdict is computed
    from the declared lineage, never from the workflow result alone.
    """
    from .integrations.supra_client import SupraClient, SupraClientError

    if lineage_from_dossier(dossier) != lineage:
        raise ValueError("El dossier no corresponde al caso y revisión seleccionados")
    project_id = project_id_for_case(lineage.case_id)
    with SupraClient(transport=transport) as supra:
        health = supra.health()
        if health.service != "supra-agentic-taskmaster":
            raise ValueError(
                f"El servicio SUPRA no se identifica: {health.service!r}"
            )
        sent = supra.run_project(
            objective=objective,
            project_id=project_id,
            criba_dossier=dict(dossier),
            use_model=False,
            allow_disruptive=False,
        )
        read = supra.get_project(project_id)
    read_receipt = read.posture.criba_dossier_receipt
    sent_receipt = sent.posture.get("criba_dossier_receipt")
    fields = (
        "criba_dossier_id", "criba_candidate_id", "claim_id",
        "mechanism_version", "protocol_version", "integration_version",
        "payload_fingerprint", "request_fingerprint",
    )
    if read_receipt is None or not isinstance(sent_receipt, dict) or any(
        getattr(read_receipt, key) != sent_receipt.get(key) for key in fields
    ):
        raise SupraClientError("La lectura de SUPRA no coincide con el dossier enviado")
    payload = read.model_dump()
    return {
        "project_id": project_id,
        "idempotent_replay": sent.idempotent_replay,
        "health": health.model_dump(),
        "read": payload,
        "promotion": promotion_verdict(lineage, payload).to_dict(),
    }


__all__ = [
    "EVIDENCE_ORIGINS",
    "MECHANISM_PROPOSED_UNVALIDATED",
    "NOT_VALIDATED",
    "OBSERVED_ACCREDITED",
    "VALIDATED",
    "CaseLineage",
    "PromotionVerdict",
    "build_case_dossier",
    "build_lineage",
    "canonical_sha256",
    "lineage_from_case",
    "lineage_from_dossier",
    "project_id_for_case",
    "promotion_verdict",
    "send_case_dossier",
]
