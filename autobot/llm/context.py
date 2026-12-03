"""Dynamic context selection: which prompt sections a turn needs.

`AUTOBOT_DYNAMIC_CONTEXT`:
  • shadow — the selection is computed and logged, but the model still
    receives the full prompt. Comparing the logged selection with the tools
    the model actually called (`context_misses`) shows where the rules would
    have left something out, before any user sees a difference.
  • on — the narrowings enabled in `AUTOBOT_DYNAMIC_TIERS` are sent
    (`narrow_selection`); anything not enabled is put back, so each kind of
    narrowing rolls out on its own. routers/chat.py switches a turn back to
    the full prompt the moment the model reaches for something whose
    section was left out.

The prompt's sections are grouped into named MODULES (`MODULES`), each with
the modules it depends on — a workflow build always brings the vault and
node-type reference, a script run the vault and runs reference. The router
picks modules from deterministic signals (no LLM call, no I/O); a turn gets
the sections of the picked modules and everything they require.

Rules are conservative: when the intent is unclear, a turn gets what it gets
today (a write-capable turn the whole authoring spec, an execution turn the
whole execution layer). Two tiers:
  • "chat" — pure small talk ("hey", "thanks"): only the always-on sections
    (identity, scope, integrity, safety, style), no mode layer, no tools.
  • "full" — everything else: modules picked by signal.

Security invariant: selection only ever NARROWS what the prompt carries.
Tool access is still decided by the mode∩panel floor in routers/chat.py, and
`compose_system_prompt` drops authoring sections from turns that can't write.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from llm.prompts import (
    ALL_MODE_SECTION_IDS,
    ALL_SECTION_IDS,
    AUTHORING_SECTIONS,
    CORE_SECTIONS,
    MODE_SECTIONS,
    compose_system_prompt,
    get_mode_allowed_tools,
    resolve_mode,
    turn_can_write_or_exec,
)
from llm.mentions import MENTION_SIGNALS
from settings import get_settings

logger = logging.getLogger(__name__)

TIER_CHAT = "chat"
TIER_FULL = "full"

# Sent on every tier — identity and the hard rules never depend on routing.
ALWAYS_SECTIONS: tuple[str, ...] = (
    "identity", "scope", "integrity", "safety", "style",
)

# How many earlier user turns count as "recent" for sticky signals. A module
# is added the moment it's needed but dropped only after this many turns
# without it, so sections don't flip on and off (each flip re-sends the
# whole history uncached on providers with prefix caching).
_STICKY_TURNS = 3


# ── Modules ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Module:
    sections: tuple[str, ...]
    requires: tuple[str, ...] = ()


# Order is canonical (used for logs). Mode-layer sections of other modes are
# harmless: a turn only ever gets its own mode's sections.
MODULES: dict[str, Module] = {
    # Identity + hard rules — the whole chat tier.
    "base": Module(ALWAYS_SECTIONS),
    # Every full-tier turn: platform overview, tool rules, the mode's intro.
    "core": Module(
        ("platform", "tools",
         "mode_research", "mode_generation", "mode_execution"),
        requires=("base",),
    ),
    # Reading workflows: node types (+ research's read-path facts).
    "workflow.read": Module(("node_types", "read_path")),
    "vault": Module(("vault",)),
    "runs": Module(("runs",)),
    # Shared by every build: parameters/templating + script/edit gotchas.
    "params": Module(("authoring_intro", "parameters", "gotchas_scripts")),
    "script.build": Module(("script_conventions",), requires=("params",)),
    "workflow.build": Module(
        ("workflow_shape", "triggers", "script_node", "edges",
         "gotchas_workflows"),
        # A workflow build usually writes its scripts too.
        requires=("workflow.read", "vault", "script.build"),
    ),
    "workflow.email": Module(("email_node",), requires=("workflow.build",)),
    "workflow.decision": Module(
        ("decision_node",), requires=("workflow.build",),
    ),
    # Execution mode.
    "exec.workflow": Module(
        ("exec_workflow",), requires=("workflow.read", "vault", "runs"),
    ),
    "exec.script": Module(("exec_script",), requires=("vault", "runs")),
    # Failure investigation (research or execution flavour).
    "investigate": Module(
        ("research_investigate", "exec_investigate"),
        requires=("runs", "workflow.read"),
    ),
}


def _check_modules() -> None:
    """Every section belongs to a module and every module names real ones —
    a new prompt section can't silently fall out of routing."""
    named = {s for m in MODULES.values() for s in m.sections}
    unknown = named - ALL_SECTION_IDS
    orphans = ALL_SECTION_IDS - named
    bad_reqs = {r for m in MODULES.values() for r in m.requires} - set(MODULES)
    if unknown or orphans or bad_reqs:
        raise RuntimeError(
            f"Context modules out of sync with prompt sections: "
            f"unknown={sorted(unknown)} orphans={sorted(orphans)} "
            f"bad_requires={sorted(bad_reqs)}"
        )


