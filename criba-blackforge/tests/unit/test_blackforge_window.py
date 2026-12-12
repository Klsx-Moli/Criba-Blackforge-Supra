import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from criba.ui.blackforge_screen import BlackforgeScreen
from criba.ui.blackforge_window import BlackforgeWindow


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def isolated_model_config(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))


def test_blackforge_is_a_standalone_target_dashboard(qt_app) -> None:
    window = BlackforgeWindow()
    window.resize(1386, 778)
    window.show()
    qt_app.processEvents()

    assert window.parent() is None
    assert window.sidebar.width() == 260
    assert window.topbar.height() == 74
    assert window.back_button.text() == "←"
    assert window.back_button.accessibleName() == "Volver a CRIBA"
    assert tuple(window.nav_buttons) == (
        "home",
        "generation",
        "associative",
        "pure",
        "workbench",
        "models",
        "verify",
        "history",
    )
    assert window.ideas_model.rowCount() == 5
    assert window.mode_cards["optimized"].isChecked()
    assert window.centralWidget().objectName() == "blackforgeRoot"
    window.back_button.click()
    qt_app.processEvents()
    assert not window.isVisible()
    window.close()


def test_send_to_supra_requires_a_proposal_and_does_not_call_out(
    qt_app, tmp_path, monkeypatch,
) -> None:
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    window = BlackforgeWindow(database=str(tmp_path / "bf.sqlite3"))
    window.show()
    qt_app.processEvents()
    assert not window.send_supra.isEnabled()
    called: list[tuple] = []
    monkeypatch.setattr(
        "criba.blackforge_supra_bridge.send_case_dossier",
        lambda *args, **kwargs: called.append((args, kwargs)),
    )
    window._send_case_to_supra()
    assert "no enviado" in window.supra_result.text()
    assert called == []
    window.close()


def test_send_to_supra_carries_case_lineage_and_keeps_channels_apart(
    qt_app, tmp_path, monkeypatch,
) -> None:
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    window = BlackforgeWindow(database=str(tmp_path / "bf.sqlite3"))
    run_id = "a" * 32
    window.invent_sheet = {
        "query": "Reducir permisos excesivos de un agente",
        "run_id": run_id,
        "entries": [{
            "candidate_id": "c1",
            "run_id": run_id,
            "estado_interpretacion": "PROPUESTA",
            "hipotesis": "El permiso se hereda de un rol",
            "mecanismo": "herencia rol -> regla",
            "prueba_concreta": "resolver el modelo y observar la ruta",
            "condicion_fracaso": "si la ruta no aparece, el caso no decide",
            "supuestos": ["existe un rol con la regla"],
            "prueba": {"alternativa_explicativa": "regla directa al usuario"},
        }],
    }
    held: list = []
    monkeypatch.setattr(
        "criba.ui.actions._start_worker",
        lambda _win, worker, mode="": held.append(worker),
    )
    report = {
        "project_id": "bf-blackforge-" + run_id,
        "read": {
            "status": "success", "workflow_status": "COMPLETED",
            "verification_status": "NOT_APPLICABLE",
            "secure_sandbox_status": "NOT_REPORTED",
            "scientific_status": "NOT_VALIDATED",
        },
        "promotion": {
            "status": "MECHANISM_PROPOSED_UNVALIDATED",
            "reason": "EVIDENCE_ORIGIN_NOT_OBSERVED_ACCREDITED",
        },
    }
    sent: list = []
    monkeypatch.setattr(
        "criba.blackforge_supra_bridge.send_case_dossier",
        lambda dossier, lineage, **kwargs: sent.append((dossier, lineage, kwargs)) or report,
    )
    window._send_case_to_supra()
    assert held, "the send must run away from the GUI thread"
    assert "enviando" in window.supra_result.text()
    result = held[0].fn()
    dossier, lineage, kwargs = sent[0]
    from criba.blackforge_supra_bridge import lineage_from_dossier

    recovered = lineage_from_dossier(dossier)
    assert recovered == lineage
    assert recovered.case_id == f"blackforge-{run_id}"
    assert recovered.evidence_origins == ("GENERATED",)
    assert recovered.authorization == "NONE"
    assert dossier["mechanism_version"].startswith("sha256:")
    assert len(dossier["mechanism_version"]) == len("sha256:") + 64
    assert kwargs["objective"] == "Reducir permisos excesivos de un agente"
    carried = dossier["interpretacion"]["provenance"]["case_lineage"]
    assert lineage.fingerprint == carried["fingerprint"]
    window._on_case_supra_done(result)
    text = window.supra_result.text()
    for channel in ("workflow", "verificación", "ejecución", "científico"):
        assert channel in text
    assert "MECHANISM_PROPOSED_UNVALIDATED" in text
    sheet = window.invent_sheet
    window.close()

    reopened = BlackforgeWindow(database=str(tmp_path / "bf.sqlite3"))
    reopened.invent_sheet = sheet
    reopened._send_case_to_supra()
    assert len(held) == 2
    held[1].fn()
    assert sent[1][0] == sent[0][0]
    assert sent[1][1] == sent[0][1]
    reopened.close()


def test_standalone_blackforge_reuses_engine_and_dispatches_all_modes(qt_app) -> None:
    window = BlackforgeWindow()
    seen: set[str] = set()
    engine = None

    for mode in ("optimized", "associative", "pure"):
        window._select_mode(mode)
        window._run_generation()
        current = window._lottery_engine
        engine = engine or current
        assert current is engine
        stats = current.round_history[-1]
        assert stats["mode"] == mode
        selected = set(stats["method_ids"])
        assert selected.isdisjoint(seen)
        seen.update(selected)

    window.close()


def test_embedded_blackforge_reuses_engine_and_dispatches_all_modes(qt_app) -> None:
    class Host:
        def show_criba_page(self) -> None:
            pass

    screen = BlackforgeScreen(Host())
    seen: set[str] = set()
    engine = None

    for ui_mode, engine_mode in (
        ("optimizado", "optimized"),
        ("asociativa", "associative"),
        ("pura", "pure"),
    ):
        screen._select_mode(ui_mode)
        screen._do_execute()
        current = screen._lottery_engine
        engine = engine or current
        assert current is engine
        stats = current.round_history[-1]
        assert stats["mode"] == engine_mode
        selected = set(stats["method_ids"])
        assert selected.isdisjoint(seen)
        seen.update(selected)

    screen.close()
