"""Chat router: streaming + non-streaming message endpoints.

Per-turn flow:
  1. Verify Clerk JWT (`Depends(require_auth)`).
  2. Persist the user message via Django — also the per-user
     authorization check: `_get_thread_or_404` rejects cross-user
     thread ids with a plain 404 and no data write.
  3. Fetch thread + history + settings in parallel.
  4. Resolve provider chain (BYO single-element or admin primary+fallbacks).
  5. Stream the LLM response, dispatching tools as the model emits them.
  6. Persist the assistant reply.

The per-thread `system_prompt_override` APPENDS to the base prompt;
losing the Autosage grounding would let the model hallucinate workflow
shapes and trigger semantics.
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
from dataclasses import dataclass, replace
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from auth import AuthContext, require_auth
from conversation.cache import get_cache
from conversation.compaction import compact_old_tool_calls
from conversation.persistence import DjangoUnavailable, get_django_client
from conversation.quota import get_admin_daily_limit
from conversation.summarizer import (
    count_message_tokens,
    count_tokens,
    get_model_context_window,
    load_latest_summary,
    persist_summary,
    precompact_tool_results,
    summarize_to_text,
)
from llm.client import (
    LLMError,
    LLMResolution,
    acomplete,
    astream_complete,
    friendly_llm_message,
    resolve_for_thread,
)
from llm.context import (
    INTENTS,
    MODE_ON,
    MODE_SHADOW,
    TIER_CHAT,
    ContextSelection,
    build_prompt,
    context_misses,
    dynamic_context_mode,
    enabled_narrowings,
    history_has_tool_traffic,
    intent_selection,
    intent_tools,
    narrow_selection,
    resolve_intent,
    select_context,
    workflow_node_kinds,
    write_call_node_kinds,
)
from llm.mentions import mention_kinds, parse_mentions, render_mentions
from llm.prompts import (
    get_mode_allowed_tools,
    get_panel_allowed_tools,
    get_system_prompt,
    intent_tools_note,
)
from llm.tools import ToolContext, dispatch_tool, get_tool_schemas
from settings import get_settings
from streaming.sse import (
    sse_done,
    sse_error,
    sse_stream_start,
    sse_token,
    sse_tool_call_start,
    sse_tool_result,
)
from streaming.stream_registry import get_stream_registry
from throttling import limiter

logger = logging.getLogger(__name__)
router = APIRouter()

# 20 turns × ~150 tokens ≈ 3k tokens — enough memory without bloating
# prompt cost. The summarizer takes over beyond this window.
_HISTORY_PAGE_SIZE = 20

_LLM_ROLES = {"user", "assistant", "system", "tool"}

_WRITE_TOOL_NAMES = {
    "create_script",
    "update_script",
    "create_workflow",
    "update_workflow",
    # Execution write tools (X10/X11/X12) — a real run mutates run history,
    # so invalidate the hot-context cache after a successful enqueue too.
    "run_workflow",
    "run_script",
    "rerun_workflow",
}

_CHAT_RATE_LIMIT = "30/minute"

# Display label for an empty `mode` in logs — the mode floor treats empty
# as research (see `get_mode_allowed_tools`), so log it as such.
_DEFAULT_MODE_LABEL = "research"


def _effective_allowed_tools(
    mode: str, panel: str
) -> frozenset[str] | set[str] | None:
    """Intersect the mode hard-floor with the panel floor.

    The effective allow-list is the INTERSECTION of two independent axes:
      • mode floor  — always present (no unrestricted mode); research /
        generation / execution gate read / write / run tools respectively.
      • panel floor — only for inline AI panels (ScriptEditor, etc.);
        `None` for main chat = no panel restriction.

    Returns a set to pass to `get_tool_schemas`/`dispatch_tool`. `None` is
    never returned — the mode axis always imposes at least the read floor,
    so a tool absent from the active mode can never be advertised or
    dispatched, even in main chat with no panel.
    """
    mode_floor = get_mode_allowed_tools(mode)
    panel_floor = get_panel_allowed_tools(panel)
    if panel_floor is None:
        return mode_floor
    return mode_floor & panel_floor


# Execution mode runs real workflows/scripts on the platform's compute, so
# it's gated to BYO users only — a user on the shared/default admin key
# (whose LLM turns are subsidized) cannot execute anything. They keep
# research + generation. The refusal is surfaced upfront (see the chat
# handlers); this predicate is the single source of truth for the rule.
def _execution_mode_blocked(mode: str, is_admin: bool) -> bool:
    """True when `mode` is execution but the user is NOT BYO.

    `is_admin` means the turn runs on the shared admin LLM key (not the
    user's own). Execution mode requires a personal key, so an admin-key
    turn requesting execution is blocked.
    """
    return (mode or "").strip().lower() == "execution" and is_admin


_EXECUTION_REQUIRES_BYO_MSG = (
    "Execution mode requires your own LLM key. Add one in Customize to "
    "run workflows and scripts, or switch to Research or Generation mode."
)


def _envelope(
    success: bool,
    message: str,
    *,
    data: Any = None,
    errors: Any = None,
    status_code: int = 200,
) -> JSONResponse:
    """Match Django's api_response envelope shape."""
    return JSONResponse(
        status_code=status_code,
        content={
            "success": success,
            "message": message,
            "data": data,
            "errors": errors,
        },
    )


async def _get_admin_daily_limit(user_sub: str, raw_jwt: str, settings) -> int:
    """Return the per-plan admin daily limit for a user (shared with Sage —
    see conversation/quota.py)."""
    return await get_admin_daily_limit(user_sub)


async def _read_message_body(request: Request) -> dict[str, Any]:
    """Validate the inbound JSON body; raise 400 on shape errors."""
    body = await request.body()
    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Request body is required.",
        )
    try:
        parsed = _json.loads(body)
    except _json.JSONDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid JSON body: {e.msg}",
        ) from e
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="JSON body must be an object.",
        )
    content = parsed.get("content")
    if not isinstance(content, str) or not content.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`content` is required and must be a non-empty string.",
        )
    return parsed


def _with_summary(system_prompt: str, summary_text: str) -> str:
    """Append the rolling conversation summary to a system prompt."""
    if not summary_text:
        return system_prompt
    return (
        f"{system_prompt}\n\n## Earlier conversation summary\n\n"
        f"{summary_text}\n\n"
        "Use the summary above as context for the messages that follow. "
        "Reference any ids or names from the summary exactly as written."
    )


# ── Per-turn token accounting (dynamic context, Phase 0) ────────────────────

@dataclass(frozen=True)
class _PromptBreakdown:
    """Where one LLM round's prompt tokens go (tiktoken estimate, round 1)."""
    system_tokens: int
    tool_tokens: int
    history_tokens: int


@dataclass(frozen=True)
class _ContextPlan:
    """Dynamic context for one turn: the router's pick and what is sent.

    `router_tokens` is what the router's pick alone would send (system +
    tools, round 1): the shadow figure, and in "on" mode what enabling every
    narrowing would cost. `selection` is the narrowed pick actually sent, or
    None when the turn gets the full prompt (shadow mode, or no enabled
    narrowing applies) — then `sent_tokens == full_tokens`.
    """
    switch: str
    router: ContextSelection
    router_tokens: int
    full_tokens: int
    sent_tokens: int
    selection: ContextSelection | None = None
    system_prompt: str = ""
    advertise_tools: bool = True
    # Intent tool list (`intent_tools`): the router's pick (logged in shadow
    # too) and what is actually advertised. None = every allowed tool.
    router_tools: frozenset[str] | None = None
    tools: frozenset[str] | None = None
    # Appended to the full prompt when only the tool list is narrowed
    # (`selection` is None); already inside `system_prompt` otherwise.
    tools_note: str = ""
    allowed_count: int = 0