_check_modules()


def expand_modules(names: Iterable[str]) -> tuple[str, ...]:
    """`names` plus everything they require, in canonical order."""
    seen: set[str] = set()
    stack = list(names)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        if name not in MODULES:
            raise ValueError(f"Unknown context module: {name!r}")
        seen.add(name)
        stack.extend(MODULES[name].requires)
    return tuple(m for m in MODULES if m in seen)


def module_sections(names: Iterable[str]) -> frozenset[str]:
    return frozenset(
        s for m in expand_modules(names) for s in MODULES[m].sections
    )


@dataclass(frozen=True)
class ContextSelection:
    tier: str
    sections: tuple[str, ...]
    include_mode_layer: bool
    # Why: intent signals from the message, panel and recent history.
    signals: tuple[str, ...]
    # The router's module pick (expanded), for logs.
    modules: tuple[str, ...] = ()
    # The surface the selection was made for — decides which sections exist
    # at all (`full_sections`), so misses only count real omissions.
    mode: str = ""
    panel: str = ""
    # The composer intent that picked the modules ("" = routed from text).
    intent: str = ""

    @property
    def advertises_tools(self) -> bool:
        return self.tier != TIER_CHAT


# ── Signals ─────────────────────────────────────────────────────────────────

# Coarse signals drive which modules a turn gets.
_COARSE_PATTERNS: dict[str, re.Pattern[str]] = {
    "workflow": re.compile(
        r"\b(workflows?|nodes?|triggers?|webhooks?|cron\w*|schedul\w*|"
        r"e-?mails?|smtp|decisions?|branch\w*|conditions?|pipelines?|dag|"
        r"edges?|steps?|open_workflow_id)\b"
    ),
    "script": re.compile(
        r"\b(scripts?|bash|shell|sh|powershell|pwsh|python|code|"
        r"open_script_id)\b|\.(py|sh|ps1)\b"
    ),
    "run": re.compile(
        r"\b(run|runs|ran|running|rerun|re-run|execut\w*|fail\w*|errors?|"
        r"exit\s*codes?|logs?|stderr|stdout|status|histor(y|ies)|why|"
        r"broke\w*|crash\w*)\b"
    ),
    "vault": re.compile(
        r"\b(vaults?|servers?|credentials?|hosts?|ssh|winrm|vms?|machines?|"
        r"passwords?|secrets?)\b"
    ),
}
_COARSE: frozenset[str] = frozenset(_COARSE_PATTERNS)

# Fine signals: email / decision / investigate pick optional modules; the
# rest are logged only.
_FINE_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"\b(e-?mails?|smtp|mail|notify|notification)\b"),
    "schedule": re.compile(
        r"\b(cron\w*|schedul\w*|every|daily|hourly|weekly|nightly)\b"
    ),
    "http": re.compile(r"\b(webhooks?|http|curl|endpoint)\b"),
    "decision": re.compile(
        r"\b(if|else|decisions?|branch\w*|conditions?|thresholds?)\b"
    ),
    "params": re.compile(r"\b(param\w*|inputs?|variables?)\b|\{\{"),
    "investigate": re.compile(
        r"\b(fail\w*|errors?|broke\w*|broken|crash\w*|why|logs?|stderr|"
        r"stdout|exit\s*codes?|debug\w*|investigat\w*|diagnos\w*|fix\w*|"
        r"wrong|issues?|problems?)\b"
    ),
    # Asks to create or change something (vs. only run / look).
    "build": re.compile(
        r"\b(create\w*|build\w*|make|write|add\w*|edit\w*|updat\w*|chang\w*|"
        r"modif\w*|fix\w*|generat\w*|new|renam\w*|remov\w*|delet\w*|"
        r"set\s*up|setup|convert\w*|turn\s+it\s+into)\b"
    ),
}

_PANEL_SIGNALS: dict[str, str] = {
    "script_editor": "script",
    "workflow_builder": "workflow",
}

# Tool called in recent history → signals it implies (sticky context: "now
# add an email step" right after a workflow build, "yes" after an offer to
# investigate a failed run).
_TOOL_SIGNALS: dict[str, tuple[str, ...]] = {
    "list_workflows": ("workflow",),
    "read_workflow": ("workflow",),
    "create_workflow": ("workflow", "build"),
    "update_workflow": ("workflow", "build"),
    "preview_workflow_run": ("workflow", "run"),
    "run_workflow": ("workflow", "run", "investigate"),
    "rerun_workflow": ("workflow", "run", "investigate"),
    "list_scripts": ("script",),
    "read_script": ("script",),
    "create_script": ("script", "build"),
    "update_script": ("script", "build"),
    "run_script": ("script", "run", "vault", "investigate"),
    "get_execution_histories": ("run",),
    "get_workflow_run": ("run", "investigate"),
    "get_script_run": ("run", "investigate"),
    "read_run_logs": ("run", "investigate"),
    "list_vault_resources": ("vault",),
}

