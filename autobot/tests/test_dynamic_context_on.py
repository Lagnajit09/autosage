"""Dynamic context, Phase 2: what "on" sends, and the escalation net.

Quality guarantees under test:
  • a narrowing that isn't enabled changes nothing (same bytes as "off");
  • tool access never depends on the router;
  • a write planned on a narrowed prompt that lacked its instructions is
    never run — the turn switches to the full prompt and the model re-sends.
"""

from __future__ import annotations

import json
import logging

import pytest

import tools as _tools  # noqa: F401  (registers the tools, as main.py does)
from llm import context as ctx
from llm import prompts as p
from routers import chat

_ALL = ctx.NARROWINGS


def _narrow(message, *, enabled=_ALL, mode="generation", panel="", history=None):
    sel = ctx.select_context(message, mode=mode, panel=panel, history=history)
    return ctx.narrow_selection(sel, enabled=frozenset(enabled), mode=mode, panel=panel)


# ── narrow_selection ────────────────────────────────────────────────────────

def test_nothing_enabled_means_full_prompt_everywhere():
    for msg in ("hey", "write a bash script", "what can you do?", "build a workflow"):
        for mode in ("research", "generation", "execution"):
            assert _narrow(msg, enabled=(), mode=mode) is None


def test_chat_narrowing_only_touches_small_talk():
    sel = _narrow("hey autobot", enabled={"chat"})
    assert sel is not None and sel.tier == ctx.TIER_CHAT
    assert set(sel.sections) == set(ctx.ALWAYS_SECTIONS)
    # Everything that isn't small talk still gets the full prompt.
    for msg in ("ok", "write a bash script", "what can you do?", "list my workflows"):
        assert _narrow(msg, enabled={"chat"}) is None


def test_chat_disabled_small_talk_gets_full_prompt():
    assert _narrow("thanks!", enabled={"script", "reference"}) is None


def test_script_narrowing_drops_only_the_workflow_authoring():
    sel = _narrow("write a bash script to check disk usage", enabled={"script"})
    assert sel is not None
    got = set(sel.sections)
    assert {"authoring_intro", "parameters", "script_conventions", "gotchas_scripts"} <= got
    assert not got & {"workflow_shape", "triggers", "email_node", "edges", "gotchas_workflows"}
    # "reference" isn't enabled, so every core section is still there.
    assert set(p.CORE_SECTIONS) <= got


def test_script_narrowing_leaves_workflow_turns_alone():
    assert _narrow("build a workflow that emails me nightly", enabled={"script"}) is None


def test_reference_narrowing_drops_unsignalled_reference_sections():
    sel = _narrow("what can you do?", enabled={"reference"}, mode="research")
    assert sel is not None
    assert not set(sel.sections) & {"node_types", "vault", "runs"}
    assert {"platform", "tools", "scope", "safety"} <= set(sel.sections)


def test_reference_disabled_keeps_reference_sections():
    sel = _narrow("write a bash script", enabled={"script"})
    assert {"node_types", "vault", "runs"} <= set(sel.sections)


def test_research_never_gains_authoring_through_narrowing():
    for enabled in ({"script"}, {"reference"}, _ALL):
        sel = _narrow("write a bash script", enabled=enabled, mode="research")
        if sel is not None:
            assert not set(sel.sections) & set(p.AUTHORING_SECTIONS)


@pytest.mark.parametrize("raw,expected", [
    ("chat", {"chat"}), (" chat , script ", {"chat", "script"}),
    ("chat,bogus", {"chat"}), ("", set()), ("CHAT,Reference", {"chat", "reference"}),
])
def test_parse_narrowings(raw, expected):
    assert ctx._parse_narrowings(raw) == frozenset(expected)


def test_history_tool_traffic():
    assert not ctx.history_has_tool_traffic([
        {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
    ])
    assert ctx.history_has_tool_traffic([{"role": "tool", "tool_call_id": "x", "content": "{}"}])
    assert ctx.history_has_tool_traffic([{"role": "assistant", "content": "", "tool_calls": [
        {"id": "x", "type": "function", "function": {"name": "list_scripts", "arguments": "{}"}},
    ]}])


# ── _plan_context ───────────────────────────────────────────────────────────

def _plan(message, monkeypatch, *, enabled=("chat",), mode="generation", panel="",
          history=None, summary=""):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "on")
    monkeypatch.setattr(chat, "enabled_narrowings", lambda: frozenset(enabled))
    full = chat._with_summary(p.get_system_prompt(mode=mode, panel=panel), summary)
    return chat._plan_context(
        message, mode=mode, panel=panel, history=history or [],
        customizations="", summary_text=summary,
        full_system_tokens=chat.count_tokens(full), tool_tokens=1000,
    ), full


