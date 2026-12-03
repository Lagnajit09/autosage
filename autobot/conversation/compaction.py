"""History compaction for old tool-call arguments.

A `create_workflow` / `update_workflow` call carries the whole graph in its
arguments and a `create_script` / `update_script` call the whole source. Kept
verbatim in history, every later turn re-sends that payload, even though the
model must re-read the current version before touching it again (gotcha
§12b.3). So in turns older than the last `keep_turns`, large payload fields
are replaced by an OUTLINE: node ids/types/labels, the edge list, or the
script's size. Ids and names stay, so the model still knows what it built and
where to look.

Invariants:
  • No message is ever removed; `tool_calls` ids and their `tool` replies stay
    paired (providers reject an unanswered call).
  • Arguments stay valid JSON — a trimmed field becomes a placeholder string.
  • Idempotent + deterministic: re-compacting changes nothing, so the
    compacted prefix is stable from turn to turn.
  • Input is never mutated (it's the fetched Django history).

The write tools refuse a placeholder passed back as data
(`is_trimmed_placeholder`), so a model that copies one can't overwrite a
script or clear a workflow with it.
"""

from __future__ import annotations

import json
from typing import Any

TRIM_MARKER = "[trimmed from history"

# Fields worth trimming per tool, and which read tool restores them.
_TRIM_FIELDS: dict[str, tuple[tuple[str, ...], str]] = {
    "create_workflow": (("nodes", "edges"), "read_workflow"),
    "update_workflow": (("nodes", "edges"), "read_workflow"),
    "create_script":   (("content",), "read_script"),
    "update_script":   (("content",), "read_script"),
}

# A field whose JSON is at or under this size is kept as is — the outline
# wouldn't be meaningfully smaller than a small graph or a short script.
COMPACT_ARG_CHARS = 600

_MAX_OUTLINE_NODES = 30
_MAX_OUTLINE_EDGES = 40
_MAX_LABEL_CHARS = 40


def is_trimmed_placeholder(value: Any) -> bool:
    """True if `value` is a history placeholder rather than real data."""
    return isinstance(value, str) and value.lstrip().startswith(TRIM_MARKER)


def placeholder_error(
    args: dict[str, Any], fields: tuple[str, ...], read_tool: str,
) -> str | None:
    """Error text if a write call passed a history placeholder as data."""
    for field in fields:
        if is_trimmed_placeholder(args.get(field)):
            return (
                f"`{field}` is a '{TRIM_MARKER} …]' placeholder copied from "
                f"an older turn, not real data. Call {read_tool} to get the "
                f"current version, apply the change, and send the full `{field}`."
            )
    return None


def _clip(text: str, limit: int = _MAX_LABEL_CHARS) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _node_outline(node: Any) -> str:
    if not isinstance(node, dict):
        return "?"
    node_id = str(node.get("id") or "?")
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    kind = str(node.get("type") or "?")
    sub = data.get("type")
    if sub:
        kind = f"{kind}/{sub}"
    label = data.get("label")
    out = f"{node_id} ({kind}"
    if label:
        out += f' "{_clip(label)}"'
    script = data.get("selectedScript")
    if isinstance(script, dict) and script.get("scriptId"):
        out += f" script {script['scriptId']}"
    if data.get("schedule"):
        out += f" cron {_clip(data['schedule'], 20)}"
    return out + ")"


def _edge_outline(edge: Any) -> str:
    if not isinstance(edge, dict):
        return "?"
    out = f"{edge.get('source') or '?'}→{edge.get('target') or '?'}"
    handle = edge.get("sourceHandle")
    if handle:
        out += f"[{handle}]"
    return out


def _outline_list(items: list[Any], fmt, cap: int) -> str:
    shown = [fmt(i) for i in items[:cap]]
    more = len(items) - cap
    if more > 0:
        shown.append(f"… +{more} more")
    return ", ".join(shown)


def _placeholder(field: str, value: Any, read_tool: str) -> str:
    restore = f"Call {read_tool} for the current version."
    if field == "nodes" and isinstance(value, list):
        return (
            f"{TRIM_MARKER}: {len(value)} nodes — "
            f"{_outline_list(value, _node_outline, _MAX_OUTLINE_NODES)}. "
            f"{restore}]"
        )
    if field == "edges" and isinstance(value, list):
        return (
            f"{TRIM_MARKER}: {len(value)} edges — "
            f"{_outline_list(value, _edge_outline, _MAX_OUTLINE_EDGES)}. "
            f"{restore}]"
        )
    if field == "content" and isinstance(value, str):
        lines = value.count("\n") + (0 if value.endswith("\n") else 1)
        return (
            f"{TRIM_MARKER}: {lines}-line script source "
            f"({len(value)} chars). {restore}]"
        )
    return f"{TRIM_MARKER}: {field}. {restore}]"


def _compact_call(tc: Any) -> Any:
    """Return `tc` with large payload fields trimmed (or `tc` unchanged)."""
    if not isinstance(tc, dict):
        return tc
    fn = tc.get("function")
    if not isinstance(fn, dict):
        return tc
    spec = _TRIM_FIELDS.get(fn.get("name") or "")
    if spec is None:
        return tc
    fields, read_tool = spec
    raw = fn.get("arguments")
    if isinstance(raw, str):
        try:
            args = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return tc
    elif isinstance(raw, dict):
        args = raw
    else:
        return tc
    if not isinstance(args, dict):
        return tc

    changed = False
    new_args = dict(args)
    for field in fields:
        if field not in args or is_trimmed_placeholder(args[field]):
            continue
        try:
            size = len(json.dumps(args[field], ensure_ascii=False))
        except (TypeError, ValueError):
            continue
        if size <= COMPACT_ARG_CHARS:
            continue
        new_args[field] = _placeholder(field, args[field], read_tool)
        changed = True
    if not changed:
        return tc

    # Keep the stored shape: a JSON string stays a string, a dict a dict.
    new_raw: Any = (
        json.dumps(new_args, ensure_ascii=False)
        if isinstance(raw, str) else new_args
    )
    return {**tc, "function": {**fn, "arguments": new_raw}}


def _compaction_cut(messages: list[dict[str, Any]], keep_turns: int) -> int:
    """Index before which messages belong to turns older than `keep_turns`.

    A turn starts at a user message. Only COMPLETED turns count (a trailing
    user message with nothing after it is the turn being answered now), so
    `keep_turns=2` keeps the last two finished exchanges at full detail.
    """
    starts = [
        i for i, m in enumerate(messages)
        if m.get("role") == "user" and i < len(messages) - 1
    ]
    if keep_turns <= 0:
        return len(messages)
    if len(starts) <= keep_turns:
        return 0
    return starts[-keep_turns]


def compact_old_tool_calls(
    messages: list[dict[str, Any]],
    keep_turns: int,
) -> list[dict[str, Any]]:
    """Trim large write-tool arguments in turns older than `keep_turns`."""
    cut = _compaction_cut(messages, keep_turns)
    if cut <= 0:
        return list(messages)
    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        calls = m.get("tool_calls") if i < cut else None
        if m.get("role") == "assistant" and isinstance(calls, list) and calls:
            new_calls = [_compact_call(tc) for tc in calls]
            if any(a is not b for a, b in zip(new_calls, calls)):
                m = {**m, "tool_calls": new_calls}
        out.append(m)
    return out
