"""Dynamic context, Phase A: named modules, finer sections, node-guide misses.

Guarantees under test:
  • every prompt section belongs to a module; modules pull in what they need;
  • selecting every section reproduces today's prompt byte for byte, for every
    mode and panel (so a narrowing that's off can't change anything);
  • the finer pieces (email / decision guides, the execution and research
    layer parts) are only dropped when the turn clearly doesn't need them,
    and their misses are detected.
"""

from __future__ import annotations

import json

import pytest

from llm import context as ctx
from llm import prompts as p

_MODES = ("research", "generation", "execution", "", "bogus")
_PANELS = ("", "script_editor", "workflow_builder")


def _sel(message, *, mode="generation", panel="", history=None):
    return ctx.select_context(message, mode=mode, panel=panel, history=history)


def _narrow(message, enabled, *, mode="generation", panel="", history=None):
    return ctx.narrow_selection(
        _sel(message, mode=mode, panel=panel, history=history),
        enabled=frozenset(enabled), mode=mode, panel=panel,
    )


# ── Modules ─────────────────────────────────────────────────────────────────

def test_every_section_is_in_a_module():
    named = {s for m in ctx.MODULES.values() for s in m.sections}
    assert named == set(p.ALL_SECTION_IDS)


def test_requires_are_expanded():
    got = ctx.expand_modules(["workflow.email"])
    assert {"workflow.email", "workflow.build", "workflow.read", "vault",
            "script.build", "params"} <= set(got)
    assert set(ctx.expand_modules(["exec.script"])) == {
        "exec.script", "vault", "runs",
    }


def test_unknown_module_is_rejected():
    with pytest.raises(ValueError):
        ctx.expand_modules(["nope"])


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("panel", _PANELS)
def test_all_sections_reproduce_the_full_prompt(mode, panel):
    every = ctx.full_sections(mode, panel)
    assert p.compose_system_prompt(
        sections=every, mode=mode, panel=panel,
    ) == p.get_system_prompt(mode=mode, panel=panel)


def test_mode_layer_keeps_its_intro():
    prompt = p.compose_system_prompt(
        sections=list(ctx.ALWAYS_SECTIONS), mode="execution",
    )
    assert "## Active mode: EXECUTION" in prompt
    assert "Secrets (non-negotiable)" in prompt
    assert "## Workflow run checklist" not in prompt
    # Another mode's sections are ignored, not an error.
    prompt = p.compose_system_prompt(
        sections=["identity", "exec_script"], mode="research",
    )
    assert "## Script runs" not in prompt


# ── Workflow node guides ────────────────────────────────────────────────────

def test_workflow_build_without_email_or_branches_skips_their_guides():
    got = set(_sel("build a workflow that runs my disk script nightly").sections)
    assert {"workflow_shape", "triggers", "script_node", "edges",
            "gotchas_workflows"} <= got
    assert not got & {"email_node", "decision_node"}


def test_signalled_guides_are_included():
    assert "email_node" in _sel("workflow that emails me the result").sections
    assert "decision_node" in _sel(
        "workflow: if the disk is over 80 restart nginx",
    ).sections


def test_unclear_intent_still_gets_every_guide():
    got = set(_sel("help me automate my servers").sections)
    assert set(p.AUTHORING_SECTIONS) <= got


def test_recently_read_email_workflow_keeps_the_email_guide():
    history = [
        {"role": "user", "content": "show my nightly workflow"},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "read_workflow", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({
            "nodes": [{"type": "action", "data": {"type": "email"}}],
        })},
        {"role": "assistant", "content": "It emails you at 02:00."},
    ]
    sel = _sel("move it to 9am", history=history)
    assert "email" in sel.signals
    assert "email_node" in sel.sections


@pytest.mark.parametrize("text,kinds", [
    ('{"type": "email"}', {"email"}),
    ('{"type":"decision"}', {"decision"}),
    ('{\\"type\\": \\"email\\"}', {"email"}),           # JSON inside a string
    ('{"type": "action", "data": {"type": "script"}}', set()),
    ("", set()),
])
def test_workflow_node_kinds(text, kinds):
    assert ctx.workflow_node_kinds(text) == frozenset(kinds)


def test_write_call_node_kinds_only_reads_workflow_writes():
    args = json.dumps({"nodes": [{"type": "decision"}]})
    calls = [
        {"function": {"name": "create_workflow", "arguments": args}},
        {"function": {"name": "create_script",
                      "arguments": json.dumps({"content": '"type": "email"'})}},
    ]
    assert ctx.write_call_node_kinds(calls) == frozenset({"decision"})


def test_node_kind_misses():
    sel = _sel("build a workflow that runs nightly")
    assert ctx.context_misses(
        sel, ["create_workflow"], node_kinds={"email"},
    ) == ("email_node",)
    # A read alone (no tool name) still counts.
    assert ctx.context_misses(sel, [], node_kinds={"decision"}) == (
        "decision_node",
    )
    # Research has no authoring at all — nothing to miss.
    research = _sel("show my nightly workflow", mode="research")
    assert ctx.context_misses(research, [], node_kinds={"email"}) == ()


# ── Execution / research layers ─────────────────────────────────────────────

def test_execution_script_run_skips_the_workflow_checklist():
    got = set(_sel("run my backup script on server one", mode="execution").sections)
    assert "exec_script" in got and "exec_workflow" not in got
    assert {"vault", "runs"} <= got


def test_execution_workflow_run_skips_the_script_part():
    got = set(_sel("run my deploy workflow", mode="execution").sections)
    assert "exec_workflow" in got and "exec_script" not in got
    assert {"node_types", "vault", "runs"} <= got


