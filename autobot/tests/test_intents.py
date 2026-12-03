"""Composer intents ("/" menu): validation, selection, stickiness, wiring.

An intent only shapes the prompt. It must never widen tool access, an
intent the turn can't use must be ignored, and misses must still escalate.
"""

from __future__ import annotations

import pytest

import tools as _tools  # noqa: F401  (registers the tools, as main.py does)
from llm import context as ctx
from llm import prompts as p
from routers import chat

from tests.test_dynamic_context_on import _Stream, _tool_call


def _allowed(mode, panel=""):
    return chat._effective_allowed_tools(mode, panel)


def _sel(intent, message="do it", *, mode="generation", panel="", history=None):
    name = ctx.resolve_intent(intent, _allowed(mode, panel))
    return ctx.select_context(
        message, mode=mode, panel=panel, history=history, intent=name,
    )


# ── resolve_intent ──────────────────────────────────────────────────────────

def test_every_intent_names_a_real_tool():
    from llm.tools import list_tool_names
    assert {i.tool for i in ctx.INTENTS.values()} <= set(list_tool_names())


@pytest.mark.parametrize("raw", [None, 42, "", "nope", "workflow.delete", "../x"])
def test_unknown_intents_are_ignored(raw):
    assert ctx.resolve_intent(raw, _allowed("execution")) == ""


def test_intent_is_normalised():
    assert ctx.resolve_intent(" Workflow.Create ", _allowed("generation")) == (
        "workflow.create"
    )


@pytest.mark.parametrize("intent,mode", [
    ("workflow.run", "generation"),       # run tools only in execution
    ("script.run", "research"),
    ("workflow.create", "research"),      # writes not in research
    ("script.create", "research"),
])
def test_intent_needing_an_unavailable_tool_is_ignored(intent, mode):
    assert ctx.resolve_intent(intent, _allowed(mode)) == ""


def test_panel_floor_applies_to_intents():
    # The workflow builder panel never allows script writes.
    assert ctx.resolve_intent(
        "script.create", _allowed("generation", "workflow_builder"),
    ) == ""


# ── Selection ───────────────────────────────────────────────────────────────

def test_create_script_intent_is_script_only_whatever_the_text():
    # "email" would make the text router load the workflow spec.
    sel = _sel("script.create", "write a script that emails the disk report")
    got = set(sel.sections)
    assert sel.intent == "script.create"
    assert {"script_conventions", "parameters", "gotchas_scripts"} <= got
    assert not got & {"workflow_shape", "email_node", "gotchas_workflows"}


def test_create_workflow_intent_adds_signalled_node_guides():
    plain = set(_sel("workflow.create", "nightly disk check").sections)
    assert "workflow_shape" in plain
    assert not plain & {"email_node", "decision_node"}
    mail = set(_sel("workflow.create", "nightly check, email me").sections)
    assert "email_node" in mail


def test_run_workflow_intent_in_execution():
    sel = _sel("workflow.run", "deploy", mode="execution")
    got = set(sel.sections)
    assert {"exec_workflow", "node_types", "vault", "runs"} <= got
    assert not got & {"exec_script", "workflow_shape"}


def test_investigate_intent_in_research():
    got = set(_sel("run.investigate", "the deploy", mode="research").sections)
    assert {"research_investigate", "runs", "node_types", "read_path"} <= got


def test_intent_wins_over_small_talk():
    sel = _sel("vault.find", "hey")
    assert sel.tier == ctx.TIER_FULL and "vault" in sel.sections


def test_intent_selection_never_carries_authoring_in_research():
    for name in ctx.INTENTS:
        resolved = ctx.resolve_intent(name, _allowed("research"))
        if resolved:
            sel = ctx.select_context("x", mode="research", intent=resolved)
            assert not set(sel.sections) & set(p.AUTHORING_SECTIONS)


def test_intent_selection_is_none_when_it_is_the_whole_prompt():
    sel = _sel("workflow.create", "if disk > 80 email me")
    full = ctx.full_sections("generation")
    if set(sel.sections) >= full:
        assert ctx.intent_selection(sel, mode="generation") is None
    narrow = _sel("script.create", "disk check")
    assert ctx.intent_selection(narrow, mode="generation") is narrow


