"""C3/C4 - BLACKFORGE case lineage and the promotion rule.

A lineage is only useful if every field that describes the case participates
in its fingerprint, and a promotion is only honest if a generated conclusion
can never become validated.  Each test below breaks one of those claims.
"""
from __future__ import annotations

import pytest
from criba import blackforge_supra_bridge as bridge


def _lineage(**overrides):
    fields = {
        "case_id": "case-2026-12-09",
        "revision": 1,
        "scope": ("snapshot:authz-1", "exclusion:no-real-system"),
        "authorization": "GRANTED",
        "evidence_origins": ["GENERATED"],
        "mechanism": "rule directa presente",
        "protocol": "H1 predice DIRECT; H2 predice INHERITED",
    }
    fields.update(overrides)
    return bridge.build_lineage(**fields)


def test_lineage_identity_fields_are_hashed_not_labelled():
    lineage = _lineage()
    assert lineage.mechanism_version.startswith("sha256:")
    assert lineage.protocol_version.startswith("sha256:")
    assert len(lineage.mechanism_version) == len("sha256:") + 64
    assert len(lineage.fingerprint) == len("sha256:") + 64
    assert lineage.to_dict()["fingerprint"] == lineage.fingerprint


@pytest.mark.parametrize("field,value", [
    ("case_id", "case-other"),
    ("revision", 2),
    ("scope", ("snapshot:authz-2",)),
    ("authorization", "DENIED"),
    ("evidence_origins", ["OBSERVED_ACCREDITED"]),
    ("mechanism", "otro mecanismo"),
    ("protocol", "otro protocolo"),
])
def test_every_lineage_field_changes_the_fingerprint(field, value):
    assert _lineage(**{field: value}).fingerprint != _lineage().fingerprint


@pytest.mark.parametrize("bad", ["MADE_UP", "", "GENERATED "])
def test_unknown_or_inexact_evidence_origin_is_rejected(bad):
    with pytest.raises(ValueError, match="evidence origin"):
        _lineage(evidence_origins=["GENERATED", bad])


def test_empty_origin_set_is_rejected_not_assumed():
    with pytest.raises(ValueError, match="declare what evidence"):
        _lineage(evidence_origins=[])


def test_dossier_carries_the_lineage_and_is_not_validated_by_construction():
    lineage = _lineage()
    dossier = bridge.build_case_dossier(
        lineage,
        problema="Permisos excesivos de un agente",
        hipotesis="El permiso se hereda de un rol",
        mecanismo="herencia rol -> regla",
        prueba={
            "afirmacion_decisiva": "la ruta resuelta incluye un rol",
            "alternativa_explicativa": "regla directa al usuario",
            "intervencion_prueba": "resolver el modelo con el export declarativo",
            "observable": "modelo resuelve INHERITED con ruta",
            "resultado_favorable_mecanismo": "ruta con rol",
            "resultado_favorable_alternativa": "sin ruta, regla directa",
            "regla_decision": "INHERITED -> H2; DIRECT -> H1",
            "condicion_fracaso": "veredicto ABSENT o INDETERMINATE",
        },
    )
    # The SUPRA envelope forbids unknown top-level keys: the lineage travels in
    # the declared interpretation provenance and is recoverable from it.
    assert "case_lineage" not in dossier and "evidence_origins" not in dossier
    assert bridge.lineage_from_dossier(dossier) == lineage
    assert dossier["mechanism_version"] == lineage.mechanism_version
    assert dossier["protocol_version"] == lineage.protocol_version
    assert dossier["candidate_id"] == "case-2026-12-09@1"
    assert dossier["estado"] == "SUPRA_EJECUCION_PENDIENTE"
    assert dossier["prueba_discriminante"]["estado_prueba"] == "NO_EJECUTADA"


def test_lineage_recovered_from_a_dossier_rejects_tampering():
    lineage = _lineage()
    dossier = bridge.build_case_dossier(
        lineage,
        problema="p", hipotesis="h", mecanismo="m",
        prueba={
            "afirmacion_decisiva": "a", "alternativa_explicativa": "b",
            "intervencion_prueba": "i", "observable": "o",
            "resultado_favorable_mecanismo": "r1",
            "resultado_favorable_alternativa": "r2",
            "regla_decision": "rd", "condicion_fracaso": "cf",
        },
    )
    dossier["interpretacion"]["provenance"]["case_lineage"]["authorization"] = "DENIED"
    with pytest.raises(ValueError, match="fingerprint"):
        bridge.lineage_from_dossier(dossier)


