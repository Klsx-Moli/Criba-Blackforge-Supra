"""F47: explicit artifact GET used by both recovery paths, no implicit POST."""
import httpx
import pytest
from criba.integrations.supra_client import SupraClient, SupraClientConfig, SupraClientError
from criba.dossier_batch_recovery import (
    get_project_for_readback, inspeccionar_lote_parcial_por_get, reconciliar_lote_por_get,
)
from test_dossier_batch_phase15_integration import OnlyGet, prepared


class StrictGet(OnlyGet):
    def get_project(self, key):
        pytest.fail("ordinary GET must not be used for receipt verification")

    def get_project_from_artifact(self, key):
        return super().get_project(key)


@pytest.mark.parametrize("partial", [False, True])
def test_recovery_prefers_explicit_artifact_get(tmp_path, partial):
    key, originals = prepared(tmp_path)
    client = StrictGet(originals)
    if partial:
        result = inspeccionar_lote_parcial_por_get(key, client, tmp_path, registrar=False)
        assert result["fresh_verified"] == len(originals)
        assert result["full_batch_recorded"] is False
    else:
        result = reconciliar_lote_por_get(key, client, tmp_path)
        assert result["status"] == "READBACK_OBSERVED"
        assert result["fresh_get_status"] == "VERIFIED_FROM_ARTIFACT"
    assert len(client.calls) == len(originals)


def test_failure_never_falls_back_to_ordinary_get():
    class Failing:
        def get_project_from_artifact(self, key):
            raise RuntimeError("artifact unavailable")
        def get_project(self, key):
            pytest.fail("no fallback after explicit failure")
    with pytest.raises(RuntimeError, match="artifact unavailable"):
        get_project_for_readback(Failing(), "project")


@pytest.mark.parametrize("marker", [None, "wrong-version"])
def test_legacy_server_cannot_silently_ignore_artifact_query(marker):
    def handler(request):
        assert request.method == "GET"
        assert request.url.params["artifact_only"] == "true"
        payload = {"status_source": "PERSISTED_STATE",
                   "persisted_artifact_status": "VERIFIED_FROM_ARTIFACT"}
        if marker is not None:
            payload["artifact_read_contract"] = marker
        return httpx.Response(200, json=payload)
    with SupraClient(SupraClientConfig(endpoint="http://127.0.0.1:8000"),
                     transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SupraClientError, match="acknowledge"):
            client.get_project_from_artifact("f47-project")
