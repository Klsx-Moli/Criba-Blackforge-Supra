"""Desktop invention must not initialize a provider in explicit offline mode."""

import pytest
from criba.interprete import seleccion
from criba.ui import actions


@pytest.mark.parametrize("backend", [None, "openai_compatible"])
def test_offline_desktop_invention_stops_before_provider(monkeypatch, backend):
    monkeypatch.setenv("CRIBA_INVENTAR_OFFLINE", "1")

    def unexpected_provider(*args, **kwargs):
        pytest.fail("offline refusal must happen before provider setup")

    monkeypatch.setattr(seleccion, "seleccion_por_defecto", unexpected_provider)
    monkeypatch.setattr(seleccion, "construir_interprete", unexpected_provider)

    with pytest.raises(RuntimeError, match="modo offline"):
        actions._run_inventar("Organizar libros por tema", backend=backend)