def _tools_label(tools: frozenset[str] | None, total: int) -> str:
    return "all" if tools is None else f"{len(tools)}/{total}"


# Returned in place of a write tool's result when the turn started on a
# narrowed prompt that left out that tool's instructions. Nothing ran; the
# next round has the full prompt, so the model re-sends a checked call.
_HELD_BACK_RESULT: dict[str, str] = {
    "error": (
        "Not run: this turn started with a shortened system prompt or tool "
        "list that didn't include this step. The full instructions and "
        "tools are loaded now — check the call against them and send it "
        "again."
    ),
}


# Tool-schema token counts, keyed by the advertised name set. The registry is
# fixed at import, so a set always serialises the same.
_TOOL_SCHEMA_TOKENS: dict[frozenset[str], int] = {}


def _tool_schema_tokens(
    allowed: frozenset[str] | set[str] | None,
    schemas: list[dict[str, Any]],
) -> int:
    key = frozenset(allowed or ())
    cached = _TOOL_SCHEMA_TOKENS.get(key)
    if cached is None:
        cached = count_tokens(_json.dumps(schemas)) if schemas else 0
        _TOOL_SCHEMA_TOKENS[key] = cached
    return cached


def _prompt_breakdown(
    llm_messages: list[dict[str, Any]], tool_tokens: int,
) -> _PromptBreakdown:
    system = (llm_messages[0].get("content") or "") if llm_messages else ""
    return _PromptBreakdown(
        system_tokens=count_tokens(system),
        tool_tokens=tool_tokens,
        history_tokens=count_message_tokens(llm_messages[1:]),
    )


def _plan_context(
    content: str,
    *,
    mode: str,
    panel: str,
    history: list[dict[str, Any]],
    customizations: str,
    summary_text: str,
    full_system_tokens: int,
    tool_tokens: int,
    intent: str = "",
    allowed_tools: frozenset[str] | set[str] | None = None,
    mention_kinds: tuple[str, ...] = (),
) -> _ContextPlan | None:
    """Pick this turn's prompt sections (`None` = switch off or failure).

    `intent` is the resolved composer intent ("" = none). It's honoured
    only while the switch is on — "off" stays the kill switch — and it
    skips the narrowing rollout list. With an intent the advertised tool
    list shrinks too (`intent_tools`; `allowed_tools` is the turn's
    mode∩panel floor, which still gates dispatch).

    Any failure is logged and the turn gets the full prompt, exactly as with
    the switch off — the router can make a turn cheaper, never break it.
    """
    switch = dynamic_context_mode()
    if switch not in (MODE_SHADOW, MODE_ON):
        return None
    try:
        router = select_context(
            content, mode=mode, panel=panel, history=history, intent=intent,
            mention_kinds=mention_kinds,
        )
        # A small-talk turn normally gets no tools, but keeps them when the
        # history it carries holds tool calls (see history_has_tool_traffic).
        keep_tools = history_has_tool_traffic(history)

        tools: frozenset[str] | None = None
        if router.intent:
            tools = intent_tools(
                router.intent, content, allowed=allowed_tools, panel=panel,
                history=history,
            )
        tool_cost = tool_tokens
        note = ""
        if tools is not None:
            tool_cost = _tool_schema_tokens(
                tools, get_tool_schemas(allowed_names=tools),
            )
            note = intent_tools_note(INTENTS[router.intent].label)

        def _compose(selection: ContextSelection) -> tuple[str, bool, int]:
            prompt = _with_summary(
                build_prompt(
                    selection, mode=mode, panel=panel,
                    user_customizations=customizations,
                ),
                summary_text,
            ) + note
            with_tools = selection.advertises_tools or keep_tools
            cost = count_tokens(prompt) + (tool_cost if with_tools else 0)
            return prompt, with_tools, cost

        _, _, router_tokens = _compose(router)
        full_tokens = full_system_tokens + tool_tokens
        plan = _ContextPlan(
            switch=switch,
            router=router,
            router_tokens=router_tokens,
            full_tokens=full_tokens,
            sent_tokens=full_tokens,
            router_tools=tools,
            allowed_count=len(allowed_tools or ()),
        )
        if switch != MODE_ON:
            return plan
        if router.intent:
            chosen = intent_selection(router, mode=mode, panel=panel)
        else:
            chosen = narrow_selection(
                router, enabled=enabled_narrowings(), mode=mode, panel=panel,
            )
        if chosen is None:
            if tools is None:
                return plan
            # Every section is needed, but the tool list still shrinks.
            return replace(
                plan,
                tools=tools,
                tools_note=note,
                sent_tokens=(
                    full_system_tokens + count_tokens(note) + tool_cost
                ),
            )
        prompt, with_tools, sent_tokens = _compose(chosen)
        return replace(
            plan,
            selection=chosen,
            system_prompt=prompt,
            advertise_tools=with_tools,
            sent_tokens=sent_tokens,
            tools=tools,
        )
    except Exception:
        logger.exception("Dynamic-context selection failed; sending full prompt")
        return None


def _escalation_misses(
    plan: _ContextPlan | None,
    tool_names: list[str],
    node_kinds: frozenset[str] = frozenset(),
    allowed_tools: frozenset[str] | set[str] | None = None,
) -> tuple[str, ...]:
    """Why a narrowed turn must switch to the full prompt (empty = it needn't).

    `node_kinds`: email / decision nodes in a workflow the model is writing
    (or has just read) — their guides may have been left out. A call to an
    allowed tool the intent's shorter list didn't include (`unlisted:<name>`)
    counts too: the model planned it without that tool's schema.
    """
    if plan is None:
        return ()
    misses: list[str] = []
    if plan.selection is not None and (tool_names or node_kinds):
        misses.extend(
            context_misses(plan.selection, tool_names, node_kinds=node_kinds)
        )
    if plan.tools is not None:
        misses.extend(
            f"unlisted:{name}"
            for name in sorted({
                n for n in tool_names
                if n and n not in plan.tools
                and (allowed_tools is None or n in allowed_tools)
            })
        )
    return tuple(misses)


