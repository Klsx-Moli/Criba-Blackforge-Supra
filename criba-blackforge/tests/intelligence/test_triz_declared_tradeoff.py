"""Contract tests for manually declared TRIZ tradeoff preparation."""
import json

import pytest
from criba.intelligence.invention import triz

_PROBLEM = "Make a reusable lunchbox easier to carry"
_IMPROVE = "Reduce empty weight"
_PROTECT = "Retain resistance to dents"


def _prepare(**overrides):
    args = {
        "problem": _PROBLEM,
        "improve": _IMPROVE,
        "protect": _PROTECT,
        "principle_numbers": [3, 23],
    }
    return triz.prepare_declared_tradeoff(**(args | overrides))


def test_declared_tradeoff_preserves_roles_and_order():
    result = json.loads(json.dumps(_prepare()))
    assert result["input_status"] == "USER_DECLARED_UNVERIFIED"
    assert result["matrix_available"] is False
    assert result["selection_source"] == "CALLER"
    assert result["validation"] == "NOT_VERIFIED"
    assert [row["number"] for row in result["prompts"]] == [3, 23]
    assert len({row["prompt"] for row in result["prompts"]}) == 2
    for row in result["prompts"]:
        for label in (_PROBLEM, _IMPROVE, _PROTECT):
            assert label in row["prompt"]
        assert "condición de fracaso" in row["prompt"]
    reversed_result = _prepare(improve=_PROTECT, protect=_IMPROVE)
    assert reversed_result["improve"] == _PROTECT
    assert reversed_result["protect"] == _IMPROVE
    assert result["prompts"] != reversed_result["prompts"]


@pytest.mark.parametrize(
    "change",
    [
        {"improve": None}, {"protect": "  "}, {"problem": 42},
        {"improve": "   RETAIN resistance\tto dents  "},
        {"protect": "a" * 501}, {"principle_numbers": []},
        {"protect": "dents\x00"}, {"principle_numbers": [41]},
        {"principle_numbers": [True]}, {"principle_numbers": [3, 3]},
    ],
)
def test_invalid_or_duplicate_tradeoff_is_rejected(change):
    with pytest.raises(ValueError):
        _prepare(**change)
