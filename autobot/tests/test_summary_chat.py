"""Summary agent wiring: the chat stream and the summary endpoints.

No Redis, Django or LLM: those are faked per test.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth import AuthContext, require_auth
from conversation import summary_agent as sa
from conversation.summarizer import is_digest
from llm.client import LLMResolution
from llm.prompts import LAST_ROUND_NOTE
from routers import chat
from routers import summary as summary_router
from settings import get_settings
from streaming.stream_registry import get_stream_registry

BYO = LLMResolution(model="p/m", api_key="k", provider="p", model_name="m",
                    is_admin=False, context_window=128_000)
FREE = LLMResolution(model="p/m", api_key="k", provider="p", model_name="m")


def _call(cid, name, args=None):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args or {})}}


def _turn(n, result_chars=40):
    filler = ("lorem ipsum dolor sit amet " * (result_chars // 20 + 1))[:result_chars]
    return [
        {"id": f"t{n}-u", "role": "user", "content": f"request {n}"},
        {"id": f"t{n}-a", "role": "assistant", "content": "",
         "tool_calls": [_call(f"c{n}", "read_script", {"script_id": f"s{n}"})]},
        {"id": f"t{n}-t", "role": "tool", "tool_call_id": f"c{n}",
         "content": json.dumps({"id": f"s{n}", "name": f"script {n}", "content": filler})},
        {"id": f"t{n}-r", "role": "assistant", "content": f"answer {n}"},
    ]


def _history(turns, **kw):
    return [m for n in range(1, turns + 1) for m in _turn(n, **kw)]


def _app(router):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_auth] = lambda: AuthContext(
        user_sub="u", raw_jwt="jwt", claims={},
    )
    return TestClient(app)


# ── The chat stream ─────────────────────────────────────────────────────────

class _Turn:
    """One streamed turn with Django, the LLM and tools faked."""

    def __init__(self, monkeypatch, *, history, summary=None, rounds=None,
                 resolution=BYO, after_status=200):
        self.history_gets: list[dict] = []
        self.posts: list[dict] = []
        self.calls: list[list[dict]] = []
        self.background: list[dict] = []
        self._rounds = list(rounds or [{"content": "done"}])
        turn = self
        content = "and now?"
        stored = history + [{"id": "now", "role": "user", "content": content}]
        self.content = content

        class FakeClient:
            async def request(self, *, method, path, jwt, params=None, json_body=None):
                if method == "POST":
                    turn.posts.append(json_body or {})
                    return 201, {"data": {"role": (json_body or {}).get("role")}}
                if path.endswith("/messages/"):
                    turn.history_gets.append(dict(params or {}))
                    after = (params or {}).get("after")
                    if after and after_status != 200:
                        return after_status, {"message": "Unknown `after` message."}
                    rows = stored
                    if after:
                        ids = [m["id"] for m in stored]
                        rows = stored[ids.index(after) + 1:]
                    return 200, {"data": {"messages": list(reversed(rows)),
                                          "total_count": len(rows)}}
                return 200, {"data": {}}

        async def fake_stream(messages, resolution, *, tools=None, **kw):
            turn.calls.append([dict(m) for m in messages])
            reply = turn._rounds.pop(0)
            if reply.get("content"):
                yield "token", reply["content"]
            yield "done", {
                "content": reply.get("content", ""), "tool_calls": reply.get("tool_calls", []),
                "provider": "p", "model_name": "m",
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            }

        async def fake_dispatch(name, args, jwt, *, allowed_names=None, context=None):
            return {"id": "s1", "name": "x"}

        async def fake_resolve(**kw):
            return [resolution]

        async def fake_summary(thread_id, jwt):
            return summary

        class FakeCache:
            async def invalidate_thread_ctx(self, thread_id):
                return None

        def fake_background(**kw):
            turn.background.append(kw)

        monkeypatch.setattr(chat.limiter, "enabled", False)
        monkeypatch.setattr(chat, "get_django_client", lambda: FakeClient())
        monkeypatch.setattr(chat, "astream_complete", fake_stream)
        monkeypatch.setattr(chat, "dispatch_tool", fake_dispatch)
        monkeypatch.setattr(chat, "resolve_for_thread", fake_resolve)
        monkeypatch.setattr(chat, "load_latest_summary", fake_summary)
        monkeypatch.setattr(chat, "get_cache", lambda: FakeCache())
        monkeypatch.setattr(chat, "start_background_summary", fake_background)
        monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "off")

    def run(self, mode="generation"):
        resp = _app(chat.router).post(
            "/threads/t1/messages/stream/", json={"content": self.content, "mode": mode},
        )
        assert resp.status_code == 200
        return resp.text


def _users(messages):
    return [m["content"] for m in messages if m["role"] == "user"]


def test_history_is_everything_after_the_summary(monkeypatch):
    t = _Turn(monkeypatch, history=_history(30),
              summary={"summary_text": "- Goal: old stuff", "up_to_message": "t24-r"})
    t.run()
    assert t.history_gets[0]["after"] == "t24-r"
    sent = t.calls[0]
    assert "- Goal: old stuff" in sent[0]["content"]
    # No fixed 20-message window: all 6 later turns are there, whole.
    assert _users(sent) == [f"request {n}" for n in range(25, 31)] + ["and now?"]
    assert t.background == []                       # small history: nothing to do


def test_unknown_anchor_falls_back_to_the_newest_messages(monkeypatch):
    t = _Turn(monkeypatch, history=_history(3), after_status=400,
              summary={"summary_text": "s", "up_to_message": "gone"})
    t.run()
    assert [g.get("after") for g in t.history_gets] == ["gone", None]
    assert _users(t.calls[0]) == ["request 1", "request 2", "request 3", "and now?"]


def test_an_older_django_ignoring_after_still_drops_summarized_turns(monkeypatch):
    t = _Turn(monkeypatch, history=_history(3),
              summary={"summary_text": "s", "up_to_message": "t1-r"})

    # Simulate a Django without `?after=`: it returns the whole thread.
    original = chat.get_django_client()

    class Ignoring:
        async def request(self, *, params=None, **kw):
            params = {k: v for k, v in (params or {}).items() if k != "after"}
            return await original.request(params=params, **kw)

    monkeypatch.setattr(chat, "get_django_client", lambda: Ignoring())
    t.run()
    assert _users(t.calls[0]) == ["request 2", "request 3", "and now?"]


def test_over_budget_starts_a_background_summary_and_compacts(monkeypatch):
    monkeypatch.setattr(get_settings(), "AUTOBOT_SUMMARY_TRIGGER_TOKENS", 1_500)
    t = _Turn(monkeypatch, history=_history(8, result_chars=1_500),
              summary={"summary_text": "earlier", "up_to_message": None})
    t.run()
    assert len(t.background) == 1
    job = t.background[0]
    assert job["previous_text"] == "earlier" and job["chat"] is BYO
    assert job["history"][-1]["id"] == "now"         # raw, with ids
    # The turn didn't wait: it went ahead with every turn, oldest results
    # digested and the newest finished turn's result verbatim.
    sent = t.calls[0]
    assert _users(sent) == [f"request {n}" for n in range(1, 9)] + ["and now?"]
    results = [m["content"] for m in sent if m["role"] == "tool"]
    assert is_digest(results[0]) and not is_digest(results[-1])


def test_near_overflow_summarizes_inline_first(monkeypatch):
    seen: dict = {}

    async def fake_summarize(**kw):
        seen.update(kw)
        history = kw["history"]
        ids = [m["id"] for m in history]
        return sa.SummaryOutcome(
            text="- Goal: folded", up_to_message_id="t3-r", folded_messages=12,
            remaining=history[ids.index("t3-r") + 1:], saved={"id": "x"}, cost={},
        )

    async def fake_pick(chat_res, user_settings, *, jwt):
        return [chat_res]

    monkeypatch.setattr(chat, "overflow_limit", lambda r: 10)
    monkeypatch.setattr(chat, "summarize_history", fake_summarize)
    monkeypatch.setattr(chat, "pick_summarizer", fake_pick)
    t = _Turn(monkeypatch, history=_history(8))
    t.run()
    assert seen["trigger"] == "inline" and seen["keep_turns"] == 5
    sent = t.calls[0]
    assert "- Goal: folded" in sent[0]["content"]
    assert _users(sent) == [f"request {n}" for n in range(4, 9)] + ["and now?"]
    assert t.background == []


def test_last_round_note_asks_for_a_wrap_up_and_is_not_stored(monkeypatch):
    monkeypatch.setattr(get_settings(), "AUTOBOT_MAX_TOOL_ROUNDS", 1)
    t = _Turn(monkeypatch, history=[], rounds=[
        {"tool_calls": [_call("c1", "read_script", {"script_id": "s1"})]},
        {"content": "Here's what I found — want me to continue?"},
    ])
    body = t.run()
    assert "event: done" in body
    forced = t.calls[-1]
    assert forced[-1] == {"role": "user", "content": LAST_ROUND_NOTE.format(rounds=1)}
    assert "don't write a tool call" in forced[-1]["content"]
    assert all("Autosage: this message has used" not in (p.get("content") or "")
               for p in t.posts)
    assert t.posts[-1]["content"].startswith("Here's what I found")


def test_dashboard_data_is_saved_mode_and_tool_result_size(monkeypatch):
    t = _Turn(monkeypatch, history=[], rounds=[
        {"tool_calls": [_call("c1", "read_script", {"script_id": "s1"})]},
        {"content": "done"},
    ])
    t.run(mode="research")
    user = next(p for p in t.posts if p.get("role") == "user")
    assert user["mode"] == "research"
    tool = next(p for p in t.posts if p.get("role") == "tool")
    assert tool["result_tokens"] == chat.count_tokens(tool["content"]) > 0
    # An unknown mode isn't stored.
    t = _Turn(monkeypatch, history=[])
    t.run(mode="turbo")
    assert "mode" not in next(p for p in t.posts if p.get("role") == "user")


# ── POST /threads/<id>/summarize/ ───────────────────────────────────────────

class _Manual:
    def __init__(self, monkeypatch, *, history, chat_res=FREE, candidates=None,
                 cooldown_free=True, outcome="ok", quota_ok=True):
        self.ticks = 0
        self.runs: list[dict] = []
        self.on_run = None
        manual = self

        class FakeClient:
            async def request(self, *, method, path, jwt, params=None, json_body=None):
                if path.endswith("/messages/"):
                    return 200, {"data": {"messages": list(reversed(history))}}
                return 200, {"data": {}}

        class FakeCache:
            async def try_claim(self, key, ttl):
                return cooldown_free

            async def incr_admin_quota_for_today(self, sub, limit):
                manual.ticks += 1
                return quota_ok, manual.ticks

        async def no_summary(thread_id, jwt):
            return None

        async def resolve(**kw):
            return [chat_res]

        async def pick(chat_res, user_settings, *, jwt):
            return candidates or [chat_res]

        async def limit(sub):
            return 10

        async def run(**kw):
            manual.runs.append(kw)
            if manual.on_run:
                await manual.on_run(kw)
            if outcome == "busy":
                raise sa.SummaryBusy("t1")
            if outcome == "fail":
                return None
            return sa.SummaryOutcome(text="notes", up_to_message_id="x", folded_messages=4,
                                     remaining=[], saved={"id": "sum-1"}, cost={},
                                     replaced_tokens=5000, freed_tokens=4200)

        monkeypatch.setattr(summary_router.limiter, "enabled", False)
        monkeypatch.setattr(summary_router, "get_django_client", lambda: FakeClient())
        monkeypatch.setattr(summary_router, "get_cache", lambda: FakeCache())
        monkeypatch.setattr(summary_router, "load_latest_summary", no_summary)
        monkeypatch.setattr(summary_router, "resolve_for_thread", resolve)
        monkeypatch.setattr(summary_router, "pick_summarizer", pick)
        monkeypatch.setattr(summary_router, "get_admin_daily_limit", limit)
        monkeypatch.setattr(summary_router, "summarize_locked", run)

    def post(self, body=None):
        return _app(summary_router.router).post("/threads/t1/summarize/", json=body)


def test_manual_summarize_with_nothing_new_is_free(monkeypatch):
    m = _Manual(monkeypatch, history=_history(1))
    resp = m.post()
    assert resp.status_code == 200
    assert resp.json()["data"] == {"summarized": False, "reason": "nothing_new"}
    assert m.runs == [] and m.ticks == 0


def test_manual_summarize_on_the_free_model_ticks_one_use(monkeypatch):
    m = _Manual(monkeypatch, history=_history(3))
    resp = m.post()
    assert resp.status_code == 200
    assert resp.json()["data"]["summarized"] is True
    assert resp.json()["data"]["summary"] == {"id": "sum-1"}
    assert resp.json()["data"]["freed_tokens"] == 4200
    assert m.ticks == 1
    assert m.runs[0]["keep_turns"] == 1 and m.runs[0]["trigger"] == "manual"


def test_manual_summarize_with_a_personal_model_does_not_tick(monkeypatch):
    m = _Manual(monkeypatch, history=_history(3), chat_res=BYO)
    assert m.post().status_code == 200
    assert m.ticks == 0


def test_manual_summarize_saves_with_the_refreshed_token(monkeypatch):
    # A slow summarizer can outlive the click's Clerk token; the client
    # refreshes it through /token-refresh/ under its refresh_id.
    registry = get_stream_registry()
    refresh_id = str(uuid.uuid4())
    seen: list[str] = []
    m = _Manual(monkeypatch, history=_history(3))

    async def refresh_midway(kw):
        seen.append(kw["jwt"]())
        handle = await registry.get(refresh_id)
        handle.refresh(AuthContext(user_sub="u", raw_jwt="fresh", claims={}))
        seen.append(kw["jwt"]())

    m.on_run = refresh_midway
    assert m.post({"refresh_id": refresh_id}).status_code == 200
    assert seen == ["jwt", "fresh"]
    assert asyncio.run(registry.get(refresh_id)) is None     # unregistered


def test_manual_summarize_without_or_with_a_bad_refresh_id_uses_the_request_token(
    monkeypatch,
):
    for body in (None, {"refresh_id": "not-a-uuid"}, {"refresh_id": 7}):
        m = _Manual(monkeypatch, history=_history(3))
        assert m.post(body).status_code == 200
        assert m.runs[0]["jwt"]() == "jwt"


def test_manual_summarize_never_takes_over_a_live_handle(monkeypatch):
    registry = get_stream_registry()
    live_id, live = asyncio.run(
        registry.register(AuthContext(user_sub="other", raw_jwt="theirs", claims={})),
    )
    try:
        m = _Manual(monkeypatch, history=_history(3))
        assert m.post({"refresh_id": live_id}).status_code == 200
        assert m.runs[0]["jwt"]() == "jwt"
        assert asyncio.run(registry.get(live_id)) is live     # left alone
    finally:
        asyncio.run(registry.unregister(live_id))


@pytest.mark.parametrize("kw,status", [
    ({"cooldown_free": False}, 429),
    ({"quota_ok": False}, 429),
    ({"outcome": "busy"}, 409),
    ({"outcome": "fail"}, 502),
])
def test_manual_summarize_refusals(monkeypatch, kw, status):
    m = _Manual(monkeypatch, history=_history(3), **kw)
    resp = m.post()
    assert resp.status_code == status
    assert resp.json()["success"] is False


# ── GET /model-limits/ ──────────────────────────────────────────────────────

def test_model_limits_reports_window_and_source(monkeypatch):
    seen: list = []

    def fake_limits(model, provider):
        seen.append((model, provider))
        return 131_072, "table"

    monkeypatch.setattr(summary_router.limiter, "enabled", False)
    monkeypatch.setattr(summary_router, "model_limits", fake_limits)
    client = _app(summary_router.router)
    resp = client.get("/model-limits/", params={"provider": "Groq", "model": "groq/llama-x"})
    assert resp.status_code == 200
    assert resp.json()["data"] == {"provider": "groq", "model": "llama-x",
                                   "context_window": 131_072, "source": "table"}
    assert seen == [("llama-x", "groq")]
    assert client.get("/model-limits/", params={"provider": "groq"}).status_code == 400