def _log_turn_end(
    *,
    thread_id: str,
    rounds: int,
    tools_called: list[str],
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    provider: str,
    model: str,
    mode: str,
    panel: str,
    breakdown: _PromptBreakdown,
    plan: _ContextPlan | None,
    escalated: tuple[str, ...] = (),
    forced_final: bool = False,
    node_kinds: frozenset[str] = frozenset(),
    calls: list[tuple[int, int]] | tuple[tuple[int, int], ...] = (),
    results: list[tuple[str, int]] | tuple[tuple[str, int], ...] = (),
) -> None:
    """Grep-friendly per-turn cost lines: TURN_TOKENS (+ CTX_SHADOW / CTX).

    `prompt`/`completion` are the provider's totals over every model call of
    the turn; `calls=` splits them per call (prompt/completion, provider
    counts) — each call re-sends everything before it, so a large tool
    result shows up as the jump between two calls. `results=` is each tool
    result's own size (tiktoken estimate). The `*_est` breakdown is the
    tiktoken estimate of what call 1 SENT (the full prompt from the call
    after an escalation).
    """
    called = ",".join(tools_called) or "-"
    per_call = ",".join(f"{p}/{c}" for p, c in calls) or "-"
    per_result = ",".join(f"{n}:{t}" for n, t in results) or "-"
    logger.info(
        "TURN_TOKENS thread=%s rounds=%d tool_calls=%d "
        "prompt=%d completion=%d total=%d provider=%s model=%s "
        "mode=%s panel=%s system_est=%d tools_est=%d history_est=%d "
        "called=%s calls=%s results=%s%s",
        thread_id, rounds, len(tools_called),
        prompt_tokens, completion_tokens, total_tokens, provider, model,
        mode or _DEFAULT_MODE_LABEL, panel or "-",
        breakdown.system_tokens, breakdown.tool_tokens,
        breakdown.history_tokens, called, per_call, per_result,
        " (forced_final)" if forced_final else "",
    )
    if plan is None:
        return
    full = plan.full_tokens
    # Misses against the router's own pick: what enabling every narrowing
    # would have got wrong — the evidence for switching the next one on.
    router_misses = context_misses(
        plan.router, tools_called, node_kinds=node_kinds,
    )
    modules = ",".join(plan.router.modules) or "-"
    if plan.switch == MODE_SHADOW:
        saved = full - plan.router_tokens
        logger.info(
            "CTX_SHADOW thread=%s tier=%s intent=%s full=%d would_send=%d "
            "saved=%d saved_pct=%d tools=%s modules=%s sections=%s "
            "signals=%s misses=%s",
            thread_id, plan.router.tier, plan.router.intent or "-", full,
            plan.router_tokens, saved,
            round(100 * saved / full) if full else 0,
            _tools_label(plan.router_tools, plan.allowed_count),
            modules,
            ",".join(plan.router.sections) or "-",
            ",".join(plan.router.signals) or "-",
            ",".join(router_misses) or "none",
        )
        return
    if plan.selection is None:
        prompt_kind = "full"
    elif plan.selection.tier == TIER_CHAT:
        prompt_kind = "chat"
    else:
        prompt_kind = "narrowed"
    saved = full - plan.sent_tokens
    logger.info(
        "CTX thread=%s prompt=%s intent=%s full=%d sent=%d saved=%d "
        "saved_pct=%d tools=%s router_tier=%s router_would_send=%d "
        "modules=%s sections=%s signals=%s router_misses=%s escalated=%s",
        thread_id, prompt_kind, plan.router.intent or "-", full,
        plan.sent_tokens, saved,
        round(100 * saved / full) if full else 0,
        _tools_label(plan.tools, plan.allowed_count),
        plan.router.tier, plan.router_tokens, modules,
        ",".join(plan.selection.sections) if plan.selection else "all",
        ",".join(plan.router.signals) or "-",
        ",".join(router_misses) or "none",
        ",".join(escalated) or "no",
    )


def _compact_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """In-context history shaping shared by both chat paths.

    Digest oversized tool results, then outline old write-tool arguments.
    `history` must be chronological. Neither step changes what's stored.
    """
    history = precompact_tool_results(history)
    return compact_old_tool_calls(
        history, get_settings().AUTOBOT_FULL_TOOL_TURNS,
    )


