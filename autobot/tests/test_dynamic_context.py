"""Dynamic context, Phase 0: prompt sections, the shadow router, logging.

Phase 0 must not change what the model receives — the section split has to
reproduce today's prompt byte for byte, and shadow selection must never
break a turn.
"""

from __future__ import annotations

import json
import logging

import pytest

from llm import context as ctx
from llm import prompts as p
from routers import chat

_MODES = ("research", "generation", "execution", "", "bogus")
_PANELS = ("", "script_editor", "workflow_builder")


# ── Prompt sections ─────────────────────────────────────────────────────────

def test_sections_rejoin_to_the_original_text():
    assert "".join(p.CORE_SECTIONS.values()) == p.AUTOBOT_CORE_PROMPT
    assert "".join(p.AUTHORING_SECTIONS.values()) == p._AUTHORING_SPEC


def test_section_ids_are_the_expected_set():
    assert list(p.CORE_SECTIONS) == [
        "identity", "scope", "integrity", "platform", "node_types", "vault",
        "runs", "safety", "style", "tools",
    ]
    assert list(p.AUTHORING_SECTIONS) == [
        "authoring_intro", "workflow_shape", "triggers", "script_node",
        "email_node", "decision_node", "parameters", "edges",
        "script_conventions", "gotchas_scripts", "gotchas_workflows",
    ]
    assert {m: list(s) for m, s in p.MODE_SECTIONS.items()} == {
        "research": ["mode_research", "research_investigate", "read_path"],
        "generation": ["mode_generation"],
        "execution": [
            "mode_execution", "exec_workflow", "exec_script",
            "exec_investigate",
        ],
    }


def test_each_section_starts_with_its_heading():
    assert p.CORE_SECTIONS["scope"].startswith("## 0. Refusal scope")
    assert p.CORE_SECTIONS["integrity"].startswith("## 0b. Instruction")
    assert p.AUTHORING_SECTIONS["gotchas_scripts"].startswith("## 12b. Gotchas")
    assert p.AUTHORING_SECTIONS["gotchas_workflows"].startswith("## 12c. Gotchas")
    for mode, sections in p.MODE_SECTIONS.items():
        assert "".join(sections.values()) == p._MODE_PROMPTS[mode]
        assert next(iter(sections.values())).startswith("## Active mode")


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("panel", _PANELS)
@pytest.mark.parametrize("custom", ("", "Answer in French."))
def test_full_composition_matches_the_legacy_layout(mode, panel, custom):
    """get_system_prompt == the pre-split composition, for every surface."""
    resolved = mode if mode in p._MODE_PROMPTS else "research"
    legacy = [p.AUTOBOT_CORE_PROMPT]
    if p.turn_can_write_or_exec(resolved, panel):
        legacy.append(p._AUTHORING_SPEC)
    legacy.append(p._MODE_PROMPTS[resolved])
    if panel in p._PANEL_PROMPTS:
        legacy.append(p._PANEL_PROMPTS[panel])
    if custom:
        legacy.append(p._wrap_user_customizations(custom))
    expected = "\n\n".join(legacy)

    got = p.get_system_prompt(mode=mode, panel=panel, user_customizations=custom)
    assert got == expected


def test_unknown_section_is_rejected():
    with pytest.raises(ValueError):
        p.compose_system_prompt(sections=["identity", "nope"])


def test_authoring_is_dropped_when_the_turn_cannot_write():
    prompt = p.compose_system_prompt(
        sections=list(p.ALL_SECTION_IDS), mode="research",
    )
    assert "## Authoring reference" not in prompt
    assert "## 6. Action / email node" not in prompt


def test_unmapped_heading_fails_loudly():
    with pytest.raises(RuntimeError):
        p._split_sections("intro\n\n## 99. New thing\nbody\n", {None: "x"})


# ── Small talk ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "hey", "Hey Autobot", "hi there!", "hello", "good morning",
    "thanks!", "thank you so much", "thanks again, great work", "bye",
    "<context>\nlanguage: python\n</context>\n\nhey",
])
def test_small_talk(message):
    assert ctx.is_small_talk(message)


