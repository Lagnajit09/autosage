"""Summary + model-limit endpoints.

  POST /threads/<id>/summarize/  — the chat's "Summarize" button: fold every
                                   turn but the latest into the summary now.
  GET  /model-limits/            — the context window Autobot would assume for
                                   a provider + model (and where it came from),
                                   shown as the hint on the personal-model form.

Authorization stays in Django: every call forwards the user's JWT, and the
thread GET is the ownership check (404 for someone else's thread).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from auth import AuthContext, require_auth
from conversation.cache import get_cache
from conversation.persistence import DjangoUnavailable, get_django_client
from conversation.quota import get_admin_daily_limit
from conversation.summarizer import load_history, load_latest_summary, model_limits
from conversation.summary_agent import (
    TRIGGER_MANUAL,
    SummaryBusy,
    cooldown_key,
    pick_summarizer,
    split_foldable,
    summarize_locked,
)
from llm.client import LLMError, resolve_for_thread
from settings import get_settings
from streaming.stream_registry import get_stream_registry
from throttling import limiter

logger = logging.getLogger(__name__)
router = APIRouter()

# A manual summary keeps only the latest turn verbatim: the user asked to
# compress, and the conversation still continues naturally from that turn.
_MANUAL_KEEP_TURNS = 1
_MAX_MODEL_FIELD_CHARS = 255


def _envelope(
    success: bool, message: str, *, data: Any = None, status_code: int = 200,
) -> JSONResponse:
    """Django's api_response shape."""
    return JSONResponse(
        status_code=status_code,
        content={"success": success, "message": message, "data": data, "errors": None},
    )


async def _refresh_id(request: Request) -> str | None:
    """The client's `refresh_id` (a UUID) from the JSON body, if any."""
    try:
        body = json.loads(await request.body() or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    raw = body.get("refresh_id") if isinstance(body, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return None


@asynccontextmanager
async def _fresh_jwt(
    auth: AuthContext, refresh_id: str | None,
) -> AsyncIterator[Callable[[], str]]:
    """A getter for the newest JWT. A summary on a slow (reasoning) model can
    outlive the Clerk token (~60s + Django's 60s leeway) and then fail to
    save, so with a `refresh_id` the client keeps it fresh through
    `/threads/<id>/token-refresh/` (same handle registry as the chat stream,
    same same-`sub` check). Without one, the request's token is used."""
    if refresh_id is None:
        yield lambda: auth.raw_jwt
        return
    registry = get_stream_registry()
    try:
        _, handle = await registry.register(auth, stream_id=refresh_id)
    except KeyError:
        yield lambda: auth.raw_jwt          # id in use: don't hijack it
        return
    try:
        yield lambda: handle.raw_jwt
    finally:
        await registry.unregister(refresh_id)


@router.post("/threads/{thread_id}/summarize/")
@limiter.limit("6/minute")
async def summarize_thread(
    thread_id: str,
    request: Request,
    auth: AuthContext = Depends(require_auth),
):
    """Summarize now. 200 `{summarized: false, reason: "nothing_new"}` when
    there's nothing older than the latest turn since the last summary (no
    model call, no quota, no cooldown).

    A free summarizer model ticks one daily free use; there's a per-thread
    cooldown either way. Automatic summaries never tick the quota.
    """
    settings = get_settings()
    client = get_django_client()
    try:
        (ts, te), (us, ue), latest = await asyncio.gather(
            client.request(
                method="GET", path=f"/api/autobot/threads/{thread_id}/", jwt=auth.raw_jwt,
            ),
            client.request(method="GET", path="/api/autobot/settings/", jwt=auth.raw_jwt),
            load_latest_summary(thread_id, auth.raw_jwt),
        )
        if ts != 200:
            return JSONResponse(content=te, status_code=ts)
        hs, history = await load_history(
            client, thread_id, auth.raw_jwt,
            after=str((latest or {}).get("up_to_message") or ""),
        )
    except DjangoUnavailable as e:
        logger.error("Storage unreachable during manual summarize: %s", e)
        return _envelope(
            False, "Storage service temporarily unavailable.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if hs != 200:
        return _envelope(False, "Failed to load message history.", status_code=hs)

    if not split_foldable(history, _MANUAL_KEEP_TURNS)[0]:
        return _envelope(
            True, "Nothing new to summarize.",
            data={"summarized": False, "reason": "nothing_new"},
        )

    cache = get_cache()
    if not await cache.try_claim(
        cooldown_key(thread_id), settings.AUTOBOT_SUMMARY_COOLDOWN_SECONDS,
    ):
        return _envelope(
            False, "This chat was summarized moments ago — try again in a minute.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    thread = (te or {}).get("data") or {}
    user_settings = (ue or {}).get("data") or {} if us == 200 else {}
    try:
        resolutions = await resolve_for_thread(
            jwt=auth.raw_jwt, thread=thread, user_settings=user_settings,
        )
    except LLMError as e:
        logger.error("LLM resolution failed for manual summarize: %s", e)
        resolutions = []
    if not resolutions:
        return _envelope(
            False, "No AI model is configured.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    candidates = await pick_summarizer(resolutions[0], user_settings, jwt=auth.raw_jwt)

    if candidates and candidates[0].is_admin:
        daily_limit = await get_admin_daily_limit(auth.user_sub)
        if daily_limit > 0:
            allowed, _ = await cache.incr_admin_quota_for_today(auth.user_sub, daily_limit)
            if not allowed:
                return _envelope(
                    False,
                    f"You've used your daily allocation of {daily_limit} free "
                    "LLM calls. Choose a personal Summarizer model in Customize "
                    "to keep summarizing.",
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                )

    try:
        async with _fresh_jwt(auth, await _refresh_id(request)) as jwt:
            outcome = await summarize_locked(
                thread_id=thread_id,
                history=history,
                previous_text=(latest or {}).get("summary_text") or "",
                keep_turns=_MANUAL_KEEP_TURNS,
                candidates=candidates,
                trigger=TRIGGER_MANUAL,
                jwt=jwt,
            )
    except SummaryBusy:
        return _envelope(
            False, "A summary of this chat is already being made.",
            status_code=status.HTTP_409_CONFLICT,
        )
    if outcome is None:
        return _envelope(
            False, "Couldn't summarize right now. Please try again shortly.",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    if outcome.saved is None:
        return _envelope(
            False, "The summary couldn't be saved. Please try again.",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    return _envelope(
        True, "Earlier messages summarized.",
        data={
            "summarized": True,
            "summary": outcome.saved,
            "folded_messages": outcome.folded_messages,
            # Also on the saved row as replaced_tokens − summary_tokens, but
            # an older Django drops that field, so send it here too.
            "freed_tokens": outcome.freed_tokens,
        },
    )


@router.get("/model-limits/")
@limiter.limit("60/minute")
async def get_model_limits(
    request: Request,
    provider: str = "",
    model: str = "",
    auth: AuthContext = Depends(require_auth),
):
    """`{context_window, source}` for a provider + model id, as typed on the
    personal-model form (a `provider/` prefix on the id is accepted)."""
    provider = provider.strip().lower()
    model = model.strip()
    if not model or len(model) > _MAX_MODEL_FIELD_CHARS or len(provider) > 64:
        return _envelope(
            False, "`model` is required (at most 255 characters).",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    # Same normalization as resolve_from_llm_config: the lookup keys on the
    # bare model id.
    if provider and model.lower().startswith(f"{provider}/"):
        model = model[len(provider) + 1:]
    window, source = model_limits(model, provider)
    return _envelope(
        True, "Model limits.",
        data={"provider": provider, "model": model, "context_window": window, "source": source},
    )