def test_dossier_requires_the_discriminant_proof_fields():
    with pytest.raises(ValueError, match="must be exact non-blank text"):
        bridge.build_case_dossier(
            _lineage(),
            problema="p", hipotesis="h", mecanismo="m",
            prueba={"afirmacion_decisiva": "a"},
        )


def _read(verification: str = "PASS", scientific: str = "NOT_VALIDATED"):
    return {
        "verification_status": verification,
        "scientific_status": scientific,
    }


def test_generated_conclusion_is_never_validated_even_with_supra_pass():
    verdict = bridge.promotion_verdict(_lineage(), _read())
    assert verdict.status == bridge.MECHANISM_PROPOSED_UNVALIDATED
    assert verdict.reason == "EVIDENCE_ORIGIN_NOT_OBSERVED_ACCREDITED"
    assert verdict.supra_verification == "PASS"
    assert verdict.scientific_status == "NOT_VALIDATED"


@pytest.mark.parametrize("origin", ["SIMULATED", "DECLARED_EXTERNALLY"])
def test_other_non_observed_origins_are_never_validated(origin):
    verdict = bridge.promotion_verdict(_lineage(evidence_origins=[origin]), _read())
    assert verdict.status == bridge.MECHANISM_PROPOSED_UNVALIDATED


def test_observed_evidence_without_readback_is_not_validated():
    verdict = bridge.promotion_verdict(
        _lineage(evidence_origins=["OBSERVED_ACCREDITED"]), None
    )
    assert (verdict.status, verdict.reason) == (
        bridge.NOT_VALIDATED, "NO_SUPRA_READBACK",
    )


def test_observed_evidence_with_non_pass_verification_is_not_validated():
    verdict = bridge.promotion_verdict(
        _lineage(evidence_origins=["OBSERVED_ACCREDITED"]), _read("FAIL")
    )
    assert (verdict.status, verdict.reason) == (
        bridge.NOT_VALIDATED, "SUPRA_VERIFICATION_FAIL",
    )


def test_observed_evidence_and_supra_pass_is_the_only_promotion():
    verdict = bridge.promotion_verdict(
        _lineage(evidence_origins=["OBSERVED_ACCREDITED"]), _read("PASS")
    )
    assert verdict.status == bridge.VALIDATED
    # The scientific channel is reported, never folded into the verdict.
    assert verdict.scientific_status == "NOT_VALIDATED"
    assert verdict.to_dict()["status"] == bridge.VALIDATED


def test_project_id_is_stable_and_storage_safe():
    assert bridge.project_id_for_case("case 2026/12/09") == "bf-case-2026-12-09"
    assert bridge.project_id_for_case("case 2026/12/09") == bridge.project_id_for_case(
        "case 2026/12/09"
    )
    with pytest.raises(ValueError):
        bridge.project_id_for_case("///")


def test_real_defensive_case_lineage_keeps_origin_and_revision():
    from criba.blackforge_slice_authz import AuthzSnapshot, build_permission_case

    snapshot = AuthzSnapshot.from_dict({
        "schema": "bf-authz-snapshot/1",
        "snapshot_id": "authz-1",
        "source": "exportacion de prueba",
        "declared_authority": "modelo declarativo",
        "completeness": "COMPLETE",
        "users": ["ana"],
        "roles": ["lector"],
        "edges": [{"subject": "ana", "object": "leer", "verb": "grants"}],
    })
    case = build_permission_case(
        snapshot, user="ana", permission="leer", author="qa", case_id="case-authz-1",
    )
    lineage = bridge.lineage_from_case(case)
    assert lineage.case_id == "case-authz-1"
    assert lineage.revision == case.revision
    assert "DECLARED_EXTERNALLY" in lineage.evidence_origins
    assert "OBSERVED_ACCREDITED" not in lineage.evidence_origins
    assert "exclusion:" in " ".join(lineage.scope)
    assert bridge.promotion_verdict(lineage, _read()).status == (
        bridge.MECHANISM_PROPOSED_UNVALIDATED
    )