def test_intent_is_sticky_for_later_typed_turns():
    history = [
        {"role": "user", "content": "nightly backup", "intent": "workflow.create"},
        {"role": "assistant", "content": "Which server?"},
    ]
    sel = ctx.select_context("the web one", mode="generation", history=history)
    assert sel.intent == ""
    assert {"workflow", "build"} <= set(sel.signals)
    assert "workflow_shape" in sel.sections


def test_intent_misses_still_count():
    sel = _sel("script.create", "disk check")
    assert ctx.context_misses(sel, ["create_workflow"]) == ("workflow_spec",)


# ── _plan_context ───────────────────────────────────────────────────────────

def _plan(intent, monkeypatch, *, switch="on", enabled=(), mode="generation"):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: switch)
    monkeypatch.setattr(chat, "enabled_narrowings", lambda: frozenset(enabled))
    full = p.get_system_prompt(mode=mode)
    return chat._plan_context(
        "disk check", mode=mode, panel="", history=[], customizations="",
        summary_text="", full_system_tokens=chat.count_tokens(full),
        tool_tokens=100,
        intent=ctx.resolve_intent(intent, _allowed(mode)),
    )


def test_intent_skips_the_rollout_list(monkeypatch):
    # No narrowing enabled at all — the intent still narrows.
    plan = _plan("script.create", monkeypatch, enabled=())
    assert plan.selection is not None and plan.selection.intent == "script.create"
    assert plan.sent_tokens < plan.full_tokens


def test_intent_respects_the_kill_switch(monkeypatch):
    assert _plan("script.create", monkeypatch, switch="off") is None


def test_intent_in_shadow_is_logged_not_sent(monkeypatch):
    plan = _plan("script.create", monkeypatch, switch="shadow")
    assert plan.selection is None and plan.router.intent == "script.create"


def test_ctx_line_names_the_intent(monkeypatch, caplog):
    import logging
    plan = _plan("script.create", monkeypatch)
    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._log_turn_end(
            thread_id="t1", rounds=1, tools_called=[], prompt_tokens=1,
            completion_tokens=1, total_tokens=2, provider="p", model="m",
            mode="generation", panel="",
            breakdown=chat._PromptBreakdown(1, 1, 1), plan=plan,
        )
    line = next(r.getMessage() for r in caplog.records
                if r.getMessage().startswith("CTX "))
    assert "intent=script.create" in line


# ── The streaming endpoint ──────────────────────────────────────────────────

class _IntentStream(_Stream):
    def run(self, content, *, mode="generation", panel="", intent=None):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from auth import AuthContext, require_auth

        app = FastAPI()
        app.include_router(chat.router)
        app.dependency_overrides[require_auth] = lambda: AuthContext(
            user_sub="u", raw_jwt="jwt", claims={},
        )
        body = {"content": content, "mode": mode, "panel": panel}
        if intent is not None:
            body["intent"] = intent
        resp = TestClient(app).post("/threads/t1/messages/stream/", json=body)
        assert resp.status_code == 200
        return resp.text


def test_stream_persists_and_uses_the_intent(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[{"content": "Here."}])
    s.run("write a disk check that emails", intent="script.create")
    user_post = s.posts[0]
    assert user_post["role"] == "user" and user_post["intent"] == "script.create"
    system = s.calls[0]["system"]
    assert "## 12. Script generation conventions" in system
    assert "## 2. Workflow JSON" not in system


def test_stream_drops_an_unusable_intent(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[{"content": "Ok."}])
    s.run("deploy", intent="workflow.run")          # generation: can't run
    assert "intent" not in s.posts[0]
    assert s.calls[0]["system"] == p.get_system_prompt(mode="generation")


def test_stream_intent_miss_escalates_and_holds_the_write(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[
        {"tool_calls": [_tool_call("c1", "create_workflow", {"name": "w"})]},
        {"tool_calls": [_tool_call("c2", "create_workflow", {"name": "w"})]},
        {"content": "Created."},
    ])
    s.run("disk check", intent="script.create")
    assert s.calls[1]["system"] == p.get_system_prompt(mode="generation")
    assert s.dispatched == ["create_workflow"]      # only the re-sent call


