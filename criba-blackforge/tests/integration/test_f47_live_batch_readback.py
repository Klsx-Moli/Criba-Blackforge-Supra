"""Real CRIBA -> SUPRA batch, including live and post-restart artifact reads."""
from test_m2_vertical_slice_e2e import _RealSupra


def test_real_two_dossier_batch_without_restart_between_posts(tmp_path, monkeypatch):
    from criba.dossier_batch import (
        guardar_lote_dossiers, marcar_envio_incierto, buscar_lote_por_sesion,
    )
    from criba.dossier_batch_recovery import reconciliar_lote_por_get
    from criba.integrations.supra_client import SupraClient, SupraClientConfig
    from criba.supra_dossier import preparar_dossier
    from criba.ui.actions import _execute_supra_dossiers
    from verification.interpreter_cases import propuesta

    run = "f47-real-batch"
    problem = "Reducir retornos por registros incompletos"
    home = tmp_path / "shadow"
    monkeypatch.setenv("CRIBASHADOW_HOME", str(home))
    for key in ("SUPRA_API_TOKEN", "SUPRA_REQUIRE_AUTH", "K_SERVICE"):
        monkeypatch.delenv(key, raising=False)
    server = _RealSupra(tmp_path / "state")
    server.storage.mkdir()
    monkeypatch.setenv("SUPRA_ENDPOINT", server.endpoint)
    dossiers = [preparar_dossier({**propuesta(), "candidate_id": f"f47-candidate-{i}",
                                  "run_id": run}, problem) for i in range(2)]
    batch = guardar_lote_dossiers(dossiers)
    key = batch["batch_id"]
    assert marcar_envio_incierto(key, endpoint=server.endpoint)
    try:
        server.start()
        report = _execute_supra_dossiers(batch["dossiers"], batch_id=key,
                                         expected_endpoint=server.endpoint)
        assert report["journal_recorded"] is True
        assert len(report["runs"]) == 2
        for row in report["runs"]:
            assert row["read"]["status_source"] == "PERSISTED_STATE"
            assert row["read"]["persisted_artifact_status"] == "VERIFIED_FROM_ARTIFACT"
            assert row["read"]["scientific_status"] == "NOT_VALIDATED"
            assert row["read"]["criba_mechanism_execution_status"] == "NOT_EXECUTED"
        assert buscar_lote_por_sesion(run, problem)["remote_state"] == "READBACK_OBSERVED"
        with SupraClient(SupraClientConfig(endpoint=server.endpoint)) as client:
            for row in report["runs"]:
                lookup = client.get_project(row["project_id"])
                assert lookup.status_source == "IN_PROCESS_MEMORY_CACHE"
            def forbid_post(**_kwargs):
                raise AssertionError("recovery must never POST")
            monkeypatch.setattr(client, "run_project", forbid_post)
            fresh = reconciliar_lote_por_get(key, client)
            assert fresh["fresh_get_status"] == "VERIFIED_FROM_ARTIFACT"
        server.stop()
        server.start()
        with SupraClient(SupraClientConfig(endpoint=server.endpoint)) as client:
            monkeypatch.setattr(client, "run_project", forbid_post)
            fresh = reconciliar_lote_por_get(key, client)
            assert fresh["checked"] == fresh["expected"] == 2
            assert fresh["fresh_get_status"] == "VERIFIED_FROM_ARTIFACT"
    finally:
        server.stop()
