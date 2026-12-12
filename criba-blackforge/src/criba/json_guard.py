"""Bound JSON container nesting independently of CPython's decoder version."""
from __future__ import annotations

MAX_JSON_NESTING = 128


def require_bounded_json_nesting(raw: str | bytes) -> None:
    """Reject overly nested structures before the decoder allocates them.

    This is only a lexical resource bound; json.loads still validates syntax,
    duplicate keys, encoding and nonfinite numbers at the calling boundary.
    Brackets inside strings (including escaped quotes) do not count.
    """
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_NESTING:
                raise ValueError("JSON nesting exceeds safety limit")
        elif char in "]}":
            depth -= 1