# ── Phase C: the intent's tool list ─────────────────────────────────────────

_READS = p.get_mode_allowed_tools("research")


def _tools(intent, message="disk check", *, mode="execution", panel="",
           history=None):
    allowed = _allowed(mode, panel)
    name = ctx.resolve_intent(intent, allowed)
    assert name, (intent, mode)
    return ctx.intent_tools(
        name, message, allowed=allowed, panel=panel, history=history,
    )


def test_intent_tools_are_reads_plus_the_intents_own():
    assert _tools("script.create") == _READS | {"create_script", "update_script"}
    assert _tools("script.run") == _READS | {"run_script"}
    assert _tools("workflow.run") == _READS | {
        "preview_workflow_run", "run_workflow", "rerun_workflow",
    }
    assert _tools("vault.find") == _READS


@pytest.mark.parametrize("mode", ["research", "generation", "execution"])
@pytest.mark.parametrize("panel", ["", "script_editor", "workflow_builder"])
def test_intent_tools_never_widen_access(mode, panel):
    allowed = _allowed(mode, panel)
    for name in ctx.INTENTS:
        if not ctx.resolve_intent(name, allowed):
            continue
        for message in ("x", "create and run it, then fix the workflow"):
            got = ctx.intent_tools(name, message, allowed=allowed, panel=panel)
            assert got is None or (got < set(allowed) and _READS & set(allowed) <= got)


def test_intent_tools_none_when_nothing_to_trim():
    # Research has only read tools; a workflow build in generation needs
    # every write tool.
    assert _tools("vault.find", mode="research") is None
    assert _tools("workflow.create", mode="generation") is None
    assert ctx.intent_tools("nope", "x", allowed=_allowed("execution")) is None


def test_message_signal_adds_tools():
    assert "run_script" in _tools("script.create", "write it and run it")
    assert "create_workflow" in _tools("script.create", "add it to my workflow")
    assert {"update_script", "rerun_workflow"} <= _tools(
        "run.investigate", "why did deploy fail? fix it",
    )
    assert "update_script" not in _tools("run.investigate", "why did it fail")


def test_sticky_history_signals_do_not_add_tools():
    # The intent's own stored signals ("build") must not hand writes back.
    history = [{"role": "user", "content": "x", "intent": "script.create"},
               {"role": "assistant", "content": "done"}]
    assert _tools("vault.find", "which servers", history=history) == _READS


def test_tools_called_in_history_stay_listed():
    history = [
        {"role": "user", "content": "run it"},
        {"role": "assistant", "content": "",
         "tool_calls": [_tool_call("c0", "run_script")]},
        {"role": "tool", "tool_call_id": "c0", "content": "{}"},
    ]
    assert "run_script" in _tools("vault.find", "servers", history=history)


def test_unlisted_call_is_a_miss(monkeypatch):
    # Tools only (no narrowed sections), so only the tool list can miss.
    plan = _plan("script.create", monkeypatch, mode="execution")
    plan = chat.replace(plan, selection=None, tools=_READS | {"create_script"})
    allowed = _allowed("execution")
    assert chat._escalation_misses(plan, ["list_scripts"], allowed_tools=allowed) == ()
    assert chat._escalation_misses(
        plan, ["run_script"], allowed_tools=allowed,
    ) == ("unlisted:run_script",)
    # A tool the mode doesn't allow at all isn't a miss — dispatch refuses it.
    assert chat._escalation_misses(
        plan, ["drop_database"], allowed_tools=allowed,
    ) == ()


def _plan_tools(intent, monkeypatch, *, switch="on", mode="execution"):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: switch)
    monkeypatch.setattr(chat, "enabled_narrowings", lambda: frozenset())
    allowed = _allowed(mode)
    full = p.get_system_prompt(mode=mode)
    return chat._plan_context(
        "disk check", mode=mode, panel="", history=[], customizations="",
        summary_text="", full_system_tokens=chat.count_tokens(full),
        tool_tokens=3000, intent=ctx.resolve_intent(intent, allowed),
        allowed_tools=allowed,
    )


