"""Conservative first-view tie-break. Never a score or verified benefit."""
from __future__ import annotations

import re
import unicodedata


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _anchored(quote: object, text: object) -> bool:
    q = _text(quote)
    return 5 <= len(q) <= 500 and bool(
        re.search(r"(?<!\w)" + re.escape(q) + r"(?!\w)", _text(text))
    )


def _supported(query: object, entry: dict) -> bool:
    critique = entry.get("critica")
    if (
        entry.get("estado_interpretacion") != "PROPUESTA"
        or not isinstance(critique, dict)
        or critique.get("evaluation_status") != "CRITIQUED"
    ):
        return False
    response = critique.get("respuesta")
    test = entry.get("prueba")
    if not isinstance(response, dict) or response.get("pertinente") is not True:
        return False
    link = response.get("correspondencia")
    return (
        isinstance(test, dict)
        and isinstance(link, dict)
        and link.get("mejora_objetivo") is True
        and bool(_text(link.get("vinculo")))
        and _anchored(link.get("objetivo_cita"), query)
        and _anchored(link.get("mecanismo_cita"), entry.get("mecanismo"))
        and _anchored(link.get("metrica_cita"), test.get("metrica"))
    )


def initial_interpreter_index(query: object, entries: list[dict]) -> int:
    if not entries or not isinstance(entries[0], dict):
        return 0
    score = entries[0].get("score")
    # No evidence of an actual tie when a legacy unmeasured zero is stored.
    if type(score) not in (int, float) or not 0 < score < float("inf"):
        return 0
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        value = entry.get("score")
        if type(value) in (int, float) and value == score and _supported(query, entry):
            return i
    return 0