def _build_llm_messages(
    thread: dict[str, Any],
    history: list[dict[str, Any]],
    new_user_content: str,
    *,
    summary_text: str = "",
    mode: str = "",
    panel: str = "",
    new_user_mentions: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Assemble the messages list passed to litellm.

    Order: [system, ...history (chronological), new user].

    User messages carry their "@" mentions as a block after the text
    (`render_mentions`) — stored content stays what the user typed.

    Tool-call reconstruction: assistant turns may have empty `content`
    but carry `tool_calls`; tool turns carry `tool_call_id`. Both fields
    MUST be forwarded or LiteLLM's Gemini transformer (and OpenAI's tool-
    protocol validator) aborts with "Missing corresponding tool call for
    tool response message".

    When `summary_text` is non-empty, it's appended to the system prompt
    under `## Earlier conversation summary` rather than added as a
    separate `role: system` entry — avoids provider-specific weirdness
    around multi-system messages.
    """
    system_prompt = _with_summary(
        get_system_prompt(
            user_customizations=thread.get("system_prompt_override") or "",
            mode=mode,
            panel=panel,
        ),
        summary_text,
    )

    out: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
    ]
    # Tool_call ids announced by assistants but not yet consumed by a
    # tool-result. Used to drop orphan `role: "tool"` entries.
    pending_tool_call_ids: set[str] = set()

    # Trim leading orphan messages — the recent-N fetch can land its cut
    # mid-turn. Gemini enforces "function call turn comes immediately
    # after a user turn or after a function response turn"; we walk
    # forward to the first user message and drop everything before it.
    first_user_idx: int | None = None
    for i, m in enumerate(history):
        if m.get("role") == "user":
            first_user_idx = i
            break
    if first_user_idx is None:
        if history:
            logger.warning(
                "History window contained no user turn — dropping all %d "
                "fetched messages and proceeding with new turn only",
                len(history),
            )
        history = []
    elif first_user_idx > 0:
        logger.info(
            "Trimming %d leading orphan messages (history started mid-turn)",
            first_user_idx,
        )
        history = history[first_user_idx:]

    # Raw text of the last message appended, when it's a user message.
    last_user_raw: str | None = None
    for m in history:
        role = m.get("role")
        if role not in _LLM_ROLES:
            continue
        content = m.get("content") or ""

        if role == "assistant":
            raw_tool_calls = m.get("tool_calls")
            tool_calls = (
                raw_tool_calls if isinstance(raw_tool_calls, list) else []
            )
            # Drop empty assistant turns (no text, no tool_calls).
            if not content and not tool_calls:
                continue
            entry: dict[str, Any] = {"role": "assistant", "content": content}
            if tool_calls:
                entry["tool_calls"] = tool_calls
                for tc in tool_calls:
                    if isinstance(tc, dict) and tc.get("id"):
                        pending_tool_call_ids.add(tc["id"])
            out.append(entry)

        elif role == "tool":
            tool_call_id = m.get("tool_call_id") or ""
            if not tool_call_id or tool_call_id not in pending_tool_call_ids:
                # Orphan tool message — no preceding assistant tool_call.
                # Including it would 400 the next LLM call.
                logger.warning(
                    "Skipping orphan tool message (tool_call_id=%r)",
                    tool_call_id,
                )
                continue
            pending_tool_call_ids.discard(tool_call_id)
            out.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": content,
            })

        else:  # user / system
            if content:
                last_user_raw = content if role == "user" else None
                if role == "user":
                    content = render_mentions(
                        content, parse_mentions(m.get("mentions")),
                    )
                out.append({"role": role, "content": content})
                continue
        last_user_raw = None

    # If history already ends with the new user turn (because we listed
    # AFTER persisting the user message), don't duplicate it. Compare the
    # raw text — the stored copy's mentions block came from the same picks.
    if not (
        out
        and out[-1].get("role") == "user"
        and last_user_raw == new_user_content
    ):
        out.append({
            "role": "user",
            "content": render_mentions(
                new_user_content, new_user_mentions or [],
            ),
        })
    return out


@router.post("/threads/{thread_id}/messages/")
async def post_message(
    thread_id: str,
    request: Request,
    auth: AuthContext = Depends(require_auth),
):
    """Non-streaming chat turn.

    Request body: `{"content": str, "content_type"?: str, "client_id"?: str}`
    Response: Django envelope wrapping the persisted assistant Message.
    """
    body = await _read_message_body(request)
    content: str = body["content"]
    content_type: str = body.get("content_type") or "text/plain"
    client_id: str | None = body.get("client_id")
    mode: str = body.get("mode") or ""
    panel: str = body.get("panel") or ""

    client = get_django_client()

    # Persisting first doubles as the per-user auth check (Django returns
    # 404 on cross-user thread ids) and means the user's input survives
    # an LLM failure. Idempotent on `client_id`.
    user_payload: dict[str, Any] = {
        "role": "user",
        "content": content,
        "content_type": content_type,
    }
    if client_id:
        user_payload["client_id"] = client_id
    try:
        s, user_env = await client.request(
            method="POST",
            path=f"/api/autobot/threads/{thread_id}/messages/",
            jwt=auth.raw_jwt,
            json_body=user_payload,
        )
    except DjangoUnavailable as e:
        logger.error("Storage unreachable during user-message persist: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage service temporarily unavailable.",
        ) from e
    if s not in (200, 201):
        return JSONResponse(content=user_env, status_code=s)

    # Parallel fetch — auth already passed above, so a non-200 here means
    # a between-call deletion.
    try:
        (thread_status, thread_env), (hist_status, hist_env), (settings_status, settings_env) = await asyncio.gather(
            client.request(
                method="GET",
                path=f"/api/autobot/threads/{thread_id}/",
                jwt=auth.raw_jwt,
            ),
            client.request(
                method="GET",
                path=f"/api/autobot/threads/{thread_id}/messages/",
                jwt=auth.raw_jwt,
                # Newest N, reversed below — the default ascending order
                # returned the thread's OLDEST messages once it passed N.
                params={
                    "page": "1",
                    "page_size": str(_HISTORY_PAGE_SIZE),
                    "ordering": "-created_at",
                },
            ),
            client.request(
                method="GET",
                path="/api/autobot/settings/",
                jwt=auth.raw_jwt,
            ),
        )
    except DjangoUnavailable as e:
        logger.error("Storage unreachable during thread+history+settings fetch: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage service temporarily unavailable.",
        ) from e
    if thread_status != 200:
        return JSONResponse(content=thread_env, status_code=thread_status)
    if hist_status != 200:
        return JSONResponse(content=hist_env, status_code=hist_status)

    thread = (thread_env or {}).get("data") or {}
    history_data = (hist_env or {}).get("data") or {}
    history_list = list(reversed(
        history_data.get("messages", [])
        if isinstance(history_data, dict) else []
    ))
    user_settings = (
        (settings_env or {}).get("data") or {}
        if settings_status == 200 else {}
    )

    # Non-streaming path skips fallback — single attempt is fine here.
    try:
        resolutions = await resolve_for_thread(
            jwt=auth.raw_jwt,
            thread=thread,
            user_settings=user_settings,
        )
    except LLMError as e:
        logger.error("LLM resolution failed: %s", e)
        return _envelope(
            success=False,
            message="LLM provider is not configured.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    if not resolutions:
        return _envelope(
            success=False,
            message="LLM provider is not configured.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    resolution = resolutions[0]

    # Execution mode is BYO-only — shared-key users can't run real compute.
    if _execution_mode_blocked(mode, resolution.is_admin):
        logger.info(
            "Execution mode refused (shared key): user_sub=%s",
            auth.user_sub,
        )
        return _envelope(
            success=False,
            message=_EXECUTION_REQUIRES_BYO_MSG,
            status_code=status.HTTP_403_FORBIDDEN,
        )

    # Same history shaping as the streaming path (minus summarization).
    history_list = _compact_history(history_list)
    llm_messages = _build_llm_messages(
        thread, history_list, content, mode=mode, panel=panel,
    )
    try:
        result = await acomplete(llm_messages, resolution)
    except LLMError as e:
        logger.error(
            "LLM call failed (provider=%s, model=%s, kind=%s): %s",
            resolution.provider, resolution.model_name, e.kind, e,
        )
        # User msg already persisted; 502 lets the client retry without
        # re-sending. Never surface the raw provider error — it can
        # leak api keys, model ids, stack fragments.
        return _envelope(
            success=False,
            message=friendly_llm_message(e.kind),
            status_code=status.HTTP_502_BAD_GATEWAY,
        )

    assistant_payload: dict[str, Any] = {
        "role": "assistant",
        "content": result["content"],
        "content_type": "text/markdown",
        "provider": result["provider"],
        "model_name": result["model_name"],
        "prompt_tokens": result["prompt_tokens"],
        "completion_tokens": result["completion_tokens"],
        "total_tokens": result["total_tokens"],
        "is_byo": not resolution.is_admin,
    }
    try:
        s, assistant_env = await client.request(
            method="POST",
            path=f"/api/autobot/threads/{thread_id}/messages/",
            jwt=auth.raw_jwt,
            json_body=assistant_payload,
        )
    except DjangoUnavailable as e:
        logger.error("Storage unreachable during assistant-message persist: %s", e)
        # Client should retry the whole turn; client_id idempotency on
        # the user message prevents double-recording.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage service temporarily unavailable.",
        ) from e

    return JSONResponse(content=assistant_env, status_code=s)


@router.post("/threads/{thread_id}/messages/stream/")
@limiter.limit(_CHAT_RATE_LIMIT)
async def post_message_stream(
    thread_id: str,
    request: Request,
    auth: AuthContext = Depends(require_auth),
):
    """Streaming chat turn via Server-Sent Events.

    Event sequence:
      • One `stream_start` frame with the `stream_id` for /token-refresh/.
      • Zero or more `token` frames.
      • Optional interleaved `tool_call_start` / `tool_result` frames.
      • Exactly one terminal `done` or `error` frame.

    User-message POST happens BEFORE streaming so 4xx (unknown thread,
    expired JWT, validation) surfaces as a normal HTTP error. After
    StreamingResponse returns, the status is committed to 200 and
    failures can only be reported as `event: error` frames.

    Token refresh: every Django call inside the generator reads
    `auth_handle.raw_jwt`, not `auth.raw_jwt`. The handle is mutable —
    `/token-refresh/` swaps in a fresh AuthContext mid-stream.
    """
    body = await _read_message_body(request)
    content: str = body["content"]
    content_type: str = body.get("content_type") or "text/plain"
    client_id: str | None = body.get("client_id")
    mode: str = body.get("mode") or ""
    panel: str = body.get("panel") or ""
    # Composer intent ("/" menu). Untrusted: kept only if it's a known
    # intent whose tool this mode/panel can call; it only shapes the
    # prompt, never tool access.
    intent = resolve_intent(
        body.get("intent"), _effective_allowed_tools(mode, panel),
    )
    # "@" mentions: untrusted hints (ids + names of the user's own
    # resources). Shape-checked; tool calls stay user-scoped in Django.
    mentions = parse_mentions(body.get("mentions"))

    client = get_django_client()

    # Done OUTSIDE the streaming generator so failures surface as normal
    # HTTP errors. Also acts as the per-user auth check.
    user_payload: dict[str, Any] = {
        "role": "user",
        "content": content,
        "content_type": content_type,
    }
    if client_id:
        user_payload["client_id"] = client_id
    if intent:
        user_payload["intent"] = intent
    if mentions:
        user_payload["mentions"] = mentions
    try:
        s, user_env = await client.request(
            method="POST",
            path=f"/api/autobot/threads/{thread_id}/messages/",
            jwt=auth.raw_jwt,
            json_body=user_payload,
        )
    except DjangoUnavailable as e:
        logger.error(
            "Storage unreachable during streaming user-message persist: %s", e,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage service temporarily unavailable.",
        ) from e
    if s not in (200, 201):
        return JSONResponse(content=user_env, status_code=s)

    # Register stream before the generator so the first frame has its id.
    registry = get_stream_registry()
    stream_id, auth_handle = await registry.register(auth)

    async def event_stream():
        # First frame always — gives the client the stream_id it needs
        # to call /token-refresh/ if the JWT expires.
        yield sse_stream_start(stream_id, thread_id)

        # History uses `ordering=-created_at`; we reverse to chronological.
        try:
            (ts, te), (hs, he), (us, ue) = await asyncio.gather(
                client.request(
                    method="GET",
                    path=f"/api/autobot/threads/{thread_id}/",
                    jwt=auth_handle.raw_jwt,
                ),
                client.request(
                    method="GET",
                    path=f"/api/autobot/threads/{thread_id}/messages/",
                    jwt=auth_handle.raw_jwt,
                    params={
                        "page": "1",
                        "page_size": str(_HISTORY_PAGE_SIZE),
                        "ordering": "-created_at",
                    },
                ),
                client.request(
                    method="GET",
                    path="/api/autobot/settings/",
                    jwt=auth_handle.raw_jwt,
                ),
            )
        except DjangoUnavailable as e:
            logger.error(
                "Storage unreachable during streaming thread+history+settings: %s",
                e,
            )
            yield sse_error(
                "Storage service temporarily unavailable.",
                code="storage_unavailable",
            )
            return
        if ts != 200:
            yield sse_error(
                "Failed to load thread.", code=f"thread_status_{ts}",
            )
            return
        if hs != 200:
            yield sse_error(
                "Failed to load message history.", code=f"history_status_{hs}",
            )
            return
        thread = (te or {}).get("data") or {}
        history_data = (he or {}).get("data") or {}
        history_list_raw = (
            history_data.get("messages", [])
            if isinstance(history_data, dict) else []
        )
        history_list = list(reversed(history_list_raw))
        user_settings = (ue or {}).get("data") or {} if us == 200 else {}

        # Returns [byo] for BYO or [primary, ...fallbacks] for admin.
        try:
            resolutions = await resolve_for_thread(
                jwt=auth_handle.raw_jwt,
                thread=thread,
                user_settings=user_settings,
            )
        except LLMError as e:
            logger.error("LLM resolution failed during stream: %s", e)
            yield sse_error(
                "LLM provider is not configured.", code="llm_unconfigured",
            )
            return
        if not resolutions:
            yield sse_error(
                "No LLM provider is configured. Set an admin key in "
                "autobot.env or add a personal LLM key in Customize.",
                code="llm_unconfigured",
            )
            return
        # Primary drives context-window math and summarization; fallback
        # candidates have comparable budgets at the 60% trigger level.
        resolution = resolutions[0]

        # Execution mode is BYO-only — shared-key users can't run real
        # compute. Refuse upfront before any LLM call / quota tick.
        if _execution_mode_blocked(mode, resolution.is_admin):
            logger.info(
                "Execution mode refused (shared key): user_sub=%s",
                auth_handle.user_sub,
            )
            yield sse_error(
                _EXECUTION_REQUIRES_BYO_MSG,
                code="execution_requires_byo",
            )
            return

        # Per-user daily quota — admin only. BYO turns don't count.
        # Ticks once per chat turn regardless of tool-call rounds.
        settings = get_settings()
        if resolution.is_admin:
            daily_limit = await _get_admin_daily_limit(auth_handle.user_sub, auth_handle.raw_jwt, settings)
            if daily_limit > 0:
                allowed, count = await get_cache().incr_admin_quota_for_today(
                    auth_handle.user_sub,
                    daily_limit,
                )
                if not allowed:
                    yield sse_error(
                        f"You've used your daily allocation of "
                        f"{daily_limit} free LLM "
                        "calls. Add a personal LLM key in Customize to continue.",
                        code="admin_quota_exhausted",
                    )
                    return
                logger.info(
                    "Admin quota tick: user_sub=%s count=%d/%d",
                    auth_handle.user_sub, count, daily_limit,
                )

        # Context-window management: load summary → drop messages it
        # covers → precompact tool results → outline old write-tool
        # arguments → maybe summarize older portion if still over budget.
        existing_summary = await load_latest_summary(thread_id, auth_handle.raw_jwt)
        existing_summary_text = (
            (existing_summary or {}).get("summary_text") or ""
        )
        if existing_summary:
            up_to_id = existing_summary.get("up_to_message")
            if up_to_id:
                # `up_to_message` is inclusive — keep rows strictly newer.
                kept: list[dict[str, Any]] = []
                seen_cutoff = False
                for m in history_list:
                    if not seen_cutoff:
                        if m.get("id") == up_to_id:
                            seen_cutoff = True
                        continue
                    kept.append(m)
                # If the cutoff was paginated off, keep what we fetched.
                if seen_cutoff:
                    history_list = kept

        history_list = _compact_history(history_list)

        # Build a tentative messages list to measure tokens.
        tentative = _build_llm_messages(
            thread, history_list, content,
            summary_text=existing_summary_text,
            mode=mode,
            panel=panel,
        )
        context_window = get_model_context_window(
            resolution.model_name, resolution.provider,
        )
        target_tokens = int(
            context_window * settings.AUTOBOT_CONTEXT_TARGET_RATIO,
        )
        current_tokens = count_message_tokens(tentative)

        # Summarize when over budget AND we have more than KEEP_LAST_N
        # messages (so there's something older to compress).
        keep_n = settings.AUTOBOT_KEEP_LAST_N
        if current_tokens > target_tokens and len(history_list) > keep_n:
            to_summarize = history_list[:-keep_n]
            recent = history_list[-keep_n:]
            up_to_msg_id = (to_summarize[-1] or {}).get("id")
            try:
                summary_result = await summarize_to_text(
                    to_summarize, resolution,
                    existing_summary=existing_summary_text,
                )
            except LLMError as e:
                # Soft-fail — tiktoken estimates are approximate, the
                # provider may still accept the un-summarized context.
                logger.warning(
                    "Summarization LLM call failed; proceeding without: %s",
                    e,
                )
            else:
                new_summary_text = summary_result.text
                # Persistence failures are non-fatal — we use the new
                # summary in-memory for THIS turn either way.
                if up_to_msg_id:
                    summary_tokens = count_message_tokens(
                        [{"role": "system", "content": new_summary_text}],
                    )
                    await persist_summary(
                        thread_id, auth_handle.raw_jwt,
                        summary_text=new_summary_text,
                        up_to_message_id=up_to_msg_id,
                        summary_tokens=summary_tokens,
                    )
                # The summarizer call's own cost isn't persisted anywhere yet
                # (Phase 3 adds it to the Summary row) — log it so it's at
                # least visible.
                logger.info(
                    "SUMMARY thread=%s messages=%d context_est=%d "
                    "target=%d window=%d summary_est=%d prompt=%d "
                    "completion=%d total=%d provider=%s model=%s byo=%s",
                    thread_id, len(to_summarize), current_tokens,
                    target_tokens, context_window,
                    count_tokens(new_summary_text),
                    summary_result.prompt_tokens,
                    summary_result.completion_tokens,
                    summary_result.total_tokens,
                    summary_result.provider, summary_result.model_name,
                    not resolution.is_admin,
                )
                existing_summary_text = new_summary_text
                history_list = recent

        # Tool-call loop. Each iteration streams one LLM call; on
        # tool_calls, dispatch + append results + loop. Exits on a
        # normal text reply or when the round cap is hit.
        llm_messages = _build_llm_messages(
            thread, history_list, content,
            summary_text=existing_summary_text,
            mode=mode,
            panel=panel,
            new_user_mentions=mentions,
        )
        allowed_tools = _effective_allowed_tools(mode, panel)
        tool_schemas = get_tool_schemas(
            allowed_names=allowed_tools,
        )
        logger.info(
            "mode=%s panel=%s: advertising %d tool(s)",
            mode or _DEFAULT_MODE_LABEL, panel or "-", len(tool_schemas),
        )
        tool_tokens = _tool_schema_tokens(allowed_tools, tool_schemas)
        full_system_prompt = llm_messages[0]["content"]
        plan = _plan_context(
            content,
            mode=mode,
            panel=panel,
            history=history_list,
            customizations=thread.get("system_prompt_override") or "",
            summary_text=existing_summary_text,
            full_system_tokens=count_tokens(full_system_prompt),
            tool_tokens=tool_tokens,
            intent=intent,
            allowed_tools=allowed_tools,
            mention_kinds=mention_kinds(mentions),
        )
        # Dynamic context ("on"): send the narrowed prompt. Tool ACCESS is
        # untouched — `allowed_tools` still gates dispatch — only the prompt
        # text and the ADVERTISED list (small talk: none; an intent: the
        # read tools + what it needs) shrink.
        sent_tool_schemas: list[dict[str, Any]] | None = tool_schemas
        sent_tool_tokens = tool_tokens
        if plan is not None and plan.selection is not None:
            llm_messages[0] = {"role": "system", "content": plan.system_prompt}
            if not plan.advertise_tools:
                sent_tool_schemas = None
        elif plan is not None and plan.tools_note:
            llm_messages[0] = {
                "role": "system",
                "content": full_system_prompt + plan.tools_note,
            }
        if plan is not None and plan.tools is not None and sent_tool_schemas:
            sent_tool_schemas = get_tool_schemas(allowed_names=plan.tools)
            sent_tool_tokens = _tool_schema_tokens(plan.tools, sent_tool_schemas)
        breakdown = _prompt_breakdown(
            llm_messages, sent_tool_tokens if sent_tool_schemas else 0,
        )
        # Set when the model reaches for something the narrowed prompt left
        # out; from then on the turn runs on the full prompt.
        escalated: tuple[str, ...] = ()
        # Email / decision nodes the model wrote or read this turn (logged
        # as router_misses evidence; drives escalation).
        turn_node_kinds: frozenset[str] = frozenset()
        max_rounds = settings.AUTOBOT_MAX_TOOL_ROUNDS

        # Round 1 tries the candidate chain; rounds 2+ stay pinned to
        # the winner. Mid-loop swaps break tool_call id memory because
        # providers serialize them differently.
        selected_resolution: LLMResolution | None = None

        # Logged as TURN_TOKENS at exit — grep-friendly per-turn cost.
        turn_prompt_tokens = 0
        turn_completion_tokens = 0
        turn_total_tokens = 0
        turn_tools_called: list[str] = []
        # Per model call (provider prompt/completion) and per tool result
        # (tiktoken estimate) — the TURN_TOKENS breakdown.
        turn_calls: list[tuple[int, int]] = []
        turn_results: list[tuple[str, int]] = []
        turn_provider = ""
        turn_model = ""

        for round_num in range(1, max_rounds + 1):
            accumulated = ""
            final_payload: dict[str, Any] | None = None

            # Round 1: full candidate chain. Round 2+: pinned winner.
            if round_num == 1 and selected_resolution is None:
                candidates = resolutions
            else:
                candidates = [selected_resolution or resolution]

            stream_succeeded = False
            # Tracked for the "all exhausted" branch to surface a message
            # reflecting why everything failed.
            last_err_kind = "unknown"
            for cand_idx, cand in enumerate(candidates):
                attempt_yielded_token = False
                attempt_accumulated = ""
                attempt_final: dict[str, Any] | None = None
                try:
                    async for kind, payload in astream_complete(
                        llm_messages, cand, tools=sent_tool_schemas,
                    ):
                        if kind == "token":
                            attempt_accumulated += payload
                            attempt_yielded_token = True
                            yield sse_token(payload)
                        elif kind == "done":
                            attempt_final = payload
                except LLMError as e:
                    last_err_kind = e.kind or "unknown"
                    # Salvage when the stream errored AFTER content
                    # reached the client. Triggered by litellm 1.55.x's
                    # parser crashing on Groq's final usage-only chunk
                    # (`choices: []` is valid but the parser indexes
                    # `choices[0]` unguarded). Token counts are zeroed.
                    if (
                        attempt_yielded_token
                        and attempt_accumulated
                        and attempt_final is None
                    ):
                        logger.warning(
                            "LLM stream errored after content was "
                            "delivered (provider=%s model=%s err=%s) — "
                            "salvaging accumulated reply",
                            cand.provider, cand.model_name, e,
                        )
                        attempt_final = {
                            "content": attempt_accumulated,
                            "tool_calls": [],
                            "provider": cand.provider,
                            "model_name": cand.model_name,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "total_tokens": 0,
                        }
                    else:
                        # Try the next fallback only if no tokens have
                        # been streamed yet — otherwise we'd interleave
                        # two providers' deltas.
                        has_more = cand_idx < len(candidates) - 1
                        if (
                            e.retryable
                            and not attempt_yielded_token
                            and has_more
                        ):
                            logger.warning(
                                "Admin provider %s/%s failed (retryable): "
                                "%s — trying fallback",
                                cand.provider, cand.model_name, e,
                            )
                            continue
                        logger.error(
                            "LLM stream failed (round=%d, provider=%s, "
                            "model=%s, kind=%s): %s",
                            round_num, cand.provider, cand.model_name,
                            e.kind, e,
                        )
                        yield sse_error(
                            friendly_llm_message(e.kind),
                            code=f"llm_{e.kind}",
                        )
                        return

                # Pin subsequent rounds to the winner.
                accumulated = attempt_accumulated
                final_payload = attempt_final
                selected_resolution = cand
                stream_succeeded = True
                if cand_idx > 0:
                    logger.info(
                        "Recovered via fallback after %d retries: "
                        "provider=%s model=%s",
                        cand_idx, cand.provider, cand.model_name,
                    )
                break

            if not stream_succeeded:
                # Reached when the candidate loop's `continue` path ran
                # out of fallbacks. Surface the "all exhausted" framing.
                logger.error(
                    "All Default LLM candidates exhausted (last_kind=%s) "
                    "after round=%d",
                    last_err_kind, round_num,
                )
                yield sse_error(
                    friendly_llm_message(last_err_kind, all_exhausted=True),
                    code=f"llm_{last_err_kind}_exhausted",
                )
                return

            # Defensive backstop — generator should always yield "done".
            if final_payload is None:
                final_payload = {
                    "content": accumulated,
                    "tool_calls": [],
                    "provider": resolution.provider,
                    "model_name": resolution.model_name,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                }
            tool_calls = final_payload.get("tool_calls") or []

            turn_prompt_tokens += int(final_payload.get("prompt_tokens") or 0)
            turn_calls.append((
                int(final_payload.get("prompt_tokens") or 0),
                int(final_payload.get("completion_tokens") or 0),
            ))
            turn_completion_tokens += int(final_payload.get("completion_tokens") or 0)
            turn_total_tokens += int(final_payload.get("total_tokens") or 0)
            turn_tools_called.extend(
                (tc.get("function") or {}).get("name") or "?"
                for tc in tool_calls
                if isinstance(tc, dict)
            )
            turn_provider = final_payload.get("provider") or turn_provider
            turn_model = final_payload.get("model_name") or turn_model

            # No tool calls → final answer.
            if not tool_calls:
                # Guard against an empty final turn (the model ends with no
                # text and no tools) — persisting/emitting "" leaves a blank
                # bubble. Substitute an honest fallback instead.
                final_content = (final_payload.get("content") or "").strip() or (
                    "I don't have anything to add here. Let me know if you'd "
                    "like me to continue or try a different approach."
                )
                assistant_payload: dict[str, Any] = {
                    "role": "assistant",
                    "content": final_content,
                    "content_type": "text/markdown",
                    "provider": final_payload["provider"],
                    "model_name": final_payload["model_name"],
                    "prompt_tokens": final_payload["prompt_tokens"],
                    "completion_tokens": final_payload["completion_tokens"],
                    "total_tokens": final_payload["total_tokens"],
                    "is_byo": not resolution.is_admin,
                }
                try:
                    ps, persisted_env = await client.request(
                        method="POST",
                        path=f"/api/autobot/threads/{thread_id}/messages/",
                        jwt=auth_handle.raw_jwt,
                        json_body=assistant_payload,
                    )
                except DjangoUnavailable as e:
                    logger.error(
                        "Storage unreachable persisting final assistant: %s", e,
                    )
                    yield sse_error(
                        "Storage service temporarily unavailable.",
                        code="storage_unavailable",
                    )
                    return
                if ps not in (200, 201):
                    yield sse_error(
                        "Failed to persist assistant message.",
                        code=f"assistant_persist_status_{ps}",
                    )
                    return
                _log_turn_end(
                    thread_id=thread_id,
                    rounds=round_num,
                    tools_called=turn_tools_called,
                    prompt_tokens=turn_prompt_tokens,
                    completion_tokens=turn_completion_tokens,
                    total_tokens=turn_total_tokens,
                    provider=turn_provider,
                    model=turn_model,
                    mode=mode,
                    panel=panel,
                    breakdown=breakdown,
                    plan=plan,
                    escalated=escalated,
                    node_kinds=turn_node_kinds,
                    calls=turn_calls,
                    results=turn_results,
                )
                yield sse_done((persisted_env or {}).get("data") or {})
                return

            # A narrowed prompt left out what these calls need → switch the
            # rest of the turn to the full prompt. Write tools in THIS round
            # are held back (planned without their instructions); reads run.
            hold_writes = False
            write_kinds = write_call_node_kinds(tool_calls)
            turn_node_kinds |= write_kinds
            if not escalated:
                misses = _escalation_misses(plan, [
                    (tc.get("function") or {}).get("name") or ""
                    for tc in tool_calls if isinstance(tc, dict)
                ], node_kinds=write_kinds, allowed_tools=allowed_tools)
                if misses:
                    escalated = misses
                    hold_writes = True
                    llm_messages[0] = {
                        "role": "system", "content": full_system_prompt,
                    }
                    sent_tool_schemas = tool_schemas
                    logger.info(
                        "Dynamic context escalated to the full prompt: "
                        "thread=%s round=%d misses=%s",
                        thread_id, round_num, ",".join(misses),
                    )

            # Model wants tools. Persist the assistant turn so future
            # chat turns see the same history the LLM saw.
            assistant_payload = {
                "role": "assistant",
                "content": final_payload["content"],
                "content_type": "text/markdown",
                "provider": final_payload["provider"],
                "model_name": final_payload["model_name"],
                "prompt_tokens": final_payload["prompt_tokens"],
                "completion_tokens": final_payload["completion_tokens"],
                "total_tokens": final_payload["total_tokens"],
                "is_byo": not resolution.is_admin,
                "tool_calls": tool_calls,
            }
            try:
                ps, _ = await client.request(
                    method="POST",
                    path=f"/api/autobot/threads/{thread_id}/messages/",
                    jwt=auth_handle.raw_jwt,
                    json_body=assistant_payload,
                )
            except DjangoUnavailable as e:
                logger.error(
                    "Storage unreachable persisting intermediate assistant: %s",
                    e,
                )
                yield sse_error(
                    "Storage service temporarily unavailable.",
                    code="storage_unavailable",
                )
                return
            if ps not in (200, 201):
                yield sse_error(
                    "Failed to persist assistant tool-call message.",
                    code=f"assistant_persist_status_{ps}",
                )
                return

            llm_messages.append({
                "role": "assistant",
                "content": final_payload["content"] or "",
                "tool_calls": tool_calls,
            })

            # Email / decision nodes in workflows read this round: a later
            # round may edit them, so load their guides now rather than
            # hold that write back.
            read_kinds: frozenset[str] = frozenset()

            # Serial dispatch — parallel is possible but order matters
            # for deterministic behavior and Django dominates wall-clock.
            for tc in tool_calls:
                tc_id = tc.get("id") or ""
                fn_name = (tc.get("function") or {}).get("name") or ""
                fn_args = (tc.get("function") or {}).get("arguments") or ""

                yield sse_tool_call_start(tc_id, fn_name, fn_args)
                if hold_writes and fn_name in _WRITE_TOOL_NAMES:
                    result = dict(_HELD_BACK_RESULT)
                else:
                    # Re-check the mode∩panel allow-list here so a
                    # hallucinated tool name (not in the advertised set) is
                    # refused — the hard floor against a model calling a
                    # tool it was never offered (e.g. a run tool in research
                    # mode).
                    result = await dispatch_tool(
                        fn_name,
                        fn_args,
                        auth_handle.raw_jwt,
                        allowed_names=allowed_tools,
                        context=ToolContext(
                            user_sub=auth_handle.user_sub,
                            tool_call_id=tc_id,
                        ),
                    )
                yield sse_tool_result(tc_id, fn_name, result)

                if (
                    fn_name in _WRITE_TOOL_NAMES
                    and isinstance(result, dict)
                    and "error" not in result
                ):
                    try:
                        await get_cache().invalidate_thread_ctx(thread_id)
                    except Exception as e:
                        logger.warning(
                            "Cache invalidate failed for thread %s: %s",
                            thread_id, e,
                        )

                # `default=str` handles datetime/UUID values from Django.
                result_content = _json.dumps(result, default=str)
                turn_results.append((fn_name, count_tokens(result_content)))
                if fn_name == "read_workflow":
                    read_kinds |= workflow_node_kinds(result_content)
                tool_msg_payload = {
                    "role": "tool",
                    "content": result_content,
                    "content_type": "text/plain",
                    "tool_call_id": tc_id,
                }
                try:
                    ts2, _ = await client.request(
                        method="POST",
                        path=f"/api/autobot/threads/{thread_id}/messages/",
                        jwt=auth_handle.raw_jwt,
                        json_body=tool_msg_payload,
                    )
                except DjangoUnavailable as e:
                    logger.error(
                        "Storage unreachable persisting tool message: %s", e,
                    )
                    yield sse_error(
                        "Storage service temporarily unavailable.",
                        code="storage_unavailable",
                    )
                    return
                if ts2 not in (200, 201):
                    yield sse_error(
                        "Failed to persist tool-result message.",
                        code=f"tool_persist_status_{ts2}",
                    )
                    return

                llm_messages.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": result_content,
                })

            turn_node_kinds |= read_kinds
            if not escalated:
                misses = _escalation_misses(plan, [], node_kinds=read_kinds)
                if misses:
                    # Nothing to hold back — the reads already ran; the
                    # next round just plans with the full instructions.
                    escalated = misses
                    llm_messages[0] = {
                        "role": "system", "content": full_system_prompt,
                    }
                    sent_tool_schemas = tool_schemas
                    logger.info(
                        "Dynamic context escalated to the full prompt after "
                        "a read: thread=%s round=%d misses=%s",
                        thread_id, round_num, ",".join(misses),
                    )

        # Hit max rounds without the model volunteering a final answer.
        # Rather than dead-ending with an error, make ONE more call with NO
        # tools so it MUST reply in text using everything it gathered. This
        # turns "ran N rounds, said nothing" into an actual answer (e.g.
        # "the run is in progress — watch the panel above").
        logger.warning(
            "Tool-call loop hit max rounds (%d); forcing a tool-free answer",
            max_rounds,
        )
        final_resolution = selected_resolution or resolution
        forced_text = ""
        forced_payload: dict[str, Any] | None = None
        try:
            async for kind, payload in astream_complete(
                llm_messages, final_resolution, tools=None,
            ):
                if kind == "token":
                    forced_text += payload
                    yield sse_token(payload)
                elif kind == "done":
                    forced_payload = payload
        except LLMError as e:
            logger.error("Forced final answer failed (kind=%s): %s", e.kind, e)
            yield sse_error(friendly_llm_message(e.kind), code=f"llm_{e.kind}")
            return

        if forced_payload is None:
            forced_payload = {
                "content": forced_text,
                "provider": final_resolution.provider,
                "model_name": final_resolution.model_name,
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            }
        final_text = (forced_payload.get("content") or "").strip() or (
            "I worked through several steps but couldn't wrap up in one turn. "
            "The results are above — let me know how you'd like to proceed."
        )
        assistant_payload = {
            "role": "assistant",
            "content": final_text,
            "content_type": "text/markdown",
            "provider": forced_payload.get("provider") or final_resolution.provider,
            "model_name": forced_payload.get("model_name") or final_resolution.model_name,
            "prompt_tokens": forced_payload.get("prompt_tokens") or 0,
            "completion_tokens": forced_payload.get("completion_tokens") or 0,
            "total_tokens": forced_payload.get("total_tokens") or 0,
            "is_byo": not resolution.is_admin,
        }
        try:
            ps, persisted_env = await client.request(
                method="POST",
                path=f"/api/autobot/threads/{thread_id}/messages/",
                jwt=auth_handle.raw_jwt,
                json_body=assistant_payload,
            )
        except DjangoUnavailable as e:
            logger.error(
                "Storage unreachable persisting forced final answer: %s", e,
            )
            yield sse_error(
                "Storage service temporarily unavailable.",
                code="storage_unavailable",
            )
            return
        if ps not in (200, 201):
            yield sse_error(
                "Failed to persist assistant message.",
                code=f"assistant_persist_status_{ps}",
            )
            return
        _log_turn_end(
            thread_id=thread_id,
            rounds=max_rounds,
            tools_called=turn_tools_called,
            prompt_tokens=turn_prompt_tokens
            + int(forced_payload.get("prompt_tokens") or 0),
            completion_tokens=turn_completion_tokens
            + int(forced_payload.get("completion_tokens") or 0),
            total_tokens=turn_total_tokens
            + int(forced_payload.get("total_tokens") or 0),
            provider=turn_provider,
            model=turn_model,
            mode=mode,
            panel=panel,
            breakdown=breakdown,
            plan=plan,
            escalated=escalated,
            forced_final=True,
            node_kinds=turn_node_kinds,
            calls=turn_calls + [(
                int(forced_payload.get("prompt_tokens") or 0),
                int(forced_payload.get("completion_tokens") or 0),
            )],
            results=turn_results,
        )
        yield sse_done((persisted_env or {}).get("data") or {})

    async def _stream_with_cleanup():
        """Unregister the stream on every exit path (success, exception,
        client disconnect) to avoid leaking handles in the registry."""
        try:
            async for frame in event_stream():
                yield frame
        finally:
            await registry.unregister(stream_id)

    return StreamingResponse(
        _stream_with_cleanup(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/threads/{thread_id}/token-refresh/")
@limiter.limit("60/minute")
async def refresh_stream_token(
    thread_id: str,
    request: Request,
    auth: AuthContext = Depends(require_auth),
):
    """Swap a refreshed Clerk JWT into an in-flight chat stream.

    The new Bearer is JWKS-verified by `require_auth` before this body
    runs. `thread_id` is informational only — the registry is keyed by
    `stream_id` alone (kept in the path for audit-log grep parity).

    403: caller's `sub` differs from the stream owner's. Blocks an
    attacker who guessed a stream_id from hijacking somebody's chat.
    """
    try:
        body = _json.loads(await request.body() or b"{}")
    except _json.JSONDecodeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid JSON body: {e.msg}",
        ) from e
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="JSON body must be an object.",
        )
    stream_id = body.get("stream_id")
    if not isinstance(stream_id, str) or not stream_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="`stream_id` is required and must be a non-empty string.",
        )

    registry = get_stream_registry()
    handle = await registry.get(stream_id)
    if handle is None:
        # Generic 404 — don't leak whether the stream_id existed.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active stream with that id.",
        )

    try:
        handle.refresh(auth)
    except PermissionError as e:
        logger.warning(
            "Token refresh rejected: thread_id=%s stream_id=%s caller_sub=%s",
            thread_id, stream_id, auth.user_sub,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e),
        ) from e

    logger.info(
        "Token refreshed: thread_id=%s stream_id=%s sub=%s",
        thread_id, stream_id, auth.user_sub,
    )
    return _envelope(
        success=True,
        message="Token refreshed.",
        data={"stream_id": stream_id, "thread_id": thread_id},
    )
