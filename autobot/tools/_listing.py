"""Compact list-tool rows for the model.

A list result is re-sent on every later round of the turn (and kept in the
history after it), so each field costs tokens many times over. List tools
return only what the model uses to pick an item and call the next tool;
`read_*` tools stay complete.
"""

from __future__ import annotations

from typing import Any

_MAX_TEXT = 160


def short_time(value: Any) -> Any:
    """ISO timestamp → minute precision UTC-ish string ("2026-12-03 05:58").

    Anything that isn't an ISO string (None, "Never", …) passes through.
    """
    if not isinstance(value, str) or len(value) < 16 or value[10] != "T":
        return value
    return value[:10] + " " + value[11:16]


def clip(value: Any, limit: int = _MAX_TEXT) -> Any:
    """Trim a long free-text field (descriptions) to `limit` chars."""
    if not isinstance(value, str) or len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def compact(row: dict[str, Any]) -> dict[str, Any]:
    """Drop empty values ("", None, [], {}) — they say nothing."""
    return {k: v for k, v in row.items() if v not in ("", None, [], {})}
