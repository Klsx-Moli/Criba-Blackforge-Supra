"""Shadow's partial status distinguishes context limits from arbitrary error text."""

from types import SimpleNamespace

import pytest
from criba.ui import actions


@pytest.mark.parametrize(
    ("limit", "show_context"),
    [
        ({"requested_tokens": 3064, "available_tokens": 2048}, True),
        ({"requested_tokens": 2048, "available_tokens": 3064}, False),
        ({"requested_tokens": "3064", "available_tokens": True}, False),
        ({"requested_tokens": 3064}, False),
        (None, False),
    ],
)
def test_partial_local_model_routes_typed_diagnostic_to_activity(monkeypatch, limit, show_context):
    activity = []
    footer = []
    monkeypatch.setattr(
        actions, "_activity", lambda _win, _color, message: activity.append(message),
    )
    win = SimpleNamespace(footerSegs={"fsModelo": SimpleNamespace(set_value=footer.append)})
    actions._render_generation_model_status(win, {
        "semantic_generation": {
            "status": "partial",
            "model": "GGUF QA",
            "enhanced_count": 2,
            "candidate_count": 12,
            "context_limit": limit,
            "error": "Texto no confiable del runtime.",
        },
    })
    assert len(activity) == 1
    assert "2/12" in activity[0] and "respuesta parcial" in activity[0]
    assert ("Amplíalo en Modelos IA" in activity[0]) is show_context
    assert ("3064 necesarios, 2048 disponibles" in activity[0]) is show_context
    assert "Texto no confiable" not in activity[0]
    assert footer == ["GGUF QA"]