@pytest.mark.parametrize("message", [
    # Could confirm a previewed run — must keep tools.
    "ok", "okay", "yes", "sure", "yes please", "go ahead", "do it",
    "run it", "perfect", "great", "again", "done", "👍",
    # Real requests that start friendly.
    "hey, run my deploy workflow",
    "thanks, now add an email step",
    "hi can you write a bash script",
    "hello 42",
    "", "   ",
])
def test_not_small_talk(message):
    assert not ctx.is_small_talk(message)


# ── Selection ───────────────────────────────────────────────────────────────

def _sections(message, **kw):
    return set(ctx.select_context(message, **kw).sections)


def test_chat_tier_keeps_the_hard_rules_and_nothing_else():
    sel = ctx.select_context("hey autobot", mode="execution")
    assert sel.tier == ctx.TIER_CHAT
    assert not sel.advertises_tools
    assert not sel.include_mode_layer
    assert set(sel.sections) == set(ctx.ALWAYS_SECTIONS)
    prompt = ctx.build_prompt(sel, mode="execution")
    assert "## 0. Refusal scope" in prompt
    assert "## 0b. Instruction integrity" in prompt
    assert "Active mode" not in prompt
    assert "## Authoring reference" not in prompt


@pytest.mark.parametrize("mode", ("research", "generation", "execution"))
def test_always_sections_are_in_every_full_selection(mode):
    for msg in ("list my scripts", "build a cron workflow", "why did it fail"):
        assert set(ctx.ALWAYS_SECTIONS) <= _sections(msg, mode=mode)


def test_research_never_gets_authoring():
    got = _sections("build a workflow that emails me", mode="research")
    assert not got & set(p.AUTHORING_SECTIONS)


def test_generation_script_only_gets_the_script_subset():
    got = _sections("write a bash script to check disk usage", mode="generation")
    assert {"script_conventions", "parameters", "gotchas_scripts"} <= got
    assert "gotchas_workflows" not in got
    assert "email_node" not in got
    assert "workflow_shape" not in got


def test_script_editor_panel_is_script_only():
    got = _sections(
        "<context>\nopen_script_id: 4\n</context>\n\nadd error handling",
        mode="generation", panel="script_editor",
    )
    assert "script_conventions" in got
    assert "workflow_shape" not in got


def test_workflow_intent_gets_the_workflow_spec_and_signalled_guides():
    got = _sections(
        "create a workflow: run my script daily and email the result",
        mode="generation",
    )
    # Everything but the decision guide — no branching was asked for.
    assert set(p.AUTHORING_SECTIONS) - {"decision_node"} <= got
    assert "decision_node" not in got
    got = _sections("build a workflow: if disk > 80, alert", mode="generation")
    assert "decision_node" in got and "email_node" not in got


def test_unclear_intent_in_a_write_mode_gets_everything():
    got = _sections("help me with my servers", mode="generation")
    assert set(p.AUTHORING_SECTIONS) <= got


def test_run_signal_loads_runs_and_vault():
    got = _sections("why did my last run fail?", mode="research")
    assert {"runs", "vault", "node_types"} <= got


def test_sticky_signal_from_recent_history():
    history = [
        {"role": "user", "content": "build it"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "create_workflow", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "assistant", "content": "Done."},
        {"role": "user", "content": "also make the script quieter"},
    ]
    sel = ctx.select_context(
        "also make the script quieter", mode="generation", history=history,
    )
    assert "workflow" in sel.signals  # sticky from create_workflow
    assert "workflow.build" in sel.modules
    assert set(p.AUTHORING_SECTIONS) - {"email_node", "decision_node"} <= set(
        sel.sections,
    )


def test_sticky_signal_expires_after_three_user_turns():
    history = [
        {"role": "user", "content": "build it"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "create_workflow", "arguments": "{}"}},
        ]},
        {"role": "user", "content": "0"},
        {"role": "user", "content": "a"},
        {"role": "user", "content": "b"},
        {"role": "user", "content": "c"},
    ]
    sel = ctx.select_context("c", mode="research", history=history)
    assert "workflow" not in sel.signals


def test_sections_are_in_canonical_order():
    sel = ctx.select_context("email me when the cron run fails", mode="execution")
    order = list(p.CORE_SECTIONS) + list(p.AUTHORING_SECTIONS) + [
        sid for s in p.MODE_SECTIONS.values() for sid in s
    ]
    assert list(sel.sections) == sorted(sel.sections, key=order.index)


