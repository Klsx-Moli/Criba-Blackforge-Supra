"""A vertical SUPRA planning retry never turns into a second POST."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from criba import supra_dossier as sd
from criba.supra_vertical_intent import reserve_or_load_vertical_intent


def _dossier(**extras):
    return {
        "dossier_id": f"dossier-{uuid.uuid4().hex}",
        "candidate_id": "bread-candidate-2",
        "claim_id": "bread-hypothesis",
        "creado_at": "2026-01-01",
        "estado": "SUPRA_EJECUCION_PENDIENTE",
        "problem": "Reducir sobrantes de pan",
        **extras,
    }


def _reserve(directory, dossier, *, run="run-a", origin="http://127.0.0.1:8000"):
    return reserve_or_load_vertical_intent(
        source_kind="core", run_id=run, dossier=dossier, endpoint=origin, directory=directory,
    )


def test_durable_reservation_across_reopen_retains_exact_project_and_dossier(tmp_path):
    d1 = _dossier()
    original, local, first = _reserve(tmp_path, d1)
    assert first and local == d1
    assert sd.cargar_dossier(original.dossier_id, directory=tmp_path) == d1

    # As in the UI after timeout or restart: the assembler may generate new
    # provisional metadata, but the original intent and dossier stay durable.
    d2 = _dossier(creado_at="2026-01-02")
    found, recovered, second = _reserve(tmp_path, d2)
    assert not second
    assert found == original and recovered == d1
    assert sd.cargar_dossier(d2["dossier_id"], directory=tmp_path) is None


def test_concurrent_clicks_have_one_first_send(tmp_path):
    def make_reservation(_):
        return _reserve(tmp_path, _dossier())
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(make_reservation, range(10)))
    assert sum(x[2] for x in results) == 1
    assert len({x[0].project_id for x in results}) == 1


def test_changed_origin_or_content_is_never_another_send(tmp_path):
    _reserve(tmp_path, _dossier())
    with pytest.raises(ValueError, match="origen"):
        _reserve(tmp_path, _dossier(), origin="http://127.0.0.1:8051")
    with pytest.raises(ValueError, match="contenido"):
        _reserve(tmp_path, _dossier(problem="Un problema distinto con el mismo ID"))
    assert not _reserve(tmp_path, _dossier())[2]
    assert _reserve(tmp_path, _dossier(), run="explicit-new-run")[2]


def test_corrupt_intent_blocks_dispatch_instead_of_falling_back(tmp_path):
    _reserve(tmp_path, _dossier())
    marker = next((tmp_path / "vertical_intents").glob("*.json"))
    marker.write_text('{"schema":"partial', encoding="utf-8")
    with pytest.raises(ValueError):
        _reserve(tmp_path, _dossier())
    assert marker.read_text(encoding="utf-8") == '{"schema":"partial'


def test_missing_dossier_cannot_be_rebuilt_after_reservation(tmp_path):
    _reserve(tmp_path, _dossier())
    (tmp_path / "dossiers.jsonl").unlink()
    with pytest.raises(ValueError, match="Dossier original"):
        _reserve(tmp_path, _dossier())
    assert not (tmp_path / "dossiers.jsonl").exists()


def test_readback_path_does_not_call_submit_and_guards_origin(tmp_path):
    pytest.importorskip("PySide6")
    from criba.dossier_workflow import DossierWorkflow
    from criba.ui import actions

    intent, dossier, first = _reserve(tmp_path, _dossier())
    first_submit = Mock(return_value={"project_id": intent.project_id, "dossier": dossier})
    outcome = Mock()
    outcome.report.return_value = {"project_id": intent.project_id, "dossier": dossier}
    with (
        patch.object(DossierWorkflow, "http", return_value=SimpleNamespace(
            config=SimpleNamespace(endpoint=intent.endpoint), close=lambda: None,
        )),
        patch.object(DossierWorkflow, "recover", return_value=outcome) as getter,
        patch.object(actions, "_execute_supra_vertical", first_submit),
    ):
        actions._execute_reserved_supra_vertical(intent, dossier, first)
        actions._execute_reserved_supra_vertical(intent, dossier, False)
        first_submit.assert_called_once()
        getter.assert_called_once_with(intent.project_id)
    with (
        patch.object(DossierWorkflow, "http", return_value=SimpleNamespace(
            config=SimpleNamespace(endpoint="http://127.0.0.1:8999"), close=lambda: None,
        )),
        patch.object(DossierWorkflow, "recover") as getter,
        patch.object(actions, "_execute_supra_vertical") as submitter,
    ):
        with pytest.raises(ValueError, match="origen"):
            actions._execute_reserved_supra_vertical(intent, dossier, False)
        getter.assert_not_called()
        submitter.assert_not_called()


def test_readback_refuses_a_different_dossier(tmp_path):
    from criba.supra_vertical_intent import verify_vertical_readback
    intent, _, _ = _reserve(tmp_path, _dossier())
    with pytest.raises(ValueError, match="original"):
        verify_vertical_readback(intent, _dossier())