_CONTEXT_BLOCK_RE = re.compile(r"<context>.*?</context>", re.DOTALL)

# Workflow node kinds that have their own prompt section. Matched on raw
# JSON text (tool arguments, tool results), escaped or not: an action
# node's `"type": "email"`, a decision node's `"type": "decision"`.
_NODE_KIND_RES: dict[str, re.Pattern[str]] = {
    kind: re.compile(rf'\\?"type\\?"\s*:\s*\\?"{kind}\\?"')
    for kind in ("email", "decision")
}
_WORKFLOW_WRITE_TOOLS: frozenset[str] = frozenset({
    "create_workflow", "update_workflow",
})


def workflow_node_kinds(text: str) -> frozenset[str]:
    """Email / decision nodes present in a workflow JSON text."""
    if not text:
        return frozenset()
    return frozenset(k for k, rx in _NODE_KIND_RES.items() if rx.search(text))


def write_call_node_kinds(tool_calls: list[Any]) -> frozenset[str]:
    """Node kinds a round's create/update_workflow calls are writing."""
    kinds: set[str] = set()
    for tc in tool_calls or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        if fn.get("name") in _WORKFLOW_WRITE_TOOLS:
            args = fn.get("arguments")
            kinds |= workflow_node_kinds(
                args if isinstance(args, str) else repr(args)
            )
    return frozenset(kinds)


def _tool_names(message: dict[str, Any]) -> list[str]:
    names = []
    for tc in message.get("tool_calls") or []:
        if isinstance(tc, dict):
            name = (tc.get("function") or {}).get("name")
            if isinstance(name, str):
                names.append(name)
    return names