def test_execution_unclear_gets_both_run_parts():
    got = set(_sel("yes", mode="execution").sections)
    assert {"exec_workflow", "exec_script"} <= got


def test_execution_confirmation_after_preview_keeps_the_workflow_checklist():
    history = [
        {"role": "user", "content": "run deploy"},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "preview_workflow_run", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "assistant", "content": "Ready. Run it?"},
    ]
    got = set(_sel("yes", mode="execution", history=history).sections)
    assert "exec_workflow" in got


def test_investigation_part_follows_failure_signals_and_recent_runs():
    assert "exec_investigate" in _sel(
        "why did my deploy fail?", mode="execution",
    ).sections
    assert "exec_investigate" not in _sel(
        "run my deploy workflow", mode="execution",
    ).sections
    history = [
        {"role": "user", "content": "run deploy"},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "get_workflow_run", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "assistant", "content": "Node 2 failed. Investigate?"},
    ]
    assert "exec_investigate" in _sel(
        "yes", mode="execution", history=history,
    ).sections


def test_research_investigation_part():
    assert "research_investigate" in _sel(
        "why did my last run fail?", mode="research",
    ).sections
    assert "research_investigate" not in _sel(
        "list my scripts", mode="research",
    ).sections


def test_generation_never_carries_another_modes_sections():
    got = set(_sel("why did my run fail? fix the script", mode="generation").sections)
    assert not got & (p.ALL_MODE_SECTION_IDS - {"mode_generation"})


def test_mode_layer_misses():
    sel = _sel("run my backup script on server one", mode="execution")
    assert ctx.context_misses(sel, ["run_workflow"]) == ("exec_workflow",)
    assert ctx.context_misses(sel, ["read_run_logs"]) == ("investigate",)
    assert ctx.context_misses(sel, ["run_script"]) == ()
    # In research the run tools don't exist; nothing to miss for them.
    research = _sel("list my scripts", mode="research")
    assert ctx.context_misses(research, ["run_workflow"]) == ("node_types",)


# ── Narrowings ──────────────────────────────────────────────────────────────

def test_workflow_narrowing_alone_drops_only_node_guides():
    sel = _narrow("build a workflow that runs nightly", {"workflow"})
    assert sel is not None
    full = ctx.full_sections("generation")
    assert full - set(sel.sections) == {"email_node", "decision_node"}


def test_script_narrowing_without_workflow_narrowing_is_unchanged():
    sel = _narrow("write a bash script", {"script"})
    assert not set(sel.sections) & {
        "workflow_shape", "email_node", "decision_node", "gotchas_workflows",
    }
    assert _narrow("build a workflow that runs nightly", {"script"}) is None


def test_mode_narrowing_alone():
    sel = _narrow("run my backup script on server one", {"mode"}, mode="execution")
    assert sel is not None
    full = ctx.full_sections("execution")
    # A pure run: also no authoring spec (the run-only cut).
    assert full - set(sel.sections) == {
        "exec_workflow", "exec_investigate", *p.AUTHORING_SECTIONS,
    }


def test_mode_narrowing_disabled_puts_the_layer_back():
    sel = _narrow(
        "run my backup script on server one", {"reference"}, mode="execution",
    )
    if sel is not None:
        assert {"exec_workflow", "exec_investigate"} <= set(sel.sections)


@pytest.mark.parametrize("mode", ("research", "generation", "execution"))
def test_only_chat_enabled_changes_nothing_but_small_talk(mode):
    for msg in ("write a bash script", "run my deploy workflow",
                "why did it fail", "build a workflow that emails me", "yes"):
        assert _narrow(msg, {"chat"}, mode=mode) is None


def test_selection_carries_modules_for_the_log():
    sel = _sel("run my backup script on server one", mode="execution")
    assert "exec.script" in sel.modules and "exec.workflow" not in sel.modules
    assert _sel("hey").modules == ("base",)


# ── Execution: run-only turns ───────────────────────────────────────────────

def test_execution_run_only_turn_has_no_authoring():
    sel = _sel("run my deploy workflow", mode="execution")
    assert not set(sel.sections) & set(p.AUTHORING_SECTIONS)
    assert ctx.is_run_only(sel.signals, mode="execution")


@pytest.mark.parametrize("msg", [
    "fix the script and rerun it",
    "why did my deploy fail?",
    "update the cron and run it",
    "yes",                      # unclear — keeps everything
])
def test_execution_turns_that_may_write_keep_authoring(msg):
    sel = _sel(msg, mode="execution")
    assert not ctx.is_run_only(sel.signals, mode="execution")
    assert set(sel.sections) & set(p.AUTHORING_SECTIONS)


def test_run_only_is_execution_only():
    sel = _sel("run my deploy workflow", mode="generation")
    assert not ctx.is_run_only(sel.signals, mode="generation")
    assert "workflow_shape" in sel.sections


def test_run_only_fix_escalates():
    sel = _sel("run my deploy workflow", mode="execution")
    assert ctx.context_misses(sel, ["update_script"]) == ("script_spec",)


def test_mode_narrowing_disabled_puts_authoring_back():
    sel = _narrow("run my deploy workflow", {"reference", "script"},
                  mode="execution")
    assert sel is None or "workflow_shape" in sel.sections
    sel = _narrow("run my deploy workflow", {"workflow"}, mode="execution")
    # Authoring back, shaped by the enabled "workflow" narrowing.
    assert sel is not None
    assert "workflow_shape" in sel.sections
    assert "email_node" not in sel.sections