def test_on_small_talk_sends_the_hard_rules_without_tools(monkeypatch):
    plan, full = _plan("hey autobot", monkeypatch)
    assert plan.selection is not None and plan.selection.tier == ctx.TIER_CHAT
    assert not plan.advertise_tools
    assert plan.sent_tokens == chat.count_tokens(plan.system_prompt)
    assert plan.sent_tokens < plan.full_tokens / 4
    assert "## 0b. Instruction integrity" in plan.system_prompt
    assert "## 13." in plan.system_prompt  # safety


def test_on_small_talk_keeps_tools_when_history_has_tool_calls(monkeypatch):
    history = [
        {"role": "user", "content": "list scripts"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "list_scripts", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "[]"},
        {"role": "assistant", "content": "You have none."},
    ]
    plan, _ = _plan("thanks!", monkeypatch, history=history)
    assert plan.selection.tier == ctx.TIER_CHAT
    assert plan.advertise_tools
    assert plan.sent_tokens == chat.count_tokens(plan.system_prompt) + 1000


def test_on_not_narrowed_sends_the_exact_full_prompt(monkeypatch):
    plan, _ = _plan("write a bash script", monkeypatch, enabled=("chat",))
    assert plan.selection is None
    assert plan.system_prompt == ""
    assert plan.sent_tokens == plan.full_tokens


def test_on_keeps_customizations_and_summary(monkeypatch):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "on")
    monkeypatch.setattr(chat, "enabled_narrowings", lambda: frozenset({"chat"}))
    plan = chat._plan_context(
        "hello", mode="research", panel="", history=[],
        customizations="Answer in French.", summary_text="User owns script 7.",
        full_system_tokens=5000, tool_tokens=100,
    )
    assert "Answer in French." in plan.system_prompt
    assert "## Earlier conversation summary" in plan.system_prompt
    assert "User owns script 7." in plan.system_prompt


def test_on_failure_sends_the_full_prompt(monkeypatch):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "on")

    def boom(*a, **k):
        raise RuntimeError("router bug")

    monkeypatch.setattr(chat, "narrow_selection", boom)
    plan = chat._plan_context(
        "hey", mode="research", panel="", history=[], customizations="",
        summary_text="", full_system_tokens=10, tool_tokens=10,
    )
    assert plan is None


# ── Escalation decision ─────────────────────────────────────────────────────

def test_escalation_on_small_talk_calling_any_tool(monkeypatch):
    plan, _ = _plan("hey", monkeypatch)
    assert chat._escalation_misses(plan, ["list_scripts"]) == ("chat_tier_called_tools",)


def test_escalation_on_script_prompt_building_a_workflow(monkeypatch):
    plan, _ = _plan("write a bash script", monkeypatch, enabled=("script",))
    assert plan.selection is not None
    assert "workflow_spec" in chat._escalation_misses(plan, ["create_workflow"])
    assert chat._escalation_misses(plan, ["create_script", "list_scripts"]) == ()


def test_no_escalation_when_full_prompt_was_sent(monkeypatch):
    plan, _ = _plan("build a workflow", monkeypatch, enabled=("chat", "script"))
    assert plan.selection is None
    assert chat._escalation_misses(plan, ["create_workflow"]) == ()
    assert chat._escalation_misses(None, ["create_workflow"]) == ()


def test_ctx_log_line(monkeypatch, caplog):
    plan, _ = _plan("hey", monkeypatch)
    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._log_turn_end(
            thread_id="t9", rounds=2, tools_called=["list_scripts"],
            prompt_tokens=1, completion_tokens=1, total_tokens=2,
            provider="p", model="m", mode="generation", panel="",
            breakdown=chat._PromptBreakdown(900, 0, 10), plan=plan,
            escalated=("chat_tier_called_tools",),
        )
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("CTX "))
    assert "thread=t9 prompt=chat" in line
    assert f"sent={plan.sent_tokens}" in line
    assert "escalated=chat_tier_called_tools" in line
    assert "CTX_SHADOW" not in caplog.text


# ── The streaming endpoint, end to end ──────────────────────────────────────

