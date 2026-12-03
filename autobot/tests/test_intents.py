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
    client = {
        m.group(1): groups[m.group(2)]
        for m in re.finditer(r'id: "([a-z]+\.[a-z]+)".*?modes: (BUILD|READ|RUN)',
                             text, re.S)
    }
    assert set(client) == set(ctx.INTENTS)
    for name, modes in client.items():
        usable = tuple(
            m for m in ("research", "generation", "execution")
            if ctx.resolve_intent(name, _allowed(m))
        )
        assert usable == modes, name
