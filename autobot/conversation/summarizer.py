"""Conversation-size primitives shared by the chat loop and the summary agent.

  1. Token accounting via tiktoken's `cl100k_base` (vendor-neutral
     approximation, ±10–20% off per-provider but good enough to gate
     the summarization trigger).
  2. Model limits: context window lookup (`context_window_for`) and the
     input budget left after the output reserve.
  3. Pre-compaction: collapse tool messages >2KB to one-line digests
     in-memory (full content stays in Postgres for audit).
  4. Loading / saving Summary rows (Django, cached in Redis).

When and how a summary is made lives in `conversation/summary_agent.py`.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any

import tiktoken

from conversation.cache import get_cache
from conversation.persistence import DjangoUnavailable, get_django_client
from llm.client import LLMResolution

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _get_tiktoken_encoding():
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    if not text:
        return 0
    return len(_get_tiktoken_encoding().encode(text))


def count_message_tokens(messages: list[dict[str, Any]]) -> int:
    """Approximate token cost of an OpenAI-format messages list.

    Uses 3 tokens per message for role+wrapping overhead plus 2 priming
    tokens (per OpenAI's reference doc).
    """
    total = 0
    for m in messages:
        total += 3
        content = m.get("content") or ""
        total += count_tokens(content)
        tool_calls = m.get("tool_calls") or []
        for tc in tool_calls:
            if isinstance(tc, dict):
                try:
                    total += count_tokens(json.dumps(tc))
                except (TypeError, ValueError):
                    total += 50
        tool_call_id = m.get("tool_call_id") or ""
        if tool_call_id:
            total += count_tokens(tool_call_id)
    return total + 2


# ── Context windows ─────────────────────────────────────────────────────────
#
# The window only sets WHEN history gets summarized (target = ratio × window).
# Too small → summaries far too often (cost + lost detail); too large → the
# provider rejects an over-long request. So each source below is ordered by
# how sure it is about THIS host serving THIS model, and the guessy ones lean
# low. Resolution order (`get_model_context_window`):
#
#   1. AUTOBOT_MODEL_CONTEXT_WINDOWS (operator override)
#   2. litellm's entry for this exact provider + model
#   3. _MODEL_CONTEXT_WINDOWS below (models' published windows)
#   4. litellm entries for the same model on OTHER hosts (lower median,
#      capped at _MAX_GUESSED_WINDOW)
#   5. _DEFAULT_CONTEXT_WINDOW
#
# litellm's map (`litellm.model_cost`) is fetched from GitHub at import and
# falls back to the copy bundled with the installed version when that fails
# (far fewer models), so it is never the only source. Its `nvidia_nim/`
# entries carry the output limit only — never use `max_output_tokens` as the
# window, it's a fraction of it.

# Published windows of commonly used models. Keys match the model id's last
# path segment, exactly or as a substring (versioned / suffixed variants), so
# keep them specific enough not to catch a different model.
_MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # Gemini — 1M context.
    "gemini-1.5-flash":   1_000_000,
    "gemini-1.5-pro":     1_000_000,
    "gemini-2.0-flash":   1_000_000,
    "gemini-2.5-flash":   1_000_000,
    "gemini-2.5-pro":     2_000_000,
    # OpenAI / OpenAI-compatible.
    "gpt-4o":             128_000,
    "gpt-4o-mini":        128_000,
    "gpt-4-turbo":        128_000,
    "gpt-oss-20b":        131_072,
    "gpt-oss-120b":       131_072,
    # Llama.
    "llama-3.1-70b-versatile":          131_072,
    "llama-3.1-8b-instant":             131_072,
    "llama-3.3-70b":                    131_072,
    "llama-4-scout-17b-16e-instruct":   131_072,
    # Older Groq Llama-3 — much smaller context.
    "llama3-70b-8192":    8_192,
    "llama3-8b-8192":     8_192,
    # Mistral small (3.1 / 3.2) — 128k.
    "mistral-small-3.1":  128_000,
    "mistral-small-3.2":  128_000,
    # Gemma 3 — 128k.
    "gemma-3-27b":        128_000,
    "gemma-3-12b":        128_000,
    # DeepSeek's own API.
    "deepseek-chat":      128_000,
    "deepseek-reasoner":  128_000,
    # Anthropic.
    "claude-3-5-sonnet":  200_000,
    "claude-3-haiku":     200_000,
    "claude-sonnet-4":    200_000,
    "claude-opus-4":      200_000,
}

# Conservative fallback — summarize early rather than 400 on overflow.
_DEFAULT_CONTEXT_WINDOW = 32_000
# Below this an entry is almost certainly a typo or a bogus map value.
_MIN_CONTEXT_WINDOW = 4_096
# Ceiling for a window borrowed from OTHER hosts: the same weights are served
# anywhere from 32k to 1M (Nemotron 3.5 Super VL), and the 1M hosts are the
# exception. An operator who knows better sets the override.
_MAX_GUESSED_WINDOW = 262_144


def _segment(model: str) -> str:
    """The model's own name: last path segment, no `:free`-style suffix,
    lowercased, without the `nvidia-` that NVIDIA's HF names repeat."""
    seg = model.rsplit("/", 1)[-1].split(":", 1)[0].lower().strip()
    return seg.removeprefix("nvidia-")


def _window(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= _MIN_CONTEXT_WINDOW else None


def _parse_overrides(raw: str) -> dict[str, int]:
    """`AUTOBOT_MODEL_CONTEXT_WINDOWS` → {lowercased key: tokens}."""
    out: dict[str, int] = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        key, sep, value = entry.rpartition("=")
        try:
            tokens = int(value.strip().replace("_", ""))
        except ValueError:
            tokens = 0
        if not sep or not key.strip() or tokens < _MIN_CONTEXT_WINDOW:
            logger.warning(
                "Bad AUTOBOT_MODEL_CONTEXT_WINDOWS entry %r — expected "
                "`model=tokens` with tokens >= %d", entry, _MIN_CONTEXT_WINDOW,
            )
            continue
        out[key.strip().lower()] = tokens
    return out


def _from_override(provider: str, model: str) -> int | None:
    from settings import get_settings

    overrides = _parse_overrides(
        getattr(get_settings(), "AUTOBOT_MODEL_CONTEXT_WINDOWS", ""),
    )
    if not overrides:
        return None
    lowered = model.lower()
    for key in (f"{provider}/{lowered}" if provider else None, lowered,
                lowered.split(":", 1)[0], _segment(model)):
        if key and key in overrides:
            return overrides[key]
    return None


def _litellm_map() -> dict[str, dict[str, Any]]:
    try:
        import litellm

        return litellm.model_cost or {}
    except Exception:  # noqa: BLE001 — a broken map must never break a turn
        logger.warning("litellm model map unavailable", exc_info=True)
        return {}


def _from_litellm_exact(provider: str, model: str) -> int | None:
    """This provider's own entry for this model (host-specific)."""
    cost = _litellm_map()
    names = [model, model.split(":", 1)[0]]
    for name in names:
        for key in ((f"{provider}/{name}" if provider else None), name):
            entry = cost.get(key) if key else None
            if not entry:
                continue
            # A bare key only counts when it's this provider's model.
            if key == name and provider and entry.get("litellm_provider") not in (None, provider):
                continue
            window = _window(entry.get("max_input_tokens"))
            if window:
                return window
    return None


def _from_table(model: str) -> int | None:
    seg = _segment(model)
    if seg in _MODEL_CONTEXT_WINDOWS:
        return _MODEL_CONTEXT_WINDOWS[seg]
    # Substring match catches versioned variants (e.g. "gemini-2.5-flash-001").
    for key, window in _MODEL_CONTEXT_WINDOWS.items():
        if key in seg:
            return window
    return None


def _from_litellm_hosts(model: str) -> tuple[int, int] | None:
    """Same model on other hosts → (lower median window, host count).

    Hosts cap the same weights very differently (Llama 3.3 70B: 12k–131k),
    so the max would overflow and the min would summarize constantly; the
    lower median is the usual serving size, rounded towards safe, and never
    above `_MAX_GUESSED_WINDOW`.
    """
    seg = _segment(model)
    if not seg:
        return None
    windows = sorted(
        w for key, entry in _litellm_map().items()
        if _segment(key) == seg
        and entry.get("mode") in (None, "chat", "responses")
        and (w := _window(entry.get("max_input_tokens")))
    )
    if not windows:
        return None
    return min(windows[(len(windows) - 1) // 2], _MAX_GUESSED_WINDOW), len(windows)


@lru_cache(maxsize=256)
def _resolve_context_window(provider: str, model: str) -> tuple[int, str]:
    window = _from_override(provider, model)
    source = "override"
    if window is None:
        window, source = _from_litellm_exact(provider, model), "litellm"
    if window is None:
        window, source = _from_table(model), "table"
    if window is None:
        hosts = _from_litellm_hosts(model)
        if hosts:
            window, count = hosts
            source = f"litellm-other-hosts({count})"
    if window is None:
        window, source = _DEFAULT_CONTEXT_WINDOW, "default"
    # Once per model per process (cached) — says where the number came from.
    logger.info(
        "Context window %s/%s = %d (source=%s)",
        provider or "-", model, window, source,
    )
    return window, source


def model_limits(model_name: str, provider: str = "") -> tuple[int, str]:
    """(context window, where it came from) for a model — the value the
    personal-model form shows when the user leaves the field blank."""
    model = (model_name or "").strip()
    if not model:
        return _DEFAULT_CONTEXT_WINDOW, "default"
    return _resolve_context_window((provider or "").lower().strip(), model)


def get_model_context_window(model_name: str, provider: str = "") -> int:
    """Context window from the automatic lookup (no user override).

    `provider` is the Autosage provider (`nvidia_nim`, `openrouter`, …) and
    `model_name` the model id as configured (the resolution's `model_name`,
    NOT the litellm wire model — NVIDIA goes over the wire as `openai/…`).
    """
    return model_limits(model_name, provider)[0]


def context_window_for(resolution: LLMResolution) -> int:
    """The window to plan against: the user's own value for a personal
    model, else the automatic lookup."""
    if resolution.context_window:
        return resolution.context_window
    return get_model_context_window(resolution.model_name, resolution.provider)


# Kept free for the reply when the model's max output isn't known: enough for
# a long answer, never more than a quarter of a small window.
_DEFAULT_OUTPUT_RESERVE = 8_192


def input_budget(resolution: LLMResolution) -> int:
    """Tokens the prompt may use: the window minus the output reserve."""
    window = context_window_for(resolution)
    reserve = resolution.max_output_tokens or min(_DEFAULT_OUTPUT_RESERVE, window // 4)
    return max(window - min(reserve, window // 2), _MIN_CONTEXT_WINDOW // 2)


# Tool messages over this size are digested before being sent to the LLM.
TOOL_RESULT_BYTES_THRESHOLD = 2048


def precompact_tool_results(
    messages: list[dict[str, Any]],
    max_bytes: int = TOOL_RESULT_BYTES_THRESHOLD,
) -> list[dict[str, Any]]:
    """Replace oversized `role: tool` messages with a short digest.

    Returns a new list — does not mutate input or Django storage.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.get("role") != "tool":
            out.append(m)
            continue
        content = m.get("content") or ""
        if len(content.encode("utf-8", errors="replace")) <= max_bytes:
            out.append(m)
            continue
        digest = _tool_result_digest(content)
        # Preserve every other field so tool_call_id stays bound to the
        # originating assistant tool_call.
        compacted = {**m, "content": digest}
        out.append(compacted)
    return out


# What a digest keeps: short top-level scalars (ids, names, statuses, exit
# codes, error messages) — the facts later turns refer back to. A digest that
# only listed key names lost e.g. the id of a workflow the model had just
# created.
_DIGEST_MAX_SCALARS = 12
_DIGEST_MAX_SCALAR_CHARS = 200
_DIGEST_NESTED_KEYS = ("id", "name", "status")
_DIGEST_FOOTER = "call the tool again if you need the full data"


def _digest_scalar(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        text = " ".join(value.split())
        if len(text) > _DIGEST_MAX_SCALAR_CHARS:
            # Head + tail: a log tail's real error is usually at the END.
            head = _DIGEST_MAX_SCALAR_CHARS // 3
            tail = _DIGEST_MAX_SCALAR_CHARS - head - 1
            text = text[:head] + "…" + text[-tail:]
        return json.dumps(text, ensure_ascii=False)
    return None


def digest_tool_result(content: str) -> str:
    """One-line digest of a tool result (ids, names, statuses, counts)."""
    return _tool_result_digest(content)


def is_digest(content: str) -> bool:
    """True for a result that is already a digest (or a one-line error)."""
    return content.startswith(("[tool result compacted", "[tool error"))


def _tool_result_digest(content: str) -> str:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return (
            f"[tool result compacted: {len(content)} chars of non-JSON "
            f"content; {_DIGEST_FOOTER}]"
        )
    if not isinstance(parsed, dict):
        return (
            f"[tool result compacted: non-object JSON of {len(content)} "
            f"chars; {_DIGEST_FOOTER}]"
        )
    if "error" in parsed:
        return f"[tool error: {parsed['error']}]"

    kept: list[str] = []
    counts: list[str] = []
    for key, value in parsed.items():
        if isinstance(value, list):
            counts.append(f"{len(value)} {key}")
        elif isinstance(value, dict):
            # One level down for wrapper objects ({"run": {...}}).
            for sub in _DIGEST_NESTED_KEYS:
                rendered = _digest_scalar(value.get(sub)) if sub in value else None
                if rendered is not None:
                    kept.append(f"{key}.{sub}={rendered}")
        elif value is not None:
            rendered = _digest_scalar(value)
            if rendered is not None:
                kept.append(f"{key}={rendered}")
    kept = kept[:_DIGEST_MAX_SCALARS]

    parts = []
    if kept:
        parts.append(", ".join(kept))
    if counts:
        parts.append(", ".join(counts))
    if not parts:
        parts.append(f"object with keys {', '.join(list(parsed)[:6])}")
    return f"[tool result compacted: {'; '.join(parts)}; {_DIGEST_FOOTER}]"


async def load_latest_summary(
    thread_id: str,
    jwt: str,
) -> dict[str, Any] | None:
    """Return the latest summary dict for a thread, or None.

    Tries Redis first; on miss, fetches from Django and warms the cache.
    """
    cache = get_cache()
    cached = await cache.get_thread_summary(thread_id)
    if cached:
        try:
            data = json.loads(cached)
            if isinstance(data, dict) and "summary_text" in data:
                return data
        except json.JSONDecodeError:
            logger.info(
                "Stale plain-text summary cache for thread %s; reloading",
                thread_id,
            )

    client = get_django_client()
    try:
        s, body = await client.request(
            method="GET",
            path=f"/api/autobot/threads/{thread_id}/summaries/",
            jwt=jwt,
            params={"page": "1", "page_size": "1"},
        )
    except DjangoUnavailable as e:
        logger.warning("Summary fetch failed (storage unreachable): %s", e)
        return None
    if s != 200:
        return None
    summaries = ((body or {}).get("data") or {}).get("summaries") or []
    if not summaries:
        return None
    latest = summaries[0]
    try:
        await cache.set_thread_summary(thread_id, json.dumps(latest, default=str))
    except Exception as e:
        logger.warning("Failed to warm summary cache: %s", e)
    return latest


# Every message after the last summary is loaded (the summary agent keeps
# that near AUTOBOT_SUMMARY_TRIGGER_TOKENS); this is only a safety cap —
# Django's page maximum.
HISTORY_MAX_MESSAGES = 200


async def load_history(
    client: Any, thread_id: str, jwt: str, *, after: str = "",
) -> tuple[int, list[dict[str, Any]]]:
    """(status, chronological messages after the summary anchor `after`).

    Everything after the last summary — no fixed window, so nothing drops
    off unsummarized. An unknown anchor (400) falls back to the newest
    messages; so does an older Django that ignores `after`, which is why the
    anchor and everything before it are dropped here too.
    """
    params = {
        "page": "1",
        "page_size": str(HISTORY_MAX_MESSAGES),
        "ordering": "-created_at",
    }
    path = f"/api/autobot/threads/{thread_id}/messages/"
    status_code, env = 0, None
    if after:
        status_code, env = await client.request(
            method="GET", path=path, jwt=jwt, params={**params, "after": after},
        )
        if status_code == 400:
            logger.warning(
                "Summary anchor %s unknown in thread %s; loading the newest "
                "messages", after, thread_id,
            )
    if not after or status_code == 400:
        status_code, env = await client.request(
            method="GET", path=path, jwt=jwt, params=params,
        )
    if status_code != 200:
        return status_code, []
    data = (env or {}).get("data") or {}
    newest_first = data.get("messages", []) if isinstance(data, dict) else []
    total = data.get("total_count") if isinstance(data, dict) else None
    if isinstance(total, int) and total > len(newest_first):
        logger.warning(
            "Thread %s has %d messages after its summary; loading the newest %d",
            thread_id, total, len(newest_first),
        )
    history = list(reversed(newest_first))
    if after:
        ids = [str(m.get("id")) for m in history]
        if after in ids:
            history = history[ids.index(after) + 1:]
    return 200, history


async def persist_summary(
    thread_id: str,
    jwt: str,
    *,
    summary_text: str,
    up_to_message_id: str,
    summary_tokens: int,
    replaced_tokens: int | None = None,
    cost: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Write a new Summary row and update the Redis cache.

    `replaced_tokens` is what the summary takes out of the prompt (shown as
    "tokens freed" in the chat). `cost` carries what producing it cost —
    `trigger`, `provider`, `model_name`, `is_byo`, `prompt_tokens`,
    `completion_tokens`, `total_tokens` (all optional Summary fields, shown on
    the dashboard). An older Django ignores fields it doesn't know.

    Returns None on failure — the caller can still proceed with the
    summary in-memory for this turn.
    """
    payload: dict[str, Any] = {
        "summary_text": summary_text,
        "summary_tokens": summary_tokens,
        "up_to_message": up_to_message_id,
    }
    if replaced_tokens is not None:
        payload["replaced_tokens"] = replaced_tokens
    payload.update({k: v for k, v in (cost or {}).items() if v is not None})
    client = get_django_client()
    try:
        s, body = await client.request(
            method="POST",
            path=f"/api/autobot/threads/{thread_id}/summaries/",
            jwt=jwt,
            json_body=payload,
        )
    except DjangoUnavailable as e:
        logger.error("Summary persist failed (storage unreachable): %s", e)
        return None
    if s not in (200, 201):
        logger.error(
            "Summary persist failed: HTTP %d body=%s",
            s, (body or {}).get("message"),
        )
        return None
    summary = (body or {}).get("data") or {}
    try:
        cache = get_cache()
        await cache.set_thread_summary(
            thread_id, json.dumps(summary, default=str),
        )
    except Exception as e:
        logger.warning("Failed to update summary cache after persist: %s", e)
    return summary