def _recent_messages(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Messages from the last `_STICKY_TURNS` user turns of history."""
    out: list[dict[str, Any]] = []
    user_turns = 0
    for m in reversed(history):
        if m.get("role") == "user":
            user_turns += 1
            if user_turns > _STICKY_TURNS:
                break
        out.append(m)
    return out


def _recent_tool_names(history: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for m in _recent_messages(history):
        if m.get("role") == "assistant":
            names.extend(_tool_names(m))
    return names


def _recent_node_kinds(history: list[dict[str, Any]]) -> frozenset[str]:
    """Email / decision nodes the recent turns read or wrote — the turn
    after "show me my workflow" may well edit those nodes."""
    kinds: set[str] = set()
    for m in _recent_messages(history):
        if m.get("role") == "tool":
            content = m.get("content")
            if isinstance(content, str):
                kinds |= workflow_node_kinds(content)
        elif m.get("role") == "assistant":
            kinds |= write_call_node_kinds(m.get("tool_calls") or [])
    return frozenset(kinds)


def _mention_signals(kinds: Iterable[str]) -> set[str]:
    return {MENTION_SIGNALS[k] for k in kinds if k in MENTION_SIGNALS}


def _recent_mention_signals(history: list[dict[str, Any]]) -> set[str]:
    """Signals of resources "@"-mentioned in the recent user turns (sticky:
    "now run it" after "@deploy-db explain this")."""
    found: set[str] = set()
    for m in _recent_messages(history):
        if m.get("role") == "user":
            found |= _mention_signals(
                x.get("kind") for x in m.get("mentions") or []
                if isinstance(x, dict)
            )
    return found


def detect_signals(
    message: str, *, panel: str = "", history: list[dict[str, Any]] | None = None,
    mention_kinds: Iterable[str] = (),
) -> tuple[str, ...]:
    """Coarse + fine intent signals, sorted (stable for logs).

    `mention_kinds`: kinds of the resources "@"-mentioned in this message.
    """
    text = (message or "").lower()
    found: set[str] = _mention_signals(mention_kinds)
    for name, pattern in _COARSE_PATTERNS.items():
        if pattern.search(text):
            found.add(name)
    for name, pattern in _FINE_PATTERNS.items():
        if pattern.search(text):
            found.add(name)
    panel_signal = _PANEL_SIGNALS.get((panel or "").strip().lower())
    if panel_signal:
        found.add(panel_signal)
    for tool in _recent_tool_names(history or []):
        found.update(_TOOL_SIGNALS.get(tool, ()))
    found |= _recent_node_kinds(history or [])
    found |= _intent_signals(history or [])
    found |= _recent_mention_signals(history or [])
    return tuple(sorted(found))


# ── Small talk ──────────────────────────────────────────────────────────────
#
# A message is small talk only if EVERY word is in this vocabulary. It
# deliberately leaves out words that can answer a question or confirm an
# action — "ok", "yes", "sure", "go", "do", "please", "run" — because after a
# run preview "ok" means "run it", and that turn needs its tools.

_SMALLTALK_WORDS: frozenset[str] = frozenset({
    "hi", "hii", "hiya", "hello", "helo", "hey", "heya", "heyy", "yo", "sup",
    "hola", "namaste", "greetings", "howdy", "gm",
    "good", "morning", "afternoon", "evening", "night", "day",
    "there", "autobot", "bot", "buddy", "friend", "dear", "all",
    "thanks", "thank", "thx", "ty", "cheers", "appreciate", "appreciated",
    "it", "you", "u", "so", "much", "a", "lot", "again", "very", "for", "the",
    "and",
    "how", "are", "r", "doing", "is", "everything", "whats", "what's", "up",
    "nice", "great", "awesome", "cool", "amazing", "excellent",
    "work", "job",
    "to", "meet", "see", "glad", "happy",
    "bye", "goodbye", "later", "cya", "welcome",
    "lol", "haha", "wow",
})
# ...and at least one word must be an unambiguous greeting / thanks / goodbye.
# "great" or "again" alone can mean "carry on", so they don't count.
_SMALLTALK_ANCHORS: frozenset[str] = frozenset({
    "hi", "hii", "hiya", "hello", "helo", "hey", "heya", "heyy", "yo", "sup",
    "hola", "namaste", "greetings", "howdy", "gm",
    "morning", "afternoon", "evening", "night",
    "thanks", "thank", "thx", "ty", "cheers", "appreciate", "appreciated",
    "bye", "goodbye", "cya",
})
_SMALLTALK_MAX_CHARS = 80
_SMALLTALK_MAX_WORDS = 10
_WORD_RE = re.compile(r"[a-z']+")


def is_small_talk(message: str) -> bool:
    text = _CONTEXT_BLOCK_RE.sub(" ", message or "").strip().lower()
    if not text or len(text) > _SMALLTALK_MAX_CHARS:
        return False
    # Anything that isn't letters, spaces or light punctuation (digits, ids,
    # code, emoji like 👍 that can mean "yes") is not small talk.
    if re.search(r"[^a-z'\s!.,?~-]", text):
        return False
    words = _WORD_RE.findall(text)
    if not words or len(words) > _SMALLTALK_MAX_WORDS:
        return False
    return (
        all(w in _SMALLTALK_WORDS for w in words)
        and any(w in _SMALLTALK_ANCHORS for w in words)
    )


# ── Selection ───────────────────────────────────────────────────────────────

def is_run_only(signals: Iterable[str], *, mode: str = "") -> bool:
    """An execution turn that only runs / watches something.

    It gets no authoring spec: nothing in it builds or changes, and a fix
    later in the turn escalates before the write runs. Unclear turns ("yes",
    "go on") don't count — they keep everything.
    """
    has = set(signals)
    return (
        resolve_mode(mode) == "execution"
        and bool(has & _COARSE)
        and not has & {"build", "investigate"}
    )


def route_modules(
    signals: Iterable[str], *, mode: str = "", panel: str = "",
    run_only_rule: bool = True,
) -> tuple[str, ...]:
    """Modules a full-tier turn needs, from its signals. Pure function.

    `run_only_rule=False` gives the pick without the execution run-only cut
    (what a disabled "mode" narrowing puts back).
    """
    has = set(signals)
    resolved = resolve_mode(mode)
    can_write = turn_can_write_or_exec(mode, panel)
    if run_only_rule and is_run_only(has, mode=mode):
        can_write = False
    picked = {"base", "core"}

    if has & {"workflow", "run"} or can_write:
        picked.add("workflow.read")
    if has & {"vault", "run"} or can_write:
        picked.add("vault")
    if "run" in has or resolved == "execution":
        picked.add("runs")

    if can_write:
        script_only = (
            ("script" in has and "workflow" not in has)
            or (panel or "").strip().lower() == "script_editor"
        )
        if script_only:
            picked.add("script.build")
        else:
            # Workflow intent OR unclear intent: the workflow spec. The
            # email / decision node guides only when they're signalled —
            # or when it isn't even clear this is about a workflow.
            picked.add("workflow.build")
            explicit = "workflow" in has
            if "email" in has or not explicit:
                picked.add("workflow.email")
            if "decision" in has or not explicit:
                picked.add("workflow.decision")

    if resolved == "execution":
        wf, sc = "workflow" in has, "script" in has
        if wf or not sc:
            picked.add("exec.workflow")
        if sc or not wf:
            picked.add("exec.script")
    # Not on unclear turns: "yes" after an offer to investigate carries the
    # signal from the run tools in history, and a read_run_logs call the
    # prompt didn't cover escalates (reads aren't held back).
    if resolved in ("execution", "research") and "investigate" in has:
        picked.add("investigate")

    return expand_modules(picked)


# ── Intents ("/" menu in the chat composer) ─────────────────────────────────
#
# An intent is the user saying what the turn is about, so the prompt doesn't
# have to be guessed from keywords. It picks prompt sections and trims the
# ADVERTISED tool list to what the pick needs (`intent_tools`); tool access
# stays the mode∩panel floor. Misses still escalate — a section left out, or
# a call to an allowed tool that wasn't listed — so a wrong pick costs a
# round, never a wrong write. An intent whose tool the turn can't use (e.g.
# Run in Generation mode) is ignored and the turn is routed from the text.


@dataclass(frozen=True)
class Intent:
    # As the composer menu shows it (client intents.ts).
    label: str
    modules: tuple[str, ...]
    # Signals the intent stands for. Added to the turn's signals (and, via
    # the stored message, to the next few turns' sticky signals).
    signals: tuple[str, ...]
    # The tool the intent is about — must be callable this turn.
    tool: str
    # Optional modules a message signal can add (an "email me" in a
    # Create-workflow message still loads the email guide).
    addons: tuple[tuple[str, str], ...] = ()
    # Write / run tools the turn advertises besides the read tools, which
    # are always sent (see `intent_tools`).
    tools: tuple[str, ...] = ()
    # Write / run tools a signal in the message itself adds ("…and run it"
    # in a Create-script message keeps `run_script`).
    tool_addons: tuple[tuple[str, tuple[str, ...]], ...] = ()


_WORKFLOW_ADDONS = (("email", "workflow.email"), ("decision", "workflow.decision"))
_RUN_ADDONS = (("investigate", "investigate"),)

_SCRIPT_WRITES = ("create_script", "update_script")
_WORKFLOW_WRITES = ("create_workflow", "update_workflow")
# A workflow build often writes the scripts it runs, too.
_ALL_WRITES = _SCRIPT_WRITES + _WORKFLOW_WRITES
_WORKFLOW_RUNS = ("preview_workflow_run", "run_workflow", "rerun_workflow")
_SCRIPT_RUNS = ("run_script",)

INTENTS: dict[str, Intent] = {
    "workflow.create": Intent(
        "Create workflow", ("workflow.build",), ("workflow", "build"),
        "create_workflow", _WORKFLOW_ADDONS,
        tools=_ALL_WRITES, tool_addons=(("run", _WORKFLOW_RUNS),),
    ),
    "workflow.update": Intent(
        "Update workflow", ("workflow.build",), ("workflow", "build"),
        "update_workflow", _WORKFLOW_ADDONS,
        tools=_ALL_WRITES, tool_addons=(("run", _WORKFLOW_RUNS),),
    ),
    "workflow.analyze": Intent(
        "Explain workflow", ("workflow.read",), ("workflow",), "read_workflow",
        tool_addons=(("build", _ALL_WRITES), ("run", _WORKFLOW_RUNS)),
    ),
    "workflow.run": Intent(
        "Run workflow", ("exec.workflow",), ("workflow", "run"),
        "preview_workflow_run", _RUN_ADDONS,
        tools=_WORKFLOW_RUNS, tool_addons=(("build", _ALL_WRITES),),
    ),
    "script.create": Intent(
        "Create script", ("script.build",), ("script", "build"),
        "create_script",
        tools=_SCRIPT_WRITES,
        tool_addons=(("run", _SCRIPT_RUNS), ("workflow", _WORKFLOW_WRITES)),
    ),
    "script.update": Intent(
        "Update script", ("script.build",), ("script", "build"),
        "update_script",
        tools=_SCRIPT_WRITES,
        tool_addons=(("run", _SCRIPT_RUNS), ("workflow", _WORKFLOW_WRITES)),
    ),
    "script.analyze": Intent(
        "Explain script", (), ("script",), "read_script",
        tool_addons=(("build", _SCRIPT_WRITES), ("run", _SCRIPT_RUNS)),
    ),
    "script.run": Intent(
        "Run script", ("exec.script",), ("script", "run"), "run_script",
        _RUN_ADDONS,
        tools=_SCRIPT_RUNS, tool_addons=(("build", _SCRIPT_WRITES),),
    ),
    # The fix is applied on the user's approval — normally the next message,
    # which has every tool again. "…and fix it" keeps the fix tools.
    "run.investigate": Intent(
        "Investigate a failed run", ("investigate",), ("run", "investigate"),
        "read_run_logs",
        tool_addons=(
            ("build", _ALL_WRITES + ("rerun_workflow",) + _SCRIPT_RUNS),
        ),
    ),
    "run.history": Intent(
        "Run history", ("runs",), ("run",), "get_execution_histories",
    ),
    "vault.find": Intent(
        "Find servers & credentials", ("vault",), ("vault",),
        "list_vault_resources",
    ),
}


def _check_intents() -> None:
    bad = {
        name for name, intent in INTENTS.items()
        if set(intent.modules) - set(MODULES)
        or {m for _, m in intent.addons} - set(MODULES)
    }
    if bad:
        raise RuntimeError(f"Intents name unknown modules: {sorted(bad)}")
    # Intent tools are write / run tools; the read tools are always sent.
    known = set(get_mode_allowed_tools("execution"))
    named = {
        t for intent in INTENTS.values()
        for t in (*intent.tools, *(t for _, ts in intent.tool_addons for t in ts))
    }
    if named - known:
        raise RuntimeError(f"Intents name unknown tools: {sorted(named - known)}")


_check_intents()


def resolve_intent(
    raw: Any, allowed_tools: Iterable[str] | None,
) -> str:
    """The intent this turn can use, or "" (unknown, or its tool isn't
    available in this mode/panel)."""
    if not isinstance(raw, str):
        return ""
    name = raw.strip().lower()
    intent = INTENTS.get(name)
    if intent is None:
        return ""
    if allowed_tools is not None and intent.tool not in set(allowed_tools):
        return ""
    return name


def _intent_signals(history: list[dict[str, Any]]) -> set[str]:
    """Signals of intents picked in the recent user turns (sticky)."""
    found: set[str] = set()
    for m in _recent_messages(history):
        if m.get("role") == "user":
            intent = INTENTS.get(str(m.get("intent") or ""))
            if intent is not None:
                found.update(intent.signals)
    return found


def _select_for_intent(
    name: str, signals: tuple[str, ...], *, mode: str, panel: str,
) -> ContextSelection:
    intent = INTENTS[name]
    has = set(signals) | set(intent.signals)
    picked = {"base", "core", *intent.modules}
    picked.update(m for signal, m in intent.addons if signal in has)
    modules = expand_modules(picked)
    wanted = set(module_sections(modules)) & full_sections(mode, panel)
    return ContextSelection(
        tier=TIER_FULL,
        sections=_ordered(wanted),
        include_mode_layer=True,
        signals=tuple(sorted(has)),
        modules=modules,
        mode=mode,
        panel=panel,
        intent=name,
    )


def select_context(
    message: str,
    *,
    mode: str = "",
    panel: str = "",
    history: list[dict[str, Any]] | None = None,
    intent: str = "",
    mention_kinds: Iterable[str] = (),
) -> ContextSelection:
    """Pick the prompt sections for one turn. Pure function.

    `intent` must already be resolved (`resolve_intent`); with one, the
    intent decides the modules and the text only adds its optional ones.
    `mention_kinds`: kinds "@"-mentioned in this message — signals, and
    never small talk ("hey @web-1" is about a server).
    """
    mention_kinds = tuple(mention_kinds)
    signals = detect_signals(
        message, panel=panel, history=history, mention_kinds=mention_kinds,
    )

    if intent in INTENTS:
        return _select_for_intent(intent, signals, mode=mode, panel=panel)

    if is_small_talk(message) and not mention_kinds:
        return ContextSelection(
            tier=TIER_CHAT,
            sections=ALWAYS_SECTIONS,
            include_mode_layer=False,
            signals=signals,
            modules=("base",),
            mode=mode,
            panel=panel,
        )

    modules = route_modules(signals, mode=mode, panel=panel)
    wanted = set(module_sections(modules)) & full_sections(mode, panel)
    return ContextSelection(
        tier=TIER_FULL,
        sections=_ordered(wanted),
        include_mode_layer=True,
        signals=signals,
        modules=modules,
        mode=mode,
        panel=panel,
    )


_SECTION_ORDER: tuple[str, ...] = (
    tuple(CORE_SECTIONS) + tuple(AUTHORING_SECTIONS)
    + tuple(sid for sections in MODE_SECTIONS.values() for sid in sections)
)


def _ordered(wanted: Iterable[str]) -> tuple[str, ...]:
    """Canonical (prompt-text) order, so equal selections give equal bytes."""
    wanted = set(wanted)
    return tuple(s for s in _SECTION_ORDER if s in wanted)


def build_prompt(
    selection: ContextSelection,
    *,
    mode: str = "",
    panel: str = "",
    user_customizations: str = "",
) -> str:
    return compose_system_prompt(
        sections=selection.sections,
        mode=mode,
        panel=panel,
        user_customizations=user_customizations,
        include_mode_layer=selection.include_mode_layer,
    )


def full_sections(mode: str = "", panel: str = "") -> frozenset[str]:
    """Every section the full prompt carries for this mode/panel."""
    wanted = set(CORE_SECTIONS) | set(MODE_SECTIONS[resolve_mode(mode)])
    if turn_can_write_or_exec(mode, panel):
        wanted |= set(AUTHORING_SECTIONS)
    return frozenset(wanted)


# ── Misses ──────────────────────────────────────────────────────────────────

_SECTION_NEEDS: tuple[tuple[frozenset[str], tuple[str, ...], str], ...] = (
    # (tools that need it, sections — whichever exist in the mode, label)
    (frozenset({"create_workflow", "update_workflow"}),
     ("workflow_shape",), "workflow_spec"),
    (frozenset({"create_script", "update_script"}),
     ("script_conventions",), "script_spec"),
    (frozenset({"get_execution_histories", "get_workflow_run",
                "get_script_run", "read_run_logs"}),
     ("runs",), "runs_ref"),
    (frozenset({"list_vault_resources", "run_script"}),
     ("vault",), "vault_ref"),
    (frozenset({"list_workflows", "read_workflow", "preview_workflow_run",
                "run_workflow", "rerun_workflow"}),
     ("node_types",), "node_types"),
    (frozenset({"preview_workflow_run", "run_workflow", "rerun_workflow"}),
     ("exec_workflow",), "exec_workflow"),
    (frozenset({"run_script"}), ("exec_script",), "exec_script"),
    (frozenset({"read_run_logs"}),
     ("exec_investigate", "research_investigate"), "investigate"),
)

# Workflow node kind written or read → the section that describes it.
_NODE_KIND_NEEDS: dict[str, tuple[str, str]] = {
    "email": ("email_node", "email_node"),
    "decision": ("decision_node", "decision_node"),
}


def context_misses(
    selection: ContextSelection,
    tools_called: list[str] | tuple[str, ...],
    *,
    node_kinds: Iterable[str] = (),
) -> tuple[str, ...]:
    """Where the selection left out something the model went on to use.

    Approximate by design: a tool call — or an email / decision node in a
    workflow the model wrote or read — is the visible evidence a turn needed
    a section. Only sections that exist for the turn's mode/panel count.
    """
    called = set(tools_called)
    kinds = set(node_kinds)
    if not called and not kinds:
        return ()
    if selection.tier == TIER_CHAT:
        return ("chat_tier_called_tools",) if called else ()
    have = set(selection.sections)
    full = full_sections(selection.mode, selection.panel)
    misses = [
        label
        for tools, sections, label in _SECTION_NEEDS
        if called & tools
        and any(s in full and s not in have for s in sections)
    ]
    misses.extend(
        label
        for kind, (section, label) in _NODE_KIND_NEEDS.items()
        if kind in kinds and section in full and section not in have
    )
    return tuple(misses)


# ── Narrowing (what "on" actually sends) ────────────────────────────────────

# Independently switchable narrowings (`AUTOBOT_DYNAMIC_TIERS`).
NARROW_CHAT = "chat"            # small talk → hard rules only
NARROW_SCRIPT = "script"        # script-only build → no workflow spec
NARROW_WORKFLOW = "workflow"    # email / decision node guides only when needed
NARROW_REFERENCE = "reference"  # node_types / vault / runs only when signalled
NARROW_MODE = "mode"            # execution / research layer: only needed parts
NARROWINGS: frozenset[str] = frozenset({
    NARROW_CHAT, NARROW_SCRIPT, NARROW_WORKFLOW, NARROW_REFERENCE,
    NARROW_MODE,
})

_REFERENCE_SECTIONS: frozenset[str] = frozenset({"node_types", "vault", "runs"})
_NODE_GUIDE_SECTIONS: frozenset[str] = frozenset({
    "email_node", "decision_node",
})
_MODE_EXTRA_SECTIONS: frozenset[str] = ALL_MODE_SECTION_IDS - frozenset(
    {"mode_research", "mode_generation", "mode_execution"}
)


def narrow_selection(
    selection: ContextSelection,
    *,
    enabled: frozenset[str],
    mode: str = "",
    panel: str = "",
) -> ContextSelection | None:
    """The part of the router's pick that `enabled` narrowings allow.

    Whatever a disabled narrowing would have removed is put back. Returns
    None when the result is the full prompt, so callers send exactly what
    they send with the switch off (same bytes, same prompt cache).
    """
    if selection.tier == TIER_CHAT:
        return selection if NARROW_CHAT in enabled else None

    full = full_sections(mode, panel)
    wanted = set(selection.sections)
    if NARROW_MODE not in enabled:
        wanted |= _MODE_EXTRA_SECTIONS
        if is_run_only(selection.signals, mode=mode):
            # Put back what the run-only cut removed (the authoring spec as
            # the other narrowings would shape it).
            wanted |= module_sections(route_modules(
                selection.signals, mode=mode, panel=panel,
                run_only_rule=False,
            ))
    if NARROW_REFERENCE not in enabled:
        wanted |= _REFERENCE_SECTIONS
    if NARROW_SCRIPT not in enabled and wanted & set(AUTHORING_SECTIONS):
        # The whole spec, except node guides the "workflow" narrowing drops.
        restore = set(AUTHORING_SECTIONS)
        if NARROW_WORKFLOW in enabled:
            restore -= _NODE_GUIDE_SECTIONS
        wanted |= restore
    if NARROW_WORKFLOW not in enabled and "workflow_shape" in wanted:
        wanted |= _NODE_GUIDE_SECTIONS
    wanted &= full
    if wanted >= full:
        return None
    return ContextSelection(
        tier=TIER_FULL,
        sections=_ordered(wanted),
        include_mode_layer=True,
        signals=selection.signals,
        modules=selection.modules,
        mode=selection.mode,
        panel=selection.panel,
        intent=selection.intent,
    )


def intent_selection(
    selection: ContextSelection, *, mode: str = "", panel: str = "",
) -> ContextSelection | None:
    """What "on" sends for an intent pick: exactly the pick.

    Intents skip the AUTOBOT_DYNAMIC_TIERS rollout — the user stated what
    the turn is about, and misses still escalate. None when the pick is the
    whole prompt anyway (same bytes as "off").
    """
    if set(selection.sections) >= full_sections(mode, panel):
        return None
    return selection


def intent_tools(
    name: str,
    message: str,
    *,
    allowed: Iterable[str] | None,
    panel: str = "",
    history: list[dict[str, Any]] | None = None,
) -> frozenset[str] | None:
    """Tools an intent turn advertises, or None (= every allowed tool).

    The read tools always, plus the intent's write / run tools and those a
    signal in THIS message asks for ("…and run it"). Only the current pick
    narrows: the next message without one gets the full list back. Tools
    called anywhere in the history sent along stay listed, so no provider
    sees a call to a tool it wasn't given. Always a subset of `allowed` —
    it can only shrink the list; dispatch still checks `allowed`.
    """
    intent = INTENTS.get(name)
    if intent is None or allowed is None:
        return None
    allowed_set = set(allowed)
    wanted = set(get_mode_allowed_tools("research")) | set(intent.tools)
    # Message + panel only: the history's sticky signals would hand back
    # the very tools the pick is meant to leave out.
    said = set(detect_signals(message, panel=panel))
    for signal, tools in intent.tool_addons:
        if signal in said:
            wanted.update(tools)
    for m in history or []:
        wanted.update(_tool_names(m))
    wanted &= allowed_set
    if wanted >= allowed_set:
        return None
    return frozenset(wanted)


def history_has_tool_traffic(history: list[dict[str, Any]]) -> bool:
    """True when the history carries tool calls or tool results.

    Some providers (Anthropic, Bedrock via LiteLLM) reject a request whose
    messages hold tool calls but that declares no tools, so a small-talk turn
    keeps the tool list in that case.
    """
    return any(
        m.get("role") == "tool" or _tool_names(m) for m in history
    )


# ── Switch ──────────────────────────────────────────────────────────────────

MODE_OFF = "off"
MODE_SHADOW = "shadow"
MODE_ON = "on"


@lru_cache(maxsize=8)
def _normalize_mode(raw: str) -> str:
    value = (raw or "").strip().lower()
    if value in ("", MODE_OFF):
        return MODE_OFF
    if value in (MODE_SHADOW, MODE_ON):
        return value
    logger.warning(
        "Unknown AUTOBOT_DYNAMIC_CONTEXT=%r; dynamic context is off", raw,
    )
    return MODE_OFF


@lru_cache(maxsize=8)
def _parse_narrowings(raw: str) -> frozenset[str]:
    names = {
        part.strip().lower() for part in (raw or "").split(",") if part.strip()
    }
    unknown = names - NARROWINGS
    if unknown:
        logger.warning(
            "Unknown AUTOBOT_DYNAMIC_TIERS value(s) %s ignored; known: %s",
            sorted(unknown), sorted(NARROWINGS),
        )
    return frozenset(names & NARROWINGS)


def dynamic_context_mode() -> str:
    return _normalize_mode(get_settings().AUTOBOT_DYNAMIC_CONTEXT)


def enabled_narrowings() -> frozenset[str]:
    return _parse_narrowings(get_settings().AUTOBOT_DYNAMIC_TIERS)