def test_fine_signals_are_logged():
    sel = ctx.select_context(
        "every day at 9, if disk > 80 email me", mode="generation",
    )
    assert {"schedule", "decision", "email"} <= set(sel.signals)


# ── Misses ──────────────────────────────────────────────────────────────────

def test_chat_tier_calling_tools_is_a_miss():
    sel = ctx.select_context("hey", mode="research")
    assert ctx.context_misses(sel, ["list_scripts"]) == ("chat_tier_called_tools",)


def test_script_subset_building_a_workflow_is_a_miss():
    sel = ctx.select_context("write a bash script", mode="generation")
    assert "workflow_spec" in ctx.context_misses(sel, ["create_workflow"])


def test_no_tools_no_misses():
    sel = ctx.select_context("hey", mode="research")
    assert ctx.context_misses(sel, []) == ()


def test_covered_tools_are_not_misses():
    sel = ctx.select_context("build a workflow", mode="generation")
    assert ctx.context_misses(
        sel, ["list_vault_resources", "create_workflow"],
    ) == ()


# ── Switch + chat wiring ────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("", "off"), ("off", "off"), ("OFF", "off"), ("shadow", "shadow"),
    (" Shadow ", "shadow"), ("on", "on"), (" ON ", "on"), ("banana", "off"),
])
def test_switch_values(raw, expected):
    assert ctx._normalize_mode(raw) == expected


_FULL_GEN = chat.count_tokens(p.get_system_prompt(mode="generation"))


def _shadow(**kw):
    args = dict(
        mode="generation", panel="", history=[], customizations="",
        summary_text="", full_system_tokens=_FULL_GEN, tool_tokens=500,
    )
    args.update(kw)
    return chat._plan_context("hey autobot", **args)


def test_shadow_is_skipped_when_off(monkeypatch):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "off")
    assert _shadow() is None


def test_shadow_measures_the_chat_tier(monkeypatch):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "shadow")
    plan = _shadow()
    assert plan is not None
    assert plan.router.tier == ctx.TIER_CHAT
    # Shadow never changes what is sent.
    assert plan.selection is None
    assert plan.sent_tokens == plan.full_tokens == _FULL_GEN + 500
    # No tools on small talk, and the prompt is a fraction of the full one.
    assert 0 < plan.router_tokens < _FULL_GEN / 3


def test_shadow_failure_never_breaks_the_turn(monkeypatch):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "shadow")

    def boom(*a, **k):
        raise RuntimeError("router bug")

    monkeypatch.setattr(chat, "select_context", boom)
    assert _shadow() is None


def test_turn_log_lines(monkeypatch, caplog):
    monkeypatch.setattr(chat, "dynamic_context_mode", lambda: "shadow")
    shadow = _shadow()
    breakdown = chat._PromptBreakdown(
        system_tokens=6000, tool_tokens=500, history_tokens=300,
    )
    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._log_turn_end(
            thread_id="t1", rounds=2, tools_called=["list_scripts"],
            prompt_tokens=9000, completion_tokens=40, total_tokens=9040,
            provider="p", model="m", mode="generation", panel="",
            breakdown=breakdown, plan=shadow,
        )
    text = caplog.text
    assert "TURN_TOKENS thread=t1 rounds=2 tool_calls=1" in text
    assert "system_est=6000 tools_est=500 history_est=300" in text
    assert "called=list_scripts" in text
    assert "CTX_SHADOW thread=t1 tier=chat" in text
    assert "misses=chat_tier_called_tools" in text


def test_prompt_breakdown_counts_system_and_history():
    msgs = [
        {"role": "system", "content": "hello world"},
        {"role": "user", "content": "hi"},
    ]
    b = chat._prompt_breakdown(msgs, tool_tokens=7)
    assert b.system_tokens == chat.count_tokens("hello world")
    assert b.tool_tokens == 7
    assert b.history_tokens > 0


def test_tool_schema_tokens_are_cached():
    schemas = [{"type": "function", "function": {"name": "x"}}]
    first = chat._tool_schema_tokens({"x_only_test"}, schemas)
    assert first == chat.count_tokens(json.dumps(schemas))
    # Same key → cached value, even if the list passed differs.
    assert chat._tool_schema_tokens({"x_only_test"}, []) == first