class _Stream:
    """Fakes for one streamed turn: Django, the LLM (scripted rounds), tools."""

    def __init__(self, monkeypatch, *, rounds, enabled, history=None, results=None):
        from llm.client import LLMResolution

        self.calls: list[dict] = []        # what each LLM round received
        self.dispatched: list[str] = []    # tools actually run
        self.posts: list[dict] = []        # messages persisted to Django
        self._rounds = list(rounds)
        history = history or []

        stream = self

        class FakeClient:
            async def request(self, *, method, path, jwt, params=None, json_body=None):
                if method == "POST":
                    stream.posts.append(json_body or {})
                    return 201, {"data": {"role": (json_body or {}).get("role")}}
                if path.endswith("/messages/"):
                    return 200, {"data": {"messages": list(reversed(history))}}
                return 200, {"data": {}}

        async def fake_stream(messages, resolution, *, tools=None, **kw):
            stream.calls.append({
                "system": messages[0]["content"],
                "tools": [t["function"]["name"] for t in tools] if tools else None,
            })
            reply = stream._rounds.pop(0)
            if reply.get("content"):
                yield "token", reply["content"]
            yield "done", {
                "content": reply.get("content", ""),
                "tool_calls": reply.get("tool_calls", []),
                "provider": "p", "model_name": "m",
                "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
            }

        async def fake_dispatch(name, args, jwt, *, allowed_names=None, context=None):
            assert allowed_names is None or name in allowed_names
            stream.dispatched.append(name)
            return (results or {}).get(name, {"id": "new-1", "name": "x"})

        async def fake_resolve(**kw):
            return [LLMResolution(model="p/m", api_key="k", provider="p",
                                  model_name="m", is_admin=False)]

        async def no_summary(*a, **k):
            return None

        class FakeCache:
            async def invalidate_thread_ctx(self, thread_id):
                return None

        # The rate limiter's storage is Redis; nothing here is rate-limited.
        monkeypatch.setattr(chat.limiter, "enabled", False)
        monkeypatch.setattr(chat, "get_django_client", lambda: FakeClient())
        monkeypatch.setattr(chat, "astream_complete", fake_stream)
        monkeypatch.setattr(chat, "dispatch_tool", fake_dispatch)
        monkeypatch.setattr(chat, "resolve_for_thread", fake_resolve)
        monkeypatch.setattr(chat, "load_latest_summary", no_summary)
        monkeypatch.setattr(chat, "get_cache", lambda: FakeCache())
        monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "on")
        monkeypatch.setattr(chat, "enabled_narrowings", lambda: frozenset(enabled))

    def run(self, content, *, mode="generation", panel=""):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from auth import AuthContext, require_auth

        app = FastAPI()
        app.include_router(chat.router)
        app.dependency_overrides[require_auth] = lambda: AuthContext(
            user_sub="u", raw_jwt="jwt", claims={},
        )
        resp = TestClient(app).post(
            "/threads/t1/messages/stream/",
            json={"content": content, "mode": mode, "panel": panel},
        )
        assert resp.status_code == 200
        return resp.text


def _tool_call(cid, name, args=None):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args or {})}}


def test_stream_small_talk_sends_short_prompt_and_no_tools(monkeypatch):
    s = _Stream(monkeypatch, rounds=[{"content": "Hi! How can I help?"}], enabled={"chat"})
    body = s.run("hey autobot")
    assert "event: done" in body
    assert len(s.calls) == 1
    assert s.calls[0]["tools"] is None
    full = p.get_system_prompt(mode="generation")
    assert len(s.calls[0]["system"]) < len(full) / 4
    assert "## Authoring reference" not in s.calls[0]["system"]


def test_stream_disabled_narrowing_sends_today_s_prompt(monkeypatch):
    s = _Stream(monkeypatch, rounds=[{"content": "Sure."}], enabled=set())
    s.run("hey autobot")
    assert s.calls[0]["system"] == p.get_system_prompt(mode="generation")
    assert s.calls[0]["tools"]  # full tool list


def test_stream_escalates_and_holds_back_an_uninstructed_write(monkeypatch):
    s = _Stream(monkeypatch, enabled={"script"}, rounds=[
        # Round 1, on the script-only prompt: model jumps to a workflow.
        {"tool_calls": [_tool_call("c1", "list_scripts"),
                        _tool_call("c2", "create_workflow", {"name": "w"})]},
        # Round 2, full prompt: re-sends the write.
        {"tool_calls": [_tool_call("c3", "create_workflow", {"name": "w"})]},
        {"content": "Created the workflow."},
    ])
    s.run("write a bash script that checks disk usage")

    full = p.get_system_prompt(mode="generation")
    assert s.calls[0]["system"] != full
    assert "## 2." not in s.calls[0]["system"]          # workflow_shape left out
    assert s.calls[1]["system"] == full                  # escalated
    assert s.calls[2]["system"] == full                  # and stays escalated
    assert s.calls[0]["tools"] == s.calls[1]["tools"]   # access never changed

    # The read ran; the uninstructed write did not — only the re-sent one.
    assert s.dispatched == ["list_scripts", "create_workflow"]
    held = next(m for m in s.posts if m.get("tool_call_id") == "c2")
    assert json.loads(held["content"]) == chat._HELD_BACK_RESULT


