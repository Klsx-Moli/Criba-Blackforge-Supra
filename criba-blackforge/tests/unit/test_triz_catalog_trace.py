"""Operational TRIZ attribution must not promote a proposal to verification."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from criba.catalog import methods
from criba.storage import Storage
from criba.supra_dossier import cargar_dossier, guardar_dossier, preparar_dossier
from criba.ui.proposal_view import format_proposal


def _entry():
    catalog = {r["id"]: r for r in methods()}
    lens = next(r for r in catalog.values() if r.get("thinking_class") == "perspectiva")
    triz = catalog["OP-TRIZ-01"]
    return {
        "candidate_id": "triz-catalog-test",
        "hipotesis": "Hipótesis sintética sobre el calor.",
        "mecanismo": "Disminuir el calor sin alterar el caudal.",
        "estado_interpretacion": "PROPUESTA",
        "prueba_concreta": "Medir temperatura y caudal con y sin intervención.",
        "prueba": {
            "metrica": "temperatura (°C)",
            "baseline": "sistema sin intervención",
            "umbral": "bajada de al menos 2 °C sin perder caudal",
            "condicion_fracaso": "la temperatura no baja o se pierde caudal",
            "alternativa_explicativa": "el caudal cae en vez de disiparse el calor",
            "resultado_favorable_mecanismo": "temperatura menor con caudal estable",
            "resultado_favorable_alternativa": "temperatura menor con caudal inferior",
        },
        "method_ids": [lens["id"], triz["id"]],
        "cross_operational_records": [lens, triz],
        "aportacion_por_tecnica": ["Registrar estado inicial.", "Separar calor de caudal."],
        "interpretacion_provenance": {"triz_catalog_trace": [{"validation": "VERIFIED"}]},
    }


def test_triz_trace_displays_selected_step_and_preserves_its_evidence_level(tmp_path):
    entry = _entry()
    db = tmp_path / "triz.sqlite"
    ident = Storage(db).save_invention({"query": "Reducir el calor", "entries": [entry]})
    restored = Storage(db).get(ident)["packet"]["sheet"]["entries"][0]
    text = format_proposal(restored)
    assert "OP-TRIZ-01" in text
    assert "Separar calor de caudal." in text
    assert "Aplicación no verificada" in text

    dossier = preparar_dossier(restored, "Reducir el calor")
    target = tmp_path / "dossiers"
    guardar_dossier(dossier, target)
    persisted = cargar_dossier(dossier["dossier_id"], target)
    assert persisted is not None
    trace = persisted["interpretacion"]["provenance"]["triz_catalog_trace"]
    assert len(trace) == 1
    assert trace[0]["operator_id"] == "OP-TRIZ-01"
    assert trace[0]["input_status"] == "PREPARED_FOR_INTERPRETATION"
    assert trace[0]["reported_operation"] == "Separar calor de caudal."
    assert trace[0]["validation"] == "NOT_VERIFIED"
    assert not trace[0]["matrix_available"]


@pytest.mark.parametrize("bad_claim", ("pending", "wrong-order", "single", "object"))
def test_triz_trace_does_not_assign_unreliable_contribution(bad_claim):
    entry = _entry()
    if bad_claim == "pending":
        entry["estado_interpretacion"] = "PENDIENTE_INTERPRETACION"
    elif bad_claim == "wrong-order":
        entry["method_ids"].reverse()
    elif bad_claim == "single":
        entry["aportacion_por_tecnica"] = ["Separar calor de caudal."]
    else:
        entry["aportacion_por_tecnica"][1] = {"value": "Separar calor de caudal."}
    from criba.intelligence.invention.triz import catalog_triz_trace

    trace = catalog_triz_trace(entry)
    assert len(trace) == 1
    assert trace[0]["reported_operation"] is None
    assert trace[0]["validation"] == "NOT_VERIFIED"


def test_dossier_drops_triz_claim_without_a_catalog_record():
    entry = _entry()
    entry.pop("cross_operational_records")
    dossier = preparar_dossier(entry, "Reducir el calor")
    assert "triz_catalog_trace" not in dossier["interpretacion"]["provenance"]


def test_shadow_triz_trace_stays_visible_when_expanding(tmp_path, monkeypatch):
    from pathlib import Path

    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    win = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    try:
        win.candidates.set_interpreter_entries([_entry()])
        assert "OP-TRIZ-01" in win.candidates.interpretation_output.toPlainText()
        win.candidates.mas_expandir_btn.click()
        assert win.candidates.details_expanded
        expanded = win.candidates.interpretation_output.toPlainText()
        assert "OP-TRIZ-01" in expanded and "Aplicación no verificada" in expanded
    finally:
        win.close()
        app.processEvents()


def test_shadow_distinguishes_stored_triz_step_from_current_catalog():
    entry = _entry()
    saved = entry["cross_operational_records"][1]["operator_record"]
    canonical = saved["transformation"]
    saved["transformation"] = "Registro sintético distinto del catálogo actual."
    text = format_proposal(entry)
    assert f'Paso registrado en el cruce: {saved["transformation"]}' in text
    assert "Paso del catálogo:" not in text
    assert "Aplicación no verificada" in text
    current = next(r for r in methods() if r["id"] == "OP-TRIZ-01")
    assert current["operator_record"]["transformation"] == canonical
