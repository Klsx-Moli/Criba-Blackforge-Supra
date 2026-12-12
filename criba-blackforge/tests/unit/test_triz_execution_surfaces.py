"""T057's canonical execution reaches CLI JSON and the actual Qt dialog."""

from __future__ import annotations

import json

import pytest
from criba.cli import main
from criba.intelligence.execution import execute_technique
from criba.intelligence.registry import TechniqueRegistry

PROBLEM = "Reducir esperas en recepción sin ampliar el local"


def test_t057_legacy_catalog_is_json_serializable(capsys):
    assert main(["tecnicas", PROBLEM, "--ejecutar", "T057"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operator"].endswith(".list_principles")
    assert [row["number"] for row in payload["results"]] == list(range(1, 41))


def test_t057_cli_prepares_only_chosen_principles(tmp_path, capsys):
    params = tmp_path / "input.json"
    params.write_text('{"params":{"principle_numbers":[23,3]}}', encoding="utf-8")
    assert main(["tecnicas", PROBLEM, "--ejecutar", "T057", "--entrada", str(params)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operator"].endswith(".prepare_triz_selection")
    assert [row["number"] for row in payload["results"]] == [23, 3]
    assert all(
        row["problem"] == PROBLEM
        and row["kind"] == "HYPOTHESIS_PROMPT"
        and row["validation"] == "NOT_VERIFIED"
        and row["matrix_available"] is False
        for row in payload["results"]
    )
    assert all(PROBLEM in row["prompt"] for row in payload["results"])


@pytest.mark.parametrize("numbers", [None, "23", [], [False], [3.0], [0], [41], [3, 3]])
def test_t057_rejects_malformed_explicit_selection(numbers):
    with pytest.raises(ValueError, match="principle_numbers"):
        execute_technique(
            TechniqueRegistry(), "T057", PROBLEM, params={"principle_numbers": numbers}
        )


def test_t057_explicit_click_roundtrips_qt_json(monkeypatch):
    pytest.importorskip("PySide6")
    from criba.ui.dialogs import show_tecnicas
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QDialog,
        QLineEdit,
        QPushButton,
        QTextEdit,
    )

    app = QApplication.instance() or QApplication([])
    outputs = []

    def drive(dialog):
        picker = dialog.findChild(QComboBox)
        found = picker.findData("T057")
        assert found >= 0
        picker.setCurrentIndex(found)
        problem = next(
            q
            for q in dialog.findChildren(QLineEdit)
            if q.placeholderText().startswith("Problema/entrada")
        )
        problem.setText(PROBLEM)
        out, params = dialog.findChildren(QTextEdit)
        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Ejecutar técnica")
        params.setPlainText('{"principle_numbers":[23,3]}')
        button.click()
        outputs.append(json.loads(out.toPlainText()))
        params.setPlainText(json.dumps({"principle_numbers": [23, 3], "tradeoff": _TRADEOFF}))
        button.click()
        outputs.append(json.loads(out.toPlainText()))
        return 0

    monkeypatch.setattr(QDialog, "exec", drive)
    show_tecnicas(None)
    assert [row["number"] for row in outputs[0]["results"]] == [23, 3]
    assert len(outputs) == 2
    assert outputs[1]["technique"] == "T057"
    (tradeoff,) = outputs[1]["results"]
    assert tradeoff["validation"] == "NOT_VERIFIED"
    assert tradeoff["protect"] == _TRADEOFF["protect"]
    assert [row["number"] for row in tradeoff["prompts"]] == [23, 3]
    app.processEvents()


_TRADEOFF = {
    "improve": "Reducir tiempo de espera",
    "protect": "Conservar accesibilidad",
}


def test_t057_cli_prepares_explicit_tradeoff_without_mining(tmp_path, capsys):
    params = tmp_path / "input.json"
    params.write_text(json.dumps({
        "params": {"principle_numbers": [23, 3], "tradeoff": _TRADEOFF},
    }), encoding="utf-8")
    assert main(["tecnicas", PROBLEM, "--ejecutar", "T057", "--entrada", str(params)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operator"].endswith(".prepare_declared_tradeoff")
    (result,) = payload["results"]
    assert result["improve"] == _TRADEOFF["improve"]
    assert result["protect"] == _TRADEOFF["protect"]
    assert result["input_status"] == "USER_DECLARED_UNVERIFIED"
    assert result["selection_source"] == "CALLER"
    assert result["matrix_available"] is False
    assert [row["number"] for row in result["prompts"]] == [23, 3]


@pytest.mark.parametrize("params", [
    {"tradeoff": _TRADEOFF},
    {"tradeoff": None, "principle_numbers": [3]},
    {"tradeoff": {"improve": "Algo"}, "principle_numbers": [3]},
    {"tradeoff": _TRADEOFF | {"claimed_verified": True}, "principle_numbers": [3]},
])
def test_t057_rejects_bad_tradeoff_instead_of_falling_back(params):
    with pytest.raises(ValueError, match="tradeoff|principle_numbers"):
        execute_technique(TechniqueRegistry(), "T057", PROBLEM, params=params)


def test_t058_canon_is_not_enabled_by_declared_tradeoff():
    from criba.intelligence.execution import ExecutionError

    with pytest.raises(ExecutionError, match="PLANNED"):
        execute_technique(TechniqueRegistry(), "T058", PROBLEM, params={
            "tradeoff": _TRADEOFF, "principle_numbers": [3],
        })


def test_shadow_techniques_real_sidebar_accepts_tradeoff_and_rejects_non_object(
    tmp_path, monkeypatch,
):
    from pathlib import Path

    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton, QTextEdit

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRIBASHADOW_HOME", str(tmp_path))
    monkeypatch.setenv("CRIBA_MODEL_CONFIG", str(tmp_path / "models.json"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "shadow_ui"))
    from shadow_window import ShadowWindow

    app = QApplication.instance() or QApplication([])
    win = ShadowWindow(database=str(tmp_path / "shadow.sqlite3"))
    observed = {}
    errors = []

    def drive_modal():
        dialog = app.activeModalWidget()
        if dialog is None:
            errors.append(AssertionError("Sidebar click did not open a modal"))
            return
        try:
            assert dialog.parent() is win
            assert dialog.isVisible()
            picker = dialog.findChild(QComboBox)
            assert picker.findData("T058") == -1
            index = picker.findData("T057")
            assert index >= 0
            picker.setCurrentIndex(index)
            problem = next(q for q in dialog.findChildren(QLineEdit)
                           if q.placeholderText().startswith("Problema/entrada"))
            problem.setText(PROBLEM)
            out, params = dialog.findChildren(QTextEdit)
            button = next(b for b in dialog.findChildren(QPushButton)
                          if b.text() == "Ejecutar técnica")
            params.setPlainText(json.dumps({"principle_numbers": [23, 3], "tradeoff": _TRADEOFF}))
            button.click()
            observed["valid"] = json.loads(out.toPlainText())
            for value in ("null", "[]", "true", '"principle_numbers"'):
                params.setPlainText(value)
                button.click()
                observed[value] = out.toPlainText()
        except Exception as exc:
            errors.append(exc)
        finally:
            dialog.reject()

    win.show()
    try:
        btn = win.sidebar.buttons["navTecnicas"]
        assert btn.isVisibleTo(win) and btn.isEnabled()
        QTimer.singleShot(0, drive_modal)
        btn.click()
        app.processEvents()
        assert not errors, errors
        assert not btn.isChecked()
        (result,) = observed.pop("valid")["results"]
        assert result["validation"] == "NOT_VERIFIED"
        assert result["selection_source"] == "CALLER"
        assert result["protect"] == _TRADEOFF["protect"]
        assert [row["number"] for row in result["prompts"]] == [23, 3]
        assert len(observed) == 4
        assert all(value == "Error: los parámetros deben ser un objeto JSON"
                   for value in observed.values())
    finally:
        win.close()
        app.processEvents()


@pytest.mark.parametrize("bad_params", [None, [], True, "principle_numbers"])
def test_t057_cli_rejects_explicit_non_object_params(tmp_path, capsys, bad_params):
    path = tmp_path / "input.json"
    path.write_text(json.dumps({"params": bad_params}), encoding="utf-8")
    assert main(["tecnicas", PROBLEM, "--ejecutar", "T057", "--entrada", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "params debe ser un objeto JSON" in captured.err
