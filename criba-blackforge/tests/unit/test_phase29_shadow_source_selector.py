"""F29 Qt contract: explicit source selection; no live HTTP or model requests."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "shadow_ui"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from criba.interpreter_sources import ModelChoice, SourceCatalog  # noqa: E402
from criba.model_config import (  # noqa: E402
    ModelProfile, default_model_settings, load_model_settings,
    save_model_settings,
)
from criba.ui import actions  # noqa: E402
from shadow_window import ShadowWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def win(app, tmp_path, monkeypatch):
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.setenv("CRIBA_EXTERNAL_BASE_URL", "http://127.0.0.1:8645/v1")
    monkeypatch.delenv("CRIBA_EXTERNAL_API_KEY", raising=False)
    monkeypatch.delenv("CRIBA_EXTERNAL_PROVIDER", raising=False)
    monkeypatch.delenv("CRIBA_CRITIC_MODEL", raising=False)
    monkeypatch.delenv("CRIBA_EXTERNAL_MODEL", raising=False)
    monkeypatch.delenv("CRIBA_EXTERNAL_FALLBACK_LOCAL", raising=False)
    # Never inherit a developer's runtime/model overrides or real test budget.
    # These tests must remain deterministic without provider credentials.
    for key in (
        "CRIBA_LOCAL_MODEL", "CRIBA_LOCAL_BASE",
        "CRIBA_EXTERNAL_TIMEOUT_S", "CRIBA_EXTERNAL_MAX_TOKENS",
        "CRIBA_EXTERNAL_REASONING_EFFORT",
        "CRIBA_EXTERNAL_CRITIQUE_MAX_TOKENS",
        "CRIBA_EXTERNAL_CRITIQUE_TEMPERATURE",
        "CRIBA_EXTERNAL_CRITIQUE_TIMEOUT_S",
        "CRIBA_EXTERNAL_CRITIQUE_REASONING_EFFORT",
        "CRIBA_EXTERNAL_SEED", "CRIBA_CONSTRAINED_DECODING",
        "CRIBA_REFINEMENT_MAX_TOKENS", "CRIBA_ACCEPTANCE_NO_RETRIES",
    ):
        monkeypatch.delenv(key, raising=False)
    window = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    try:
        yield window
    finally:
        window.close()
        app.processEvents()


def test_default_never_chooses_stale_cloud_model(win):
    selector = win.topcards.interpreter_selector
    assert selector.currentData() is None
    assert selector.currentText() == "Sin modelo seleccionado"
    assert "Cargar modelo" in win.header.model_btn.text()
    assert selector.count() == 8


def test_hermes_catalog_requires_user_selection_and_no_free_claim(win, app):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "provider/actual-model"),),
        "Precio y acceso NO verificados.",
    ))
    app.processEvents()
    assert selector.currentData() is None
    choices = [
        (i, selector.itemText(i)) for i in range(selector.count())
        if selector.itemData(i) == ("openai_compatible", "provider/actual-model")
    ]
    assert len(choices) == 1
    index, label = choices[0]
    assert label == "provider/actual-model"
    assert "precio no verificado" in selector.itemData(index, Qt.ItemDataRole.ToolTipRole)
    assert "· free" not in label
    selector.setCurrentIndex(index)
    # The header button deliberately elides its text to a fixed pixel width
    # (font metrics differ per host), so the full identity is asserted where it
    # is always preserved: the tooltip.  The visible text must never claim free.
    assert "provider/actual-model" in win.header.model_btn.toolTip()
    assert "free" not in win.header.model_btn.text()


@pytest.mark.parametrize("selection", ("source", "catalog_only", "cancelled_ollama"))
def test_non_executable_selection_clears_previous_model_labels(win, monkeypatch, selection):
    selector = win.topcards.interpreter_selector
    previous = "fixture/previous-hermes"
    selector.addItem(previous, ("openai_compatible", previous))
    selector.setCurrentIndex(selector.count() - 1)
    assert previous in win.header.model_btn.toolTip()
    assert previous in win.footer.model_block._title_label.text()

    if selection == "source":
        # Keep discovery pending; no HTTP request or worker execution.
        monkeypatch.setattr(actions, "_start_worker", lambda *_args, **_kwargs: None)
        index = selector.findData("source:opencode")
        status = "consultando catálogo"
    elif selection == "catalog_only":
        selector.addItem("OpenCode · fixture", ("opencode_catalog", "fixture/catalog"))
        index = selector.count() - 1
        status = "NO EJECUTABLE"
    else:
        monkeypatch.setattr(actions, "_activate_ollama_choice", lambda *_args: False)
        selector.addItem("Ollama · fixture", ("ollama_catalog", "fixture:local"))
        index = selector.count() - 1
        status = "No se activó"
    assert index > 0
    selector.setCurrentIndex(index)

    assert status in win.topcards.interpreter_status.text()
    assert "Cargar modelo" in win.header.model_btn.text()
    assert "Cargar modelo" in win.footer.model_block._title_label.text()


def test_late_catalog_cannot_override_changed_source(win):
    selector = win.topcards.interpreter_selector
    before = selector.count()
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "stale-model"),),
        "not authoritative",
    ))
    assert selector.count() == before


def test_opencode_catalog_does_not_create_executable_interpreter(win):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:opencode"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "opencode", SourceCatalog(
        "opencode", (ModelChoice("opencode", "fast", "provider", True),),
        "catalog only",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("opencode_catalog", "provider/fast")
    )
    selector.setCurrentIndex(index)
    assert "NO EJECUTABLE" in win.topcards.interpreter_status.text()


def test_ollama_selection_activates_explicit_profile_without_token(
    win, app, monkeypatch
):
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "ollama", SourceCatalog(
        "ollama", (ModelChoice("ollama", "qwen3:8b"),), "catalog",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "qwen3:8b")
    )
    selector.setCurrentIndex(index)
    app.processEvents()
    assert selector.currentData() == "local_llama"
    settings = load_model_settings()
    assert settings.enabled
    assert settings.active_profile().backend == "ollama"
    assert settings.active_profile().model == "qwen3:8b"
    assert settings.active_profile().endpoint == "http://127.0.0.1:11434"
    assert "banco pendiente" in selector.currentText()


def test_no_model_preflight_denies_invent_before_provider_or_mutator(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    selector.setCurrentIndex(0)
    win.problem = "fixture"
    messages = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, message:
                        messages.append((title, message)))
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("must not lock or create work without model"))
    actions.on_inventar(win)
    assert messages and messages[0][0] == "Cargar modelo"


def test_wrong_hermes_base_blocked_before_any_work(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    selector.addItem("Hermes · fixture", ("openai_compatible", "fixture"))
    selector.setCurrentIndex(selector.count() - 1)
    win.problem = "fixture"
    monkeypatch.setenv("CRIBA_EXTERNAL_BASE_URL", "https://external.invalid/v1")
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, message:
                        errors.append((title, message)))
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("must not send selected Hermes model elsewhere"))
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Hermes"


def test_ollama_cancel_preserves_disabled_settings(win, app, monkeypatch):
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.No,
    )
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "ollama", SourceCatalog(
        "ollama", (ModelChoice("ollama", "fixture-cancel:7b"),), "catalog",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "fixture-cancel:7b")
    )
    selector.setCurrentIndex(index)
    app.processEvents()
    settings = load_model_settings()
    assert not settings.enabled
    assert not any(p.model == "fixture-cancel:7b" for p in settings.profiles)
    assert selector.currentData() == ("ollama_catalog", "fixture-cancel:7b")


def test_remote_price_unknown_decline_does_not_launch_worker(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "provider/paid-unknown"),), "unknown",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("openai_compatible", "provider/paid-unknown")
    )
    assert selector.itemData(index, Qt.ItemDataRole.UserRole + 1) == "hermes"
    selector.setCurrentIndex(index)
    win.problem = "fixture"
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.No,
    )
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("declined consent may not start work"))
    actions.on_inventar(win)
    assert selector.isEnabled()


def test_remote_price_unknown_approval_reaches_mutation_boundary(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "provider/paid-unknown"),), "unknown",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("openai_compatible", "provider/paid-unknown")
    )
    selector.setCurrentIndex(index)
    win.problem = "fixture"
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    class ConsentReached(Exception):
        pass
    def before_mutation(_win):
        raise ConsentReached()
    monkeypatch.setattr(actions, "_cancelar_protocolo_pendiente", before_mutation)
    with pytest.raises(ConsentReached):
        actions.on_inventar(win)


def test_hidden_second_critic_model_is_denied_before_cost_consent(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "provider/selected"),), "unknown",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("openai_compatible", "provider/selected")
    )
    selector.setCurrentIndex(index)
    win.problem = "fixture"
    monkeypatch.setenv("CRIBA_CRITIC_MODEL", "poolside/laguna-s-2.1:free")
    messages = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, message:
                        messages.append((title, message)))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: pytest.fail("must not request paid consent for hidden critic"),
    )
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("must not run with unselected critic"))
    actions.on_inventar(win)
    assert messages and messages[0][0] == "Hermes · modelo de crítica"


def test_ollama_profile_drift_blocks_before_mutator(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "ollama", SourceCatalog(
        "ollama", (ModelChoice("ollama", "qwen:original"),), "catalog",
    ))
    index = next(i for i in range(selector.count())
                 if selector.itemData(i) == ("ollama_catalog", "qwen:original"))
    selector.setCurrentIndex(index)
    assert selector.itemData(index, Qt.ItemDataRole.UserRole + 2) == (
        "ollama", "qwen:original"
    )
    settings = load_model_settings()
    replacement = ModelProfile(backend="ollama", model="qwen:replacement",
                               endpoint="http://127.0.0.1:11434")
    settings.profiles.append(replacement)
    settings.active_profile_id = replacement.id
    save_model_settings(settings)

    win.problem = "fixture"
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, msg:
                        errors.append((title, msg)))
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("changed active profile cannot start work"))
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Ollama · perfil cambiado"


@pytest.mark.parametrize("change", ["model", "problem", "critic", "seed"])
def test_hermes_modal_approval_is_not_reusable_after_change(
    win, monkeypatch, change
):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "provider/consented"),), "unknown",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("openai_compatible", "provider/consented")
    )
    selector.setCurrentIndex(index)
    win.problem = "original"
    win.topcards.seed_input.clear()
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, msg:
                        errors.append((title, msg)))

    def user_changes_during_modal(*_a, **_kw):
        if change == "model":
            selector.setCurrentIndex(0)
        elif change == "problem":
            win.problem = "modified"
        elif change == "critic":
            monkeypatch.setenv("CRIBA_CRITIC_MODEL", "another/provider")
        else:
            win.topcards.seed_input.setText("invalid")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", user_changes_during_modal)
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("stale consent may never start inference"))
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Hermes · consentimiento caducado"


@pytest.mark.parametrize("mutation", ["selection", "disk"])
def test_ollama_consent_cannot_overwrite_drifted_selection_or_file(
    win, app, monkeypatch, mutation
):
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "ollama", SourceCatalog(
        "ollama", (ModelChoice("ollama", "f30:pending"),), "catalog",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "f30:pending")
    )
    config_path = Path(os.environ["CRIBA_MODEL_CONFIG"])

    def mutate_during_modal(*_args, **_kwargs):
        if mutation == "selection":
            selector.setCurrentIndex(0)
        else:
            config_path.write_text('{"sentinel":"external-edit"}', encoding="utf-8")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", mutate_during_modal)
    selector.setCurrentIndex(index)
    app.processEvents()
    assert not any(p.model == "f30:pending"
                   for p in load_model_settings().profiles)
    if mutation == "disk":
        assert config_path.read_text(encoding="utf-8") == (
            '{"sentinel":"external-edit"}'
        )
    else:
        assert not config_path.exists()


@pytest.mark.parametrize("corrupt", [
    '{"schema_version":1,"enabled":true,"profiles":[]}',
    '{"schema_version":1,"enabled":true,"active_profile_id":"missing",'
    '"profiles":[{"id":"active"}]}',
    '{"schema_version":1,"enabled":true,"active_profile_id":"same",'
    '"profiles":[{"id":"same"},{"id":"same"}]}',
    '{"schema_version":1,"enabled":true,"active_profile_id":"a",'
    '"profiles":[{"id":"a"}],"enabled":false}',
    '{"schema_version":1,"enabled":true,"active_profile_id":"a",'
    '"profiles":[{"id":"a"}],"x":NaN}',
    '{"schema_version":2,"enabled":true,"active_profile_id":"a",'
    '"profiles":[{"id":"a"}]}',
    "{invalid-json",
])
def test_ollama_activation_never_overwrites_untrusted_old_model_settings(
    win, app, monkeypatch, corrupt
):
    config_path = Path(os.environ["CRIBA_MODEL_CONFIG"])
    config_path.write_text(corrupt, encoding="utf-8")
    selector = win.topcards.interpreter_selector
    block = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(block)
    actions._on_source_catalog(win, "ollama", SourceCatalog(
        "ollama", (ModelChoice("ollama", "f30:new"),), "catalog",
    ))
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "f30:new")
    )
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_a, **_kw: pytest.fail(
            "corrupt config must be rejected before confirmation"
        ),
    )
    selector.setCurrentIndex(index)
    app.processEvents()
    assert config_path.read_text(encoding="utf-8") == corrupt
    assert selector.currentData() == ("ollama_catalog", "f30:new")


def test_manual_remote_combo_cannot_bypass_consent_by_missing_source_role(
    win, monkeypatch
):
    selector = win.topcards.interpreter_selector
    selector.addItem(
        "manual external", ("openai_compatible", "provider/needs-consent"),
    )  # intentionally no UserRole+1 marker
    index = selector.count() - 1
    assert selector.itemData(index, Qt.ItemDataRole.UserRole + 1) is None
    selector.setCurrentIndex(index)
    win.problem = "fixture"
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
    )
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("unmarked external model must not bypass consent"))
    actions.on_inventar(win)
    assert selector.isEnabled()


def test_manual_remote_combo_still_rejects_hidden_critic(win, monkeypatch):
    selector = win.topcards.interpreter_selector
    selector.addItem("manual external", ("openai_compatible", "selected"))
    selector.setCurrentIndex(selector.count() - 1)
    win.problem = "fixture"
    monkeypatch.setenv("CRIBA_CRITIC_MODEL", "another-model")
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, msg:
                        errors.append((title, msg)))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: pytest.fail("hidden critic not authorized"),
    )
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Hermes · modelo de crítica"


def _f30_refinement_sheet(win):
    entry = {"estado_interpretacion": "PROPUESTA",
             "candidate_id": "f30-candidate", "hipotesis": "fixture"}
    sheet = {
        "run_id": "f30-run",
        "query": "fixture",
        "entries": [entry],
        "interpreter": {
            "backend": "openai_compatible",
            "model_requested": "provider/refinement-model",
        },
    }
    win.problem = "fixture"
    win.invent_sheet = sheet
    win.candidates.interpretation_index = 0
    return sheet


def test_external_refinement_denied_without_fresh_cost_consent(win, monkeypatch):
    _f30_refinement_sheet(win)
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_a, **_kw: QMessageBox.StandardButton.No,
    )
    monkeypatch.setattr(actions, "_start_worker", lambda *_a, **_kw:
                        pytest.fail("refinement may not start without cost consent"))
    actions.on_protocolo_operativo(win)
    assert getattr(win, "_protocolo_intent", None) is None


@pytest.mark.parametrize("mutation", ["problem", "entry", "model", "endpoint"])
def test_external_refinement_consent_rechecks_source_and_intent(
    win, monkeypatch, mutation
):
    sheet = _f30_refinement_sheet(win)
    before = sheet["entries"][0]
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _w, title, message:
                        errors.append((title, message)))

    def mutate_during_consent(*_a, **_kw):
        if mutation == "problem":
            win.problem = "modified"
        elif mutation == "entry":
            before["hipotesis"] = "injected"
        elif mutation == "model":
            sheet["interpreter"]["model_requested"] = "changed"
        else:
            monkeypatch.setenv("CRIBA_EXTERNAL_BASE_URL",
                               "http://127.0.0.1:8646/v1")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", mutate_during_consent)
    monkeypatch.setattr(actions, "_start_worker", lambda *_a, **_kw:
                        pytest.fail("stale refinement consent launched a worker"))
    actions.on_protocolo_operativo(win)
    assert errors and errors[0][0] == (
        "Protocolo operativo · consentimiento caducado"
    )
    assert getattr(win, "_protocolo_intent", None) is None


def test_external_refinement_approval_reaches_pre_worker_boundary(
    win, monkeypatch
):
    _f30_refinement_sheet(win)
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_a, **_kw: QMessageBox.StandardButton.Yes,
    )
    class ApprovalBoundary(Exception):
        pass
    monkeypatch.setattr(
        actions, "_cancelar_protocolo_pendiente",
        lambda _win: (_ for _ in ()).throw(ApprovalBoundary()),
    )
    with pytest.raises(ApprovalBoundary):
        actions.on_protocolo_operativo(win)


def test_f30_valid_roundtrip_model_settings_is_writable(tmp_path):
    config_path = tmp_path / "valid-models.json"
    settings = default_model_settings()
    save_model_settings(settings, config_path)
    assert actions._editable_model_settings_bytes(config_path.read_bytes())
    assert actions._editable_model_settings_bytes(None)


@pytest.mark.parametrize("mutation", [
    lambda d: d.update({"unrecognized_future_key": "preserve"}),
    lambda d: d["profiles"][0].update({"new_unknown_model_option": 42}),
    lambda d: d["profiles"][0].pop("reasoning"),
    lambda d: d["profiles"][0].update({"timeout": "invalid"}),
    lambda d: d["profiles"][0].update({"context_size": -999}),
    lambda d: d["profiles"][0].update({"model": " model trimmed on load "}),
    lambda d: d["profiles"][0].update({"backend": "made-up-backend"}),
])
def test_f30_lossy_config_normalization_rejected_before_write(mutation):
    import json

    payload = default_model_settings().to_dict()
    mutation(payload)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert not actions._editable_model_settings_bytes(raw)


@pytest.mark.parametrize("changed_var", [
    "CRIBA_EXTERNAL_BASE_URL", "CRIBA_EXTERNAL_API_KEY",
    "CRIBA_EXTERNAL_PROVIDER", "CRIBA_EXTERNAL_MODEL",
    "CRIBA_CRITIC_MODEL", "CRIBA_EXTERNAL_FALLBACK_LOCAL",
    "CRIBA_EXTERNAL_TIMEOUT_S", "CRIBA_EXTERNAL_MAX_TOKENS",
    "CRIBA_EXTERNAL_REASONING_EFFORT",
    "CRIBA_EXTERNAL_CRITIQUE_MAX_TOKENS",
    "CRIBA_EXTERNAL_CRITIQUE_TEMPERATURE",
    "CRIBA_EXTERNAL_CRITIQUE_TIMEOUT_S",
    "CRIBA_EXTERNAL_CRITIQUE_REASONING_EFFORT",
    "CRIBA_EXTERNAL_SEED", "CRIBA_CONSTRAINED_DECODING",
    "CRIBA_REFINEMENT_MAX_TOKENS", "CRIBA_ACCEPTANCE_NO_RETRIES",
])
def test_f31_queued_shadow_invent_never_uses_changed_remote_config(
    win, monkeypatch, changed_var
):
    selector = win.topcards.interpreter_selector
    selector.addItem(
        "Hermes · fixture", ("openai_compatible", "provider/snapshot"),
    )
    selector.setCurrentIndex(selector.count() - 1)
    win.problem = "approved question"
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_a, **_kw: QMessageBox.StandardButton.Yes,
    )
    queued = []
    monkeypatch.setattr(
        actions, "_start_worker",
        lambda _win, worker, operation="": queued.append(worker),
    )
    monkeypatch.setattr(
        actions, "_run_inventar",
        lambda *_args, **_kwargs: pytest.fail(
            "no interpretation after remote environment changed"
        ),
    )
    actions.on_inventar(win)
    assert len(queued) == 1, "consented work should be queued but not run"
    monkeypatch.setenv(changed_var, "different-after-queue")
    with pytest.raises(RuntimeError, match="REMOTE_CONFIG_CHANGED_BEFORE_DISPATCH"):
        queued[0].fn()


@pytest.mark.parametrize("changed_var", [
    "CRIBA_EXTERNAL_BASE_URL", "CRIBA_EXTERNAL_API_KEY",
    "CRIBA_EXTERNAL_PROVIDER", "CRIBA_EXTERNAL_MODEL",
    "CRIBA_CRITIC_MODEL", "CRIBA_EXTERNAL_FALLBACK_LOCAL",
    "CRIBA_EXTERNAL_TIMEOUT_S", "CRIBA_EXTERNAL_MAX_TOKENS",
    "CRIBA_EXTERNAL_REASONING_EFFORT",
    "CRIBA_EXTERNAL_CRITIQUE_MAX_TOKENS",
    "CRIBA_EXTERNAL_CRITIQUE_TEMPERATURE",
    "CRIBA_EXTERNAL_CRITIQUE_TIMEOUT_S",
    "CRIBA_EXTERNAL_CRITIQUE_REASONING_EFFORT",
    "CRIBA_EXTERNAL_SEED", "CRIBA_CONSTRAINED_DECODING",
    "CRIBA_REFINEMENT_MAX_TOKENS", "CRIBA_ACCEPTANCE_NO_RETRIES",
])
def test_f31_queued_shadow_refinement_never_uses_changed_remote_config(
    win, monkeypatch, changed_var
):
    _f30_refinement_sheet(win)
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_a, **_kw: QMessageBox.StandardButton.Yes,
    )
    queued = []
    monkeypatch.setattr(
        actions, "_start_worker",
        lambda _win, worker, operation="": queued.append(worker),
    )
    actions.on_protocolo_operativo(win)
    assert len(queued) == 1
    monkeypatch.setenv(changed_var, "different-after-queue")
    result = queued[0].fn()
    assert result == {
        "estado": "PENDIENTE",
        "error": "REMOTE_CONFIG_CHANGED_BEFORE_DISPATCH",
        "protocolo": None,
    }


def test_f31_hermes_explicit_fallback_is_not_silent(win, monkeypatch):
    monkeypatch.setenv("CRIBA_EXTERNAL_FALLBACK_LOCAL", "true")
    assert not actions._hermes_proxy_base_ok()
    monkeypatch.setenv("CRIBA_EXTERNAL_FALLBACK_LOCAL", "false")
    assert actions._hermes_proxy_base_ok()


@pytest.mark.parametrize(("field", "value"), [
    ("context_size", 8192.0),
    ("gpu_layers", -1.0),
    ("parallel_slots", 1.0),
    ("timeout", 300),
])
def test_f31_json_roundtrip_rejects_type_changes_even_when_python_equals(
    field, value
):
    import json

    payload = default_model_settings().to_dict()
    assert payload["profiles"][0][field] == value
    assert type(payload["profiles"][0][field]) is not type(value)
    payload["profiles"][0][field] = value
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    assert not actions._editable_model_settings_bytes(raw)


def test_f31_json_roundtrip_rejects_changed_temperature():
    """Temperature has nonintegral 0.45 default; it is not a type-equality case."""
    import json

    payload = default_model_settings().to_dict()
    assert payload["profiles"][0]["temperature"] == 0.45
    payload["profiles"][0]["temperature"] = 0
    assert not actions._editable_model_settings_bytes(
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


@pytest.mark.parametrize("mutation", [
    "profile_change", "local_model_override", "local_base_override",
    "decoding_override", "config_path_override", "unreadable_large_config",
])
def test_f32_queued_local_invent_cannot_switch_model_before_dispatch(
    win, monkeypatch, tmp_path, mutation
):
    settings = default_model_settings()
    settings.enabled = True
    save_model_settings(settings)
    selector = win.topcards.interpreter_selector
    local_idx = selector.findData("local_llama")
    assert local_idx >= 0
    selector.setCurrentIndex(local_idx)
    win.problem = "local fixture"
    queued = []
    monkeypatch.setattr(actions, "_start_worker",
                        lambda _w, worker, operation="": queued.append(worker))
    monkeypatch.setattr(actions, "_run_inventar", lambda *_a, **_kw:
                        pytest.fail("changed local profile may not dispatch"))
    actions.on_inventar(win)
    assert len(queued) == 1
    if mutation == "profile_change":
        settings.profiles[0].model = "another-local-model"
        save_model_settings(settings)
    elif mutation == "local_model_override":
        monkeypatch.setenv("CRIBA_LOCAL_MODEL", "unexpected-model")
    elif mutation == "local_base_override":
        monkeypatch.setenv("CRIBA_LOCAL_BASE", "http://127.0.0.1:9998")
    elif mutation == "decoding_override":
        monkeypatch.setenv("CRIBA_CONSTRAINED_DECODING", "json_schema")
    elif mutation == "config_path_override":
        monkeypatch.setenv("CRIBA_MODEL_CONFIG",
                           str(tmp_path / "different-models.json"))
    else:
        Path(os.environ["CRIBA_MODEL_CONFIG"]).write_bytes(b"x" * 1_048_577)
    with pytest.raises(RuntimeError, match="LOCAL_CONFIG_CHANGED_BEFORE_DISPATCH"):
        queued[0].fn()


@pytest.mark.parametrize("mutation", [
    "profile_change", "local_model_override", "config_path_override",
])
def test_f32_queued_local_refinement_cannot_switch_model_before_dispatch(
    win, monkeypatch, tmp_path, mutation
):
    settings = default_model_settings()
    settings.enabled = True
    save_model_settings(settings)
    _f30_refinement_sheet(win)["interpreter"] = {
        "backend": "local_llama",
        "model_requested": settings.active_profile().model,
    }
    queued = []
    monkeypatch.setattr(actions, "_start_worker",
                        lambda _w, worker, operation="": queued.append(worker))
    actions.on_protocolo_operativo(win)
    assert len(queued) == 1
    if mutation == "profile_change":
        settings.profiles[0].model = "different"
        save_model_settings(settings)
    elif mutation == "local_model_override":
        monkeypatch.setenv("CRIBA_LOCAL_MODEL", "unconsented")
    else:
        monkeypatch.setenv("CRIBA_MODEL_CONFIG",
                           str(tmp_path / "other-models.json"))
    assert queued[0].fn() == {
        "estado": "PENDIENTE",
        "error": "LOCAL_CONFIG_CHANGED_BEFORE_DISPATCH",
        "protocolo": None,
    }


def test_f32_local_snapshot_does_not_read_more_than_one_megabyte(
    tmp_path, monkeypatch
):
    target = tmp_path / "oversized.json"
    target.write_bytes(b"x" * 1_048_577)
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(target))
    with pytest.raises(ValueError, match="snapshot limit"):
        actions._local_run_state_snapshot()


@pytest.mark.parametrize("setting", [
    "CRIBA_EXTERNAL_MAX_TOKENS",
    "CRIBA_EXTERNAL_CRITIQUE_MAX_TOKENS",
    "CRIBA_EXTERNAL_TIMEOUT_S",
    "CRIBA_EXTERNAL_REASONING_EFFORT",
    "CRIBA_EXTERNAL_CRITIQUE_REASONING_EFFORT",
    "CRIBA_CONSTRAINED_DECODING",
    "CRIBA_ACCEPTANCE_NO_RETRIES",
])
def test_f32_hermes_cost_consent_rejects_parameters_changed_during_modal(
    win, monkeypatch, setting
):
    selector = win.topcards.interpreter_selector
    selector.addItem("Hermes · cost fixture", ("openai_compatible", "provider/cost"))
    selector.setCurrentIndex(selector.count() - 1)
    win.problem = "approved subject"
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _win, title, msg:
                        errors.append((title, msg)))

    def mutate_while_modal_open(*_args, **_kwargs):
        monkeypatch.setenv(setting, "changed-in-modal")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", mutate_while_modal_open)
    monkeypatch.setattr(actions, "_lock_mutators", lambda _win:
                        pytest.fail("changed cost settings must not be accepted"))
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Hermes · consentimiento caducado"


@pytest.mark.parametrize(("env", "override"), [
    ("CRIBA_LOCAL_MODEL", "different-local-model"),
    ("CRIBA_LOCAL_BASE", "http://127.0.0.1:9999"),
])
def test_f32_local_invent_rejects_preexisting_override_mismatch(
    win, monkeypatch, env, override
):
    settings = default_model_settings()
    settings.enabled = True
    save_model_settings(settings)
    selector = win.topcards.interpreter_selector
    selector.setCurrentIndex(selector.findData("local_llama"))
    win.problem = "fixture"
    monkeypatch.setenv(env, override)
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _w, title, text:
                        errors.append((title, text)))
    monkeypatch.setattr(actions, "_lock_mutators", lambda _w:
                        pytest.fail("preexisting local override mismatch must be blocked"))
    actions.on_inventar(win)
    assert errors and errors[0][0] == "Modelo local · identidad"


def test_f32_local_refinement_rejects_historical_model_provenance_mismatch(
    win, monkeypatch
):
    settings = default_model_settings()
    settings.enabled = True
    save_model_settings(settings)
    sheet = _f30_refinement_sheet(win)
    sheet["interpreter"] = {
        "backend": "local_llama",
        "model_requested": "historical/other-local-model",
    }
    errors = []
    monkeypatch.setattr(actions, "show_error", lambda _w, title, msg:
                        errors.append((title, msg)))
    monkeypatch.setattr(actions, "_start_worker", lambda *_a, **_kw:
                        pytest.fail("refinement must not change local model"))
    actions.on_protocolo_operativo(win)
    assert errors and errors[0][0] == "Protocolo operativo · identidad local"


def test_f32_local_profile_matching_v1_endpoint_override_is_compatible(
    win, monkeypatch
):
    settings = default_model_settings()
    settings.enabled = True
    save_model_settings(settings)
    monkeypatch.setenv("CRIBA_LOCAL_BASE", settings.active_profile().endpoint + "/v1")
    monkeypatch.setenv("CRIBA_LOCAL_MODEL", settings.active_profile().model)
    assert actions._shadow_local_active_identity() == (
        settings.active_profile().backend,
        settings.active_profile().model,
        settings.active_profile().endpoint,
    )


@pytest.mark.parametrize("existing_config", [False, True])
def test_f35_ollama_modal_cannot_redirect_verified_config_path(
    win, app, tmp_path, monkeypatch, existing_config
):
    """An approval for models.json at A may never replace models.json at B."""
    old_path = Path(os.environ["CRIBA_MODEL_CONFIG"])
    if existing_config:
        save_model_settings(default_model_settings(), old_path)
    previous = old_path.read_bytes() if old_path.exists() else None
    redirected = tmp_path / "unreviewed-other-config.json"

    selector = win.topcards.interpreter_selector
    blocked = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(blocked)
    actions._on_source_catalog(
        win, "ollama",
        SourceCatalog("ollama", (ModelChoice("ollama", "f35:redirect"),), "catalog"),
    )
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "f35:redirect")
    )

    def mutate_config_path_during_consent(*_args, **_kwargs):
        monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(redirected))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(
        QMessageBox, "question", mutate_config_path_during_consent,
    )
    selector.setCurrentIndex(index)
    app.processEvents()

    assert selector.currentData() == ("ollama_catalog", "f35:redirect")
    assert not redirected.exists(), "unreviewed profile must never be written"
    assert (old_path.read_bytes() if old_path.exists() else None) == previous


@pytest.mark.parametrize("state", ["oversized", "symlink"])
def test_f35_ollama_shared_file_snapshot_refuses_unbounded_or_linked_paths(
    tmp_path, state
):
    path = tmp_path / "models.json"
    if state == "oversized":
        path.write_bytes(b"x" * 1_048_577)
        expected_error = "exceeds 1 MiB"
    else:
        real = tmp_path / "real-models.json"
        save_model_settings(default_model_settings(), real)
        try:
            path.symlink_to(real)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this Windows environment")
        expected_error = "symlink"
    with pytest.raises(ValueError, match=expected_error):
        actions._bounded_shared_model_bytes(path)


def test_f36_ollama_reads_exact_snapshotted_config_path(
    win, monkeypatch
):
    """An open-time file A must be loaded from A, not a dynamic env default."""
    config_path = Path(os.environ["CRIBA_MODEL_CONFIG"])
    save_model_settings(default_model_settings(), config_path)
    import criba.model_config as config_module

    expected_bytes = config_path.read_bytes()
    real_decoder = config_module.load_model_settings_bytes
    seen_snapshots = []

    def watched_decoder(data):
        seen_snapshots.append(data)
        return real_decoder(data)

    monkeypatch.setattr(config_module, "load_model_settings_bytes", watched_decoder)
    monkeypatch.setattr(
        config_module, "load_model_settings",
        lambda *_args, **_kwargs: pytest.fail(
            "Ollama activation must not reopen the shared settings path"
        ),
    )
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    selector = win.topcards.interpreter_selector
    blocked = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:ollama"))
    selector.blockSignals(blocked)
    actions._on_source_catalog(
        win, "ollama",
        SourceCatalog("ollama", (ModelChoice("ollama", "f36:identity"),), "fixture"),
    )
    index = next(
        i for i in range(selector.count())
        if selector.itemData(i) == ("ollama_catalog", "f36:identity")
    )
    # Direct invocation isolates the exact load in _activate_ollama_choice.
    # A header/label refresh cannot accidentally make this sentinel green.
    blocked = selector.blockSignals(True)
    selector.setCurrentIndex(index)
    selector.blockSignals(blocked)
    assert actions._activate_ollama_choice(win, "f36:identity")
    assert seen_snapshots == [expected_bytes]
    stored = real_decoder(config_path.read_bytes())
    assert stored.active_profile().model == "f36:identity"


def test_free_view_loads_only_explicit_zero_and_keeps_full_id(win, app, monkeypatch):
    long_id = "provider/" + "full-length-model-identifier-" * 4
    catalog = SourceCatalog("hermes", (
        ModelChoice("hermes", "provider/unknown"),
        ModelChoice("hermes", long_id, zero_price_reported=True),
    ), "fixture")
    callbacks = []

    def queue(_win, worker):
        callbacks.append(worker)

    monkeypatch.setattr(actions, "_start_worker", queue)
    selector = win.interpreter_selector

    def item_index(data):
        return next((i for i in range(selector.count()) if selector.itemData(i) == data), -1)
    selector.setCurrentIndex(selector.findData("source:hermes-free"))
    callbacks[-1].signals.done.emit(catalog)
    assert selector.currentData() is None
    index = item_index(("openai_compatible", long_id))
    assert index > 0
    assert selector.itemText(index) == f"{long_id} · 0/0"
    assert long_id in selector.itemData(index, Qt.ItemDataRole.ToolTipRole)
    assert item_index(("openai_compatible", "provider/unknown")) == -1
    assert "1 con tarifa 0/0" in win.topcards.interpreter_status.text()
    selector.showPopup()
    app.processEvents()
    assert selector.view().minimumWidth() > selector.width()
    assert selector.view().textElideMode() == Qt.TextElideMode.ElideNone
    selector.hidePopup()
    selector.setCurrentIndex(selector.findData("source:hermes"))
    # Old results disappear before the next request finishes.
    assert item_index(("openai_compatible", long_id)) == -1
    callbacks[-1].signals.done.emit(catalog)
    assert item_index(("openai_compatible", "provider/unknown")) > 0
    selector.setCurrentIndex(selector.findData("source:hermes-free"))
    callbacks[-1].signals.done.emit(SourceCatalog("hermes", (
        ModelChoice("hermes", "provider/unknown"),
    ), "fixture"))
    assert selector.currentData() is None
    assert item_index(("openai_compatible", "provider/unknown")) == -1
    assert "no anuncia modelos" in win.topcards.interpreter_status.text()


def _fixture_hermes_rows(win, zero_only):
    selector = win.interpreter_selector
    previous = selector.blockSignals(True)
    selector.setCurrentIndex(selector.findData("source:hermes-free" if zero_only else "source:hermes"))
    selector.blockSignals(previous)
    actions._on_source_catalog(win, "hermes", SourceCatalog(
        "hermes", (ModelChoice("hermes", "fixture/full-hermes-id", zero_price_reported=True),),
        "fixture",
    ), zero_only=zero_only)
    return selector


def test_catalog_search_applies_only_the_explicit_current_choice(win, monkeypatch):
    from criba.ui import catalog_picker
    selector = _fixture_hermes_rows(win, False)
    assert win.topcards.catalog_search.isEnabled()
    seen = []

    def picker(_parent, rows):
        seen.extend(rows)
        return rows[0][0]

    monkeypatch.setattr(catalog_picker, "pick_catalog_row", picker)
    win.topcards.catalog_search.click()
    assert "fixture/full-hermes-id" in seen[0][1]
    assert selector.currentData() == ("openai_compatible", "fixture/full-hermes-id")


def test_catalog_search_drops_stale_index(win, monkeypatch):
    from criba.ui import catalog_picker
    selector = _fixture_hermes_rows(win, False)

    def picker(_parent, rows):
        pos = rows[0][0]
        selector.setItemData(pos, ("openai_compatible", "changed"))
        return pos

    monkeypatch.setattr(catalog_picker, "pick_catalog_row", picker)
    win.topcards.catalog_search.click()
    assert selector.currentData() is None


@pytest.mark.parametrize("reply_kind", ["paid", "missing", "error", "zero"])
def test_free_view_revalidates_current_price_before_inference(win, monkeypatch, reply_kind):
    from criba import interpreter_sources as sources
    selector = _fixture_hermes_rows(win, True)
    selector.setCurrentIndex(actions._interpreter_catalog_rows(win)[0][0])
    win.problem = "Una pregunta sintética"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def refresh(source):
        assert source == "hermes"
        if reply_kind == "error":
            raise ValueError("fixture")
        entries = () if reply_kind == "missing" else (
            ModelChoice("hermes", "fixture/full-hermes-id", zero_price_reported=reply_kind == "zero"),
        )
        return SourceCatalog(source, entries, "fixture")

    monkeypatch.setattr(sources, "discover_models", refresh)

    def run(*_args, **_kwargs):
        assert reply_kind == "zero", "unexpected expensive call"
        raise LookupError("inference boundary reached; this fixture sent no prompt")

    monkeypatch.setattr(actions, "_run_inventar", run)
    workers = []
    monkeypatch.setattr(actions, "_launch_criba_view_work", lambda _w, _t, worker, *_c: workers.append(worker))
    actions.on_inventar(win)
    assert len(workers) == 1
    if reply_kind == "zero":
        with pytest.raises(LookupError, match="sent no prompt"):
            workers[0].fn()
    else:
        with pytest.raises(RuntimeError, match="No se envió ningún prompt"):
            workers[0].fn()


def test_language_switch_preserves_loaded_catalog_and_selection(win):
    from criba.ui import i18n

    selector = _fixture_hermes_rows(win, True)
    row = actions._interpreter_catalog_rows(win)[0][0]
    selector.setCurrentIndex(row)
    data = selector.currentData()
    original_lang = i18n.lang()
    try:
        i18n.set_lang("en")
        assert "Free only" in selector.itemText(selector.findData("source:hermes-free"))
        assert win.topcards.catalog_search.accessibleName() == "Search model catalog"
        i18n.set_lang("es")
        assert "Solo gratis" in selector.itemText(selector.findData("source:hermes-free"))
        assert selector.currentData() == data
    finally:
        i18n.set_lang(original_lang)


def test_catalog_coalesces_same_source_and_ignores_outdated_reply(win, monkeypatch):
    selector = win.interpreter_selector
    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _win, worker: workers.append(worker))
    hermes_all = selector.findData("source:hermes")
    hermes_free = selector.findData("source:hermes-free")
    opencode = selector.findData("source:opencode")
    stale = SourceCatalog("hermes", (ModelChoice("hermes", "fixture/stale"),), "fixture")
    latest = SourceCatalog("hermes", (
        ModelChoice("hermes", "fixture/latest", zero_price_reported=True),
    ), "fixture")
    selector.setCurrentIndex(hermes_all)
    selector.setCurrentIndex(opencode)
    selector.setCurrentIndex(hermes_free)
    assert len(workers) == 2  # one Hermes and one OpenCode even after reselecting
    workers[0].signals.done.emit(stale)
    assert len(workers) == 3  # most recent Hermes intent replayed, not the old result
    assert selector.currentData() == "source:hermes-free"
    assert not actions._interpreter_catalog_rows(win)
    workers[2].signals.done.emit(latest)
    assert selector.currentData() is None
    assert [str(text) for _, text, _ in actions._interpreter_catalog_rows(win)] == [
        "fixture/latest · 0/0"
    ]
    actions.invalidate_model_catalog(win)
    workers[1].signals.done.emit(SourceCatalog("opencode", (
        ModelChoice("opencode", "late", "provider"),), "fixture"))
    assert [str(text) for _, text, _ in actions._interpreter_catalog_rows(win)] == [
        "fixture/latest · 0/0"
    ]


def test_catalog_offline_shows_copyable_hermes_help_and_retries_once(win, app, monkeypatch):
    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:hermes-free"))
    workers[0].signals.fail.emit("Connection failed: secret-do-not-display")
    dialog = win._source_help_dialog
    assert dialog.isVisible()
    from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton

    assert not any("secret-do-not-display" in x.text() for x in dialog.findChildren(QLabel))
    command = dialog.findChild(QLineEdit, "sourceHelpCommand")
    assert command.isReadOnly() and command.text() == "hermes proxy start"
    clipboard = app.clipboard()
    previous = clipboard.text()
    try:
        dialog.findChild(QPushButton, "sourceHelpCopy").click()
        assert clipboard.text() == "hermes proxy start"
    finally:
        clipboard.setText(previous)
    assert len(workers) == 1
    dialog.findChild(QPushButton, "sourceHelpRetry").click()
    assert len(workers) == 2
    assert win._source_help_dialog is None
    assert selector.currentData() == "source:hermes-free"


def test_empty_free_catalog_never_switches_until_operator_chooses_full(win, monkeypatch):
    from PySide6.QtWidgets import QLineEdit, QPushButton

    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:hermes-free"))
    workers[0].signals.done.emit(SourceCatalog("hermes", (), "fixture"))
    dialog = win._source_help_dialog
    assert selector.currentData() is None
    assert dialog.findChild(QLineEdit, "sourceHelpCommand") is None
    assert len(workers) == 1
    dialog.findChild(QPushButton, "sourceHelpFull").click()
    assert selector.currentData() == "source:hermes"
    assert len(workers) == 2


def test_opencode_unauthorized_has_no_insecure_start_suggestion_and_closes(win, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:opencode"))
    workers[0].signals.fail.emit("CATALOG_HTTP_401: secret")
    dialog = win._source_help_dialog
    assert dialog.isVisible()
    assert dialog.findChild(QLineEdit, "sourceHelpCommand") is None
    win.close()
    assert win._source_help_dialog is None


def test_opencode_unavailable_command_binds_only_loopback(win, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:opencode"))
    workers[0].signals.fail.emit("unavailable")
    command = win._source_help_dialog.findChild(QLineEdit, "sourceHelpCommand")
    assert command.text() == "opencode serve --hostname 127.0.0.1 --port 4096"


def test_header_cargar_modelo_opens_file_picker_and_cancel_leaves_models_unchanged(
    win, monkeypatch
):
    from criba.ui import gguf_loader

    config = Path(os.environ["CRIBA_MODEL_CONFIG"])
    assert not config.exists()
    seen = []

    def cancel(parent, _title, _directory, file_filter):
        seen.append((parent, file_filter))
        return "", ""

    monkeypatch.setattr(gguf_loader.QFileDialog, "getOpenFileName", cancel)
    win.header.model_btn.click()
    assert len(seen) == 1
    assert seen[0][0] is win and "*.gguf" in seen[0][1]
    assert not config.exists()
    assert win.interpreter_selector.currentData() is None


def test_opencode_free_and_openrouter_are_separate_and_read_only(win, monkeypatch):
    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:opencode-free"))
    workers[-1].signals.done.emit(SourceCatalog("opencode", (
        ModelChoice("opencode", "fixture-free", "opencode", zero_price_reported=True),
        ModelChoice("opencode", "paid", "opencode"),
    ), "fixture"))
    observed = [selector.itemData(i) for i in range(selector.count())]
    assert ("opencode_catalog", "opencode/fixture-free") in observed
    assert ("opencode_catalog", "opencode/paid") not in observed
    selector.setCurrentIndex(selector.findData("source:openrouter"))
    workers[-1].signals.done.emit(SourceCatalog("openrouter", (
        ModelChoice("openrouter", "provider/m:free", zero_price_reported=True),
        ModelChoice("openrouter", "provider/unknown"),
    ), "fixture"))
    observed = [selector.itemData(i) for i in range(selector.count())]
    assert ("openrouter_catalog", "provider/unknown") not in observed
    index = observed.index(("openrouter_catalog", "provider/m:free"))
    selector.setCurrentIndex(index)
    assert "NO EJECUTABLE" in win.topcards.interpreter_status.text()
    assert "Cargar modelo" in win.header.model_btn.text()
    assert len(workers) == 2


def test_empty_openrouter_never_shows_a_paid_catalog_button(win, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    workers = []
    monkeypatch.setattr(actions, "_start_worker", lambda _, worker: workers.append(worker))
    selector = win.interpreter_selector
    selector.setCurrentIndex(selector.findData("source:openrouter"))
    workers[-1].signals.done.emit(SourceCatalog("openrouter", (), "fixture"))
    dialog = win._source_help_dialog
    assert dialog is not None
    assert dialog.findChild(QPushButton, "sourceHelpFull") is None
    dialog.findChild(QPushButton, "sourceHelpRetry").click()
    assert len(workers) == 2 and selector.currentData() == "source:openrouter"


@pytest.mark.parametrize("provider", ["opencode", "openrouter"])
def test_saving_local_profile_keeps_catalog_read_only_in_generation(win, app, monkeypatch, provider):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QPushButton

    from criba.ui.model_settings_dialog import ModelSettingsDialog

    def unexpected_worker(*args, **kwargs):
        pytest.fail("Saving a local profile must not start a provider or catalog")

    monkeypatch.setattr(actions, "_start_worker", unexpected_worker)
    selector = win.interpreter_selector
    choice = (f"{provider}_catalog", "fixture/model:free")
    selector.addItem("Free fixture", choice)
    selector.setCurrentIndex(selector.count() - 1)
    before = win.topcards.interpreter_status.text()
    assert "NO EJECUTABLE" in before

    saved = []
    timer = QTimer()
    def save_visible_dialog():
        dialog = app.activeModalWidget()
        if isinstance(dialog, ModelSettingsDialog):
            timer.stop()
            dialog.name_edit.setText("Perfil de prueba")
            dialog.findChild(QPushButton, "primaryModelButton").click()
            saved.append(True)

    timer.timeout.connect(save_visible_dialog)
    timer.start(10)
    emergency = QTimer()
    emergency.setSingleShot(True)
    emergency.timeout.connect(lambda: app.activeModalWidget().reject()
                              if app.activeModalWidget() is not None else None)
    emergency.start(1500)
    try:
        win.sidebar.buttons["navModelos"].click()
    finally:
        timer.stop()
        emergency.stop()

    assert saved
    assert load_model_settings().active_profile().name == "Perfil de prueba"
    assert selector.currentData() == choice
    assert win.topcards.interpreter_status.text() == before
    assert "Cargar modelo" in win.header.model_btn.text()
