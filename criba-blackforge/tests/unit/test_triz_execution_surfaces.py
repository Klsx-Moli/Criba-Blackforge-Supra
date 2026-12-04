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
        return 0

    monkeypatch.setattr(QDialog, "exec", drive)
    show_tecnicas(None)
    assert [row["number"] for row in outputs[0]["results"]] == [23, 3]
    assert len(outputs) == 1
    app.processEvents()