def test_plan_narrows_tools_and_counts_them(monkeypatch):
    plan = _plan_tools("script.create", monkeypatch)
    assert plan.tools == _READS | {"create_script", "update_script"}
    assert 'picked "Create script"' in plan.system_prompt
    # Sent cost uses the real (smaller) schema size, not the 3000 passed in.
    assert plan.sent_tokens < plan.full_tokens - 3000 + 2000


def test_plan_in_shadow_logs_tools_but_sends_all(monkeypatch, caplog):
    import logging
    plan = _plan_tools("script.create", monkeypatch, switch="shadow")
    assert plan.tools is None and plan.router_tools is not None
    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._log_turn_end(
            thread_id="t1", rounds=1, tools_called=[], prompt_tokens=1,
            completion_tokens=1, total_tokens=2, provider="p", model="m",
            mode="execution", panel="",
            breakdown=chat._PromptBreakdown(1, 1, 1), plan=plan,
        )
    line = next(r.getMessage() for r in caplog.records
                if r.getMessage().startswith("CTX_SHADOW"))
    assert "tools=11/17" in line


def test_plan_tools_only_when_every_section_is_needed(monkeypatch):
    # Sections cover the whole prompt (selection None) — the tool list
    # still shrinks and the note rides on the full prompt.
    monkeypatch.setattr(chat, "intent_selection", lambda *a, **k: None)
    plan = _plan_tools("script.run", monkeypatch)
    assert plan.selection is None
    assert plan.tools == _READS | {"run_script"}
    assert 'picked "Run script"' in plan.tools_note


def test_stream_sends_the_intent_tools_and_note(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[{"content": "Here."}])
    s.run("disk check", mode="execution", intent="script.run")
    assert set(s.calls[0]["tools"]) == _READS | {"run_script"}
    assert 'picked "Run script"' in s.calls[0]["system"]


def test_stream_unlisted_call_escalates_and_holds_it(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[
        {"tool_calls": [_tool_call("c1", "run_script", {"script_id": "s"})]},
        {"tool_calls": [_tool_call("c2", "run_script", {"script_id": "s"})]},
        {"content": "Started."},
    ])
    s.run("disk check", mode="execution", intent="script.create")
    assert "run_script" not in s.calls[0]["tools"]
    # Round 2: full prompt (no note) and every tool of the mode.
    assert s.calls[1]["system"] == p.get_system_prompt(mode="execution")
    assert set(s.calls[1]["tools"]) == set(_allowed("execution"))
    assert s.dispatched == ["run_script"]           # only the re-sent call


def test_stream_without_intent_keeps_every_tool(monkeypatch):
    s = _IntentStream(monkeypatch, enabled=(), rounds=[{"content": "Ok."}])
    s.run("run my backup script", mode="execution")
    assert set(s.calls[0]["tools"]) == set(_allowed("execution"))


# ── Client mirror ───────────────────────────────────────────────────────────

def test_client_intent_list_matches_the_server():
    """client/src/components/Autobot/Chat/intents.ts mirrors INTENTS (ids and
    the modes that can use them). Skipped where the client isn't checked out
    (e.g. inside the autobot image)."""
    import re
    from pathlib import Path

    path = (Path(__file__).resolve().parents[2] / "client" / "src"
            / "components" / "Autobot" / "Chat" / "intents.ts")
    if not path.exists():
        pytest.skip("client source not available")
    text = path.read_text(encoding="utf-8")
    groups = {"BUILD": ("generation", "execution"),
              "READ": ("research", "generation", "execution"),
              "RUN": ("execution",)}
    found = list(re.finditer(
        r'id: "([a-z]+\.[a-z]+)", label: "([^"]+)".*?modes: (BUILD|READ|RUN)',
        text, re.S,
    ))
    client = {m.group(1): groups[m.group(3)] for m in found}
    assert set(client) == set(ctx.INTENTS)
    # The tool-list note quotes the label the user saw in the menu.
    for m in found:
        assert ctx.INTENTS[m.group(1)].label == m.group(2), m.group(1)
    for name, modes in client.items():
        usable = tuple(
            m for m in ("research", "generation", "execution")
            if ctx.resolve_intent(name, _allowed(m))
        )
        assert usable == modes, name
