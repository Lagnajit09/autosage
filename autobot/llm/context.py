"""Dynamic context selection: which prompt sections a turn needs.

`AUTOBOT_DYNAMIC_CONTEXT`:
  • shadow — the selection is computed and logged, but the model still
    receives the full prompt. Comparing the logged selection with the tools
    the model actually called (`context_misses`) shows where the rules would
    have left something out, before any user sees a difference.
  • on — the narrowings enabled in `AUTOBOT_DYNAMIC_TIERS` are sent
    (`narrow_selection`); anything not enabled is put back, so each kind of
    narrowing rolls out on its own. routers/chat.py switches a turn back to
    the full prompt the moment the model reaches for a tool whose section
    was left out.

Rules are deterministic (no LLM call, no I/O) and conservative: when the
intent is unclear, a turn that can build gets the whole authoring spec, as
it does today. Two tiers:
  • "chat" — pure small talk ("hey", "thanks"): only the always-on sections
    (identity, scope, integrity, safety, style), no mode layer, no tools.
  • "full" — everything else: core sections picked by signal + the mode and
    panel layers + authoring (when the turn can write).

Security invariant: selection only ever NARROWS what the prompt carries.
Tool access is still decided by the mode∩panel floor in routers/chat.py, and
`compose_system_prompt` drops authoring sections from turns that can't write.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from llm.prompts import (
    AUTHORING_SECTIONS,
    CORE_SECTIONS,
    compose_system_prompt,
    turn_can_write_or_exec,
)
from settings import get_settings

logger = logging.getLogger(__name__)

TIER_CHAT = "chat"
TIER_FULL = "full"

# Sent on every tier — identity and the hard rules never depend on routing.
ALWAYS_SECTIONS: tuple[str, ...] = (
    "identity", "scope", "integrity", "safety", "style",
)
# Added on every full-tier turn (cheap, broadly useful).
_FULL_BASE_SECTIONS: tuple[str, ...] = ("platform", "tools")

# A script-only build needs these from the authoring spec, not the
# workflow-JSON sections.
_SCRIPT_AUTHORING_SECTIONS: tuple[str, ...] = (
    "authoring_intro", "parameters", "script_conventions", "gotchas",
)

# How many earlier user turns count as "recent" for sticky signals.
_STICKY_TURNS = 2


@dataclass(frozen=True)
class ContextSelection:
    tier: str
    sections: tuple[str, ...]
    include_mode_layer: bool
    # Why: intent signals from the message, panel and recent history. Coarse
    # ones drive selection; fine ones (email, schedule, …) are logged only,
    # to tune finer selection later.
    signals: tuple[str, ...]

    @property
    def advertises_tools(self) -> bool:
        return self.tier != TIER_CHAT


# ── Signals ─────────────────────────────────────────────────────────────────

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
}

_PANEL_SIGNALS: dict[str, str] = {
    "script_editor": "script",
    "workflow_builder": "workflow",
}

# Tool called in recent history → coarse signal it implies (sticky context:
# "now add an email step" right after a workflow build).
_TOOL_SIGNALS: dict[str, tuple[str, ...]] = {
    "list_workflows": ("workflow",),
    "read_workflow": ("workflow",),
    "create_workflow": ("workflow",),
    "update_workflow": ("workflow",),
    "preview_workflow_run": ("workflow", "run"),
    "run_workflow": ("workflow", "run"),
    "rerun_workflow": ("workflow", "run"),
    "list_scripts": ("script",),
    "read_script": ("script",),
    "create_script": ("script",),
    "update_script": ("script",),
    "run_script": ("script", "run", "vault"),
    "get_execution_histories": ("run",),
    "get_workflow_run": ("run",),
    "get_script_run": ("run",),
    "read_run_logs": ("run",),
    "list_vault_resources": ("vault",),
}

_CONTEXT_BLOCK_RE = re.compile(r"<context>.*?</context>", re.DOTALL)


def _tool_names(message: dict[str, Any]) -> list[str]:
    names = []
    for tc in message.get("tool_calls") or []:
        if isinstance(tc, dict):
            name = (tc.get("function") or {}).get("name")
            if isinstance(name, str):
                names.append(name)
    return names


def _recent_tool_names(history: list[dict[str, Any]]) -> list[str]:
    """Tool names called in the last `_STICKY_TURNS` user turns of history."""
    names: list[str] = []
    user_turns = 0
    for m in reversed(history):
        if m.get("role") == "user":
            user_turns += 1
            if user_turns > _STICKY_TURNS:
                break
        elif m.get("role") == "assistant":
            names.extend(_tool_names(m))
    return names


def detect_signals(
    message: str, *, panel: str = "", history: list[dict[str, Any]] | None = None,
) -> tuple[str, ...]:
    """Coarse + fine intent signals, sorted (stable for logs)."""
    text = (message or "").lower()
    found: set[str] = set()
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

def select_context(
    message: str,
    *,
    mode: str = "",
    panel: str = "",
    history: list[dict[str, Any]] | None = None,
) -> ContextSelection:
    """Pick the prompt sections for one turn. Pure function."""
    signals = detect_signals(message, panel=panel, history=history)

    if is_small_talk(message):
        return ContextSelection(
            tier=TIER_CHAT,
            sections=ALWAYS_SECTIONS,
            include_mode_layer=False,
            signals=signals,
        )

    has = set(signals)
    resolved_mode = (mode or "").strip().lower()
    can_write = turn_can_write_or_exec(mode, panel)

    wanted = set(ALWAYS_SECTIONS) | set(_FULL_BASE_SECTIONS)
    if has & {"workflow", "run"} or can_write:
        wanted.add("node_types")
    if has & {"vault", "run"} or can_write:
        wanted.add("vault")
    if "run" in has or resolved_mode == "execution":
        wanted.add("runs")

    if can_write:
        script_only = (
            ("script" in has and "workflow" not in has)
            or (panel or "").strip().lower() == "script_editor"
        )
        if script_only:
            wanted.update(_SCRIPT_AUTHORING_SECTIONS)
        else:
            # Workflow intent OR unclear intent: when in doubt, send it all.
            wanted.update(AUTHORING_SECTIONS)

    return ContextSelection(
        tier=TIER_FULL,
        sections=_ordered(wanted),
        include_mode_layer=True,
        signals=signals,
    )


_SECTION_ORDER: tuple[str, ...] = tuple(CORE_SECTIONS) + tuple(AUTHORING_SECTIONS)


def _ordered(wanted: set[str]) -> tuple[str, ...]:
    """Canonical (prompt-text) order, so equal selections give equal bytes."""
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


# ── Misses ──────────────────────────────────────────────────────────────────

_SECTION_NEEDS: tuple[tuple[frozenset[str], str, str], ...] = (
    # (tools that need it, section, miss label)
    (frozenset({"create_workflow", "update_workflow"}),
     "workflow_shape", "workflow_spec"),
    (frozenset({"create_script", "update_script"}),
     "script_conventions", "script_spec"),
    (frozenset({"get_execution_histories", "get_workflow_run",
                "get_script_run", "read_run_logs"}),
     "runs", "runs_ref"),
    (frozenset({"list_vault_resources", "run_script"}),
     "vault", "vault_ref"),
    (frozenset({"list_workflows", "read_workflow", "preview_workflow_run",
                "run_workflow", "rerun_workflow"}),
     "node_types", "node_types"),
)


def context_misses(
    selection: ContextSelection, tools_called: list[str] | tuple[str, ...],
) -> tuple[str, ...]:
    """Where the selection left out something the model went on to use.

    Approximate by design: a tool call is the visible evidence a turn needed
    a section. Logged in shadow mode to tune the rules before switching on.
    """
    called = set(tools_called)
    if not called:
        return ()
    if selection.tier == TIER_CHAT:
        return ("chat_tier_called_tools",)
    sections = set(selection.sections)
    misses = [
        label
        for tools, section, label in _SECTION_NEEDS
        if called & tools and section not in sections
    ]
    return tuple(misses)


# ── Narrowing (what "on" actually sends) ────────────────────────────────────

# Independently switchable narrowings (`AUTOBOT_DYNAMIC_TIERS`).
NARROW_CHAT = "chat"            # small talk → hard rules only
NARROW_SCRIPT = "script"        # script-only build → script half of authoring
NARROW_REFERENCE = "reference"  # node_types / vault / runs only when signalled
NARROWINGS: frozenset[str] = frozenset({
    NARROW_CHAT, NARROW_SCRIPT, NARROW_REFERENCE,
})

_REFERENCE_SECTIONS: frozenset[str] = frozenset({"node_types", "vault", "runs"})


def full_sections(mode: str = "", panel: str = "") -> frozenset[str]:
    """Every section the full prompt carries for this mode/panel."""
    wanted = set(CORE_SECTIONS)
    if turn_can_write_or_exec(mode, panel):
        wanted |= set(AUTHORING_SECTIONS)
    return frozenset(wanted)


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
    if NARROW_REFERENCE not in enabled:
        wanted |= _REFERENCE_SECTIONS
    if NARROW_SCRIPT not in enabled and wanted & set(AUTHORING_SECTIONS):
        wanted |= set(AUTHORING_SECTIONS)
    wanted &= full
    if wanted >= full:
        return None
    return ContextSelection(
        tier=TIER_FULL,
        sections=_ordered(wanted),
        include_mode_layer=True,
        signals=selection.signals,
    )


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