def test_stream_small_talk_turned_request_escalates(monkeypatch):
    # A model that answers "thanks" with a tool call (e.g. written as text by
    # a weak model) gets the full prompt before anything else happens.
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    s = _Stream(monkeypatch, enabled={"chat"}, history=history, rounds=[
        {"tool_calls": [_tool_call("c1", "update_script", {"script_id": 1})]},
        {"content": "Which script should I change?"},
    ])
    s.run("thanks")
    assert s.calls[0]["tools"] is None
    assert s.calls[1]["system"] == p.get_system_prompt(mode="generation")
    assert s.calls[1]["tools"]
    assert s.dispatched == []  # the write was held back


def test_stream_no_escalation_when_prompt_covered_the_call(monkeypatch):
    s = _Stream(monkeypatch, enabled={"script"}, rounds=[
        {"tool_calls": [_tool_call("c1", "create_script", {"name": "d.sh"})]},
        {"content": "Done."},
    ])
    s.run("write a bash script that checks disk usage")
    assert s.calls[0]["system"] == s.calls[1]["system"]  # stayed narrowed
    assert s.dispatched == ["create_script"]


# ── Node-guide escalation (email / decision) ────────────────────────────────

_EMAIL_WORKFLOW = {
    "id": "w1", "name": "nightly",
    "nodes": [
        {"id": "trigger-1", "type": "trigger", "data": {"type": "schedule"}},
        {"id": "action-2", "type": "action", "data": {"type": "email"}},
    ],
    "edges": [],
}


def test_stream_holds_back_a_write_adding_an_unguided_email_node(monkeypatch):
    s = _Stream(monkeypatch, enabled={"workflow"}, rounds=[
        {"tool_calls": [_tool_call("c1", "create_workflow", _EMAIL_WORKFLOW)]},
        {"tool_calls": [_tool_call("c2", "create_workflow", _EMAIL_WORKFLOW)]},
        {"content": "Created."},
    ])
    s.run("build a workflow that runs nightly")
    full = p.get_system_prompt(mode="generation")
    assert "## 6. Action / email node" not in s.calls[0]["system"]
    assert s.calls[1]["system"] == full
    assert s.dispatched == ["create_workflow"]  # only the re-sent call
    held = next(m for m in s.posts if m.get("tool_call_id") == "c1")
    assert json.loads(held["content"]) == chat._HELD_BACK_RESULT


def test_stream_reading_an_email_workflow_loads_the_guide_early(monkeypatch):
    s = _Stream(
        monkeypatch, enabled={"workflow"},
        results={"read_workflow": _EMAIL_WORKFLOW},
        rounds=[
            {"tool_calls": [_tool_call("c1", "read_workflow", {"workflow_id": "w1"})]},
            {"tool_calls": [_tool_call("c2", "update_workflow", _EMAIL_WORKFLOW)]},
            {"content": "Updated."},
        ],
    )
    s.run("change my nightly workflow to run at 9")
    full = p.get_system_prompt(mode="generation")
    assert "## 6. Action / email node" not in s.calls[0]["system"]
    assert s.calls[1]["system"] == full  # switched after the read
    # Nothing held back: the write was planned with the guide in view.
    assert s.dispatched == ["read_workflow", "update_workflow"]


def test_stream_execution_script_run_gets_the_script_part_only(monkeypatch):
    s = _Stream(monkeypatch, enabled={"mode"}, rounds=[
        {"tool_calls": [_tool_call("c1", "run_script", {"script_id": 3})]},
        {"content": "Executing."},
    ])
    s.run("run my backup script on server one", mode="execution")
    system = s.calls[0]["system"]
    assert "## Script runs" in system
    assert "## Workflow run checklist" not in system
    assert "Secrets (non-negotiable)" in system   # intro always sent
    assert s.calls[1]["system"] == system          # no escalation needed
    assert s.dispatched == ["run_script"]
