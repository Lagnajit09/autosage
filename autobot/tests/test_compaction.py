"""Phase 1 cleanups: history compaction, richer result digests, tool guards,
and the de-duplicated prompt.

Compaction must never drop a message or break tool_call ↔ tool pairing, and
must keep the ids/names later turns refer back to.
"""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

import tools  # noqa: F401  (registers the tool definitions)
from conversation import compaction as c
from conversation.summarizer import _tool_result_digest, precompact_tool_results
from llm import prompts as p
from llm.tools import _REGISTRY
from settings import get_settings
from tools import scripts as script_tools
from tools import workflows as workflow_tools


def _graph(n: int = 8):
    nodes = [{
        "id": "trigger-1", "type": "trigger",
        "data": {"type": "schedule", "label": "Daily 9am", "schedule": "0 9 * * *"},
        "position": {"x": 0, "y": 0},
    }]
    for i in range(2, n + 1):
        nodes.append({
            "id": f"action-{i}", "type": "action",
            "data": {
                "type": "script", "label": f"Step {i}",
                "selectedScript": {"type": "Shell Script", "scriptId": str(40 + i)},
                "vaultDetails": {"vaultId": "v", "serverId": "s", "credentialId": "c"},
                "parameters": [], "description": "x" * 40,
            },
            "position": {"x": 250 * i, "y": 0},
        })
    edges = [
        {"id": f"e{i}", "source": nodes[i - 1]["id"], "target": nodes[i]["id"]}
        for i in range(1, len(nodes))
    ]
    edges[-1]["sourceHandle"] = "true"
    return nodes, edges


def _call(cid: str, name: str, args: dict, *, as_string: bool = True):
    return {
        "id": cid, "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(args) if as_string else args,
        },
    }


def _turn(i: int, call: dict | None = None):
    msgs = [{"role": "user", "content": f"request {i}"}]
    if call:
        msgs.append({"role": "assistant", "content": "", "tool_calls": [call]})
        msgs.append({
            "role": "tool", "tool_call_id": call["id"],
            "content": json.dumps({"id": f"wf-{i}"}),
        })
    msgs.append({"role": "assistant", "content": f"done {i}"})
    return msgs


def _history(*, turns: int = 4, current: bool = True):
    nodes, edges = _graph(15)
    msgs = []
    for i in range(1, turns + 1):
        msgs += _turn(i, _call(
            f"c{i}", "update_workflow",
            {"id": f"wf-{i}", "nodes": nodes, "edges": edges},
        ))
    if current:
        msgs.append({"role": "user", "content": "now what"})
    return msgs


def _args(msg):
    raw = msg["tool_calls"][0]["function"]["arguments"]
    return json.loads(raw) if isinstance(raw, str) else raw


def _assistant_calls(msgs):
    return [m for m in msgs if m.get("tool_calls")]


# ── Turn boundary ───────────────────────────────────────────────────────────

def test_old_turns_trimmed_recent_kept():
    out = c.compact_old_tool_calls(_history(turns=4), keep_turns=2)
    calls = _assistant_calls(out)
    assert [c.is_trimmed_placeholder(_args(m)["nodes"]) for m in calls] == [
        True, True, False, False,
    ]


def test_current_user_message_is_not_a_finished_turn():
    # Without the trailing "now what", the newest finished turn is still turn 4.
    with_cur = c.compact_old_tool_calls(_history(current=True), keep_turns=2)
    without = c.compact_old_tool_calls(_history(current=False), keep_turns=2)
    flags = lambda ms: [  # noqa: E731
        c.is_trimmed_placeholder(_args(m)["nodes"]) for m in _assistant_calls(ms)
    ]
    assert flags(with_cur) == flags(without) == [True, True, False, False]


def test_nothing_trimmed_when_history_is_short():
    msgs = _history(turns=2)
    assert c.compact_old_tool_calls(msgs, keep_turns=2) == msgs


def test_keep_zero_trims_every_finished_turn():
    out = c.compact_old_tool_calls(_history(turns=2), keep_turns=0)
    assert all(
        c.is_trimmed_placeholder(_args(m)["nodes"]) for m in _assistant_calls(out)
    )


# ── Invariants ──────────────────────────────────────────────────────────────

def test_no_message_removed_and_pairs_intact():
    msgs = _history(turns=4)
    out = c.compact_old_tool_calls(msgs, keep_turns=1)
    assert len(out) == len(msgs)
    assert [m["role"] for m in out] == [m["role"] for m in msgs]
    call_ids = [m["tool_calls"][0]["id"] for m in _assistant_calls(out)]
    reply_ids = [m["tool_call_id"] for m in out if m["role"] == "tool"]
    assert call_ids == reply_ids


def test_input_not_mutated():
    msgs = _history(turns=4)
    before = copy.deepcopy(msgs)
    c.compact_old_tool_calls(msgs, keep_turns=1)
    assert msgs == before


def test_idempotent():
    once = c.compact_old_tool_calls(_history(turns=4), keep_turns=1)
    assert c.compact_old_tool_calls(once, keep_turns=1) == once


def test_arguments_stay_valid_json_and_keep_other_fields():
    out = c.compact_old_tool_calls(_history(turns=3), keep_turns=1)
    args = _args(_assistant_calls(out)[0])
    assert args["id"] == "wf-1"
    assert isinstance(args["nodes"], str) and isinstance(args["edges"], str)


def test_dict_arguments_stay_dicts():
    nodes, edges = _graph()
    msgs = _turn(1, _call("c1", "create_workflow",
                          {"name": "x", "nodes": nodes, "edges": edges},
                          as_string=False))
    msgs += _turn(2) + _turn(3)
    out = c.compact_old_tool_calls(msgs, keep_turns=1)
    raw = _assistant_calls(out)[0]["tool_calls"][0]["function"]["arguments"]
    assert isinstance(raw, dict)
    assert c.is_trimmed_placeholder(raw["nodes"])


def test_small_fields_untouched():
    small_nodes = [{"id": "trigger-1", "type": "trigger", "data": {"type": "manual"}}]
    msgs = _turn(1, _call("c1", "update_workflow",
                          {"id": "w", "nodes": small_nodes, "edges": []}))
    msgs += _turn(2) + _turn(3)
    assert c.compact_old_tool_calls(msgs, keep_turns=1) == msgs


def test_other_tools_and_bad_json_untouched():
    big = "x" * 5000
    msgs = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "", "tool_calls": [
            _call("c1", "read_workflow", {"id": big}),
            {"id": "c2", "type": "function",
             "function": {"name": "create_script", "arguments": "{not json"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "tool", "tool_call_id": "c2", "content": "{}"},
    ] + _turn(2) + _turn(3)
    assert c.compact_old_tool_calls(msgs, keep_turns=1) == msgs


# ── Outline content ─────────────────────────────────────────────────────────

def test_workflow_outline_keeps_structure():
    out = c.compact_old_tool_calls(_history(turns=3), keep_turns=1)
    args = _args(_assistant_calls(out)[0])
    assert args["nodes"].startswith("[trimmed from history: 15 nodes")
    assert 'trigger-1 (trigger/schedule "Daily 9am" cron 0 9 * * *)' in args["nodes"]
    assert 'action-2 (action/script "Step 2" script 42)' in args["nodes"]
    assert "read_workflow" in args["nodes"]
    assert "trigger-1→action-2" in args["edges"]
    assert args["edges"].startswith("[trimmed from history: 14 edges")
    assert "action-14→action-15[true]" in args["edges"]


def test_script_outline_states_size_and_restore_tool():
    src = "\n".join(f"echo line {i}" for i in range(80))
    msgs = _turn(1, _call("c1", "update_script", {"id": 7, "content": src}))
    msgs += _turn(2) + _turn(3)
    args = _args(_assistant_calls(c.compact_old_tool_calls(msgs, 1))[0])
    assert args["id"] == 7
    assert args["content"] == (
        f"[trimmed from history: 80-line script source ({len(src)} chars). "
        "Call read_script for the current version.]"
    )


def test_long_outline_is_capped():
    nodes, edges = _graph(n=60)
    msgs = _turn(1, _call("c1", "create_workflow",
                          {"name": "big", "nodes": nodes, "edges": edges}))
    msgs += _turn(2) + _turn(3)
    args = _args(_assistant_calls(c.compact_old_tool_calls(msgs, 1))[0])
    assert "60 nodes" in args["nodes"] and "… +30 more" in args["nodes"]
    assert "… +19 more" in args["edges"]


# ── Write tools refuse placeholders ─────────────────────────────────────────

_PLACEHOLDER = "[trimmed from history: 3 nodes — a, b, c. Call read_workflow.]"


@pytest.mark.parametrize("handler,args", [
    (script_tools._handler_update_script, {"id": 1, "content": _PLACEHOLDER}),
    (script_tools._handler_create_script,
     {"name": "x", "language": "bash", "content": _PLACEHOLDER}),
    (workflow_tools._handler_update_workflow, {"id": "w", "nodes": _PLACEHOLDER}),
    (workflow_tools._handler_update_workflow, {"id": "w", "edges": _PLACEHOLDER}),
    (workflow_tools._handler_create_workflow,
     {"name": "x", "nodes": _PLACEHOLDER, "edges": []}),
])
def test_write_tools_refuse_placeholders(monkeypatch, handler, args):
    def no_django():
        raise AssertionError("must not reach Django")

    monkeypatch.setattr(script_tools, "get_django_client", no_django)
    monkeypatch.setattr(workflow_tools, "get_django_client", no_django)
    result = asyncio.run(handler(args, "jwt"))
    assert "placeholder" in result["error"]
    assert "read_" in result["error"]


def test_real_content_mentioning_the_marker_mid_text_is_allowed():
    assert not c.is_trimmed_placeholder("echo '[trimmed from history'")
    assert c.is_trimmed_placeholder("  [trimmed from history: x]")


# ── Tool-result digests keep identifying facts ──────────────────────────────

def test_digest_keeps_ids_and_counts():
    nodes, edges = _graph()
    big = json.dumps({
        "id": "wf-123", "name": "Nightly", "nodes": nodes, "edges": edges,
        "created_at": "2026-11-28T09:00:00Z",
    })
    digest = _tool_result_digest(big)
    assert 'id="wf-123"' in digest and 'name="Nightly"' in digest
    assert "8 nodes" in digest and "7 edges" in digest
    assert "call the tool again" in digest
    assert "Postgres" not in digest


def test_digest_keeps_the_end_of_long_text():
    err = "Traceback ... " + "x" * 3000 + " PermissionError: /etc/app.conf"
    digest = _tool_result_digest(json.dumps({
        "status": "failed", "exit_code": 1, "stderr_tail": err,
    }))
    assert 'status="failed"' in digest and "exit_code=1" in digest
    assert "PermissionError: /etc/app.conf" in digest
    assert len(digest) < 600


def test_digest_reads_one_level_into_wrappers():
    digest = _tool_result_digest(json.dumps({
        "run": {"id": "r1", "status": "failed", "blob": "y" * 3000},
        "nodes": [{}, {}],
    }))
    assert 'run.id="r1"' in digest and 'run.status="failed"' in digest
    assert "2 nodes" in digest


def test_digest_errors_and_non_json_unchanged_in_spirit():
    assert _tool_result_digest(json.dumps({"error": "nope"})) == "[tool error: nope]"
    assert "non-JSON" in _tool_result_digest("x" * 3000)


def test_small_results_are_not_digested():
    msgs = [{"role": "tool", "tool_call_id": "a", "content": '{"id": 1}'}]
    assert precompact_tool_results(msgs) == msgs


# ── Prompt cleanups ─────────────────────────────────────────────────────────

def test_budget_matches_the_enforced_cap():
    cap = get_settings().AUTOBOT_MAX_TOOL_ROUNDS
    assert f"Budget: {cap} tool rounds per turn" in p.AUTOBOT_CORE_PROMPT
    assert "{max_tool_rounds}" not in p.AUTOBOT_CORE_PROMPT


def test_tool_lists_are_not_duplicated_in_the_prompt():
    for mode in ("research", "generation", "execution"):
        prompt = p.get_system_prompt(mode=mode)
        assert "Tool inventory" not in prompt
        assert "Tools this turn" not in prompt
        assert "Tools (what each returns" not in prompt
        assert "Tools: list/read" not in prompt


def test_rules_from_the_removed_lists_survive():
    research = p.get_system_prompt(mode="research")
    assert "omit node_id ⇒ the failed node" in research
    assert "get_execution_histories" in research
    execution = p.get_system_prompt(mode="execution")
    assert "awaiting_secret" in execution
    assert "`list_scripts` + `list_vault_resources` FIRST" in execution
    assert "[trimmed from history" in execution


def test_no_tool_description_says_to_poll_until_done():
    for name in ("run_script", "get_script_run"):
        desc = _REGISTRY[name].description.lower()
        assert "poll" not in desc
        assert "don't loop" in desc


def test_update_workflow_description_says_arrays_replace():
    desc = _REGISTRY["update_workflow"].description
    assert "REPLACE" in desc and "FULL" in desc


# ── Non-streaming chat path (post_message) ──────────────────────────────────

def test_post_message_fetches_newest_history_and_compacts_it(monkeypatch):
    """post_message: newest N history, chronological, same shaping as stream."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from auth import AuthContext, require_auth
    from llm.client import LLMResolution
    from routers import chat

    new_msg = "and now?"
    chronological = _history(turns=4, current=False) + [
        {"role": "user", "content": new_msg},
    ]
    chronological.insert(3, {  # an oversized result in turn 1
        "role": "assistant", "content": "", "tool_calls": [
            _call("big", "read_run_logs", {"run_id": "r1", "kind": "workflow"}),
        ],
    })
    chronological.insert(4, {
        "role": "tool", "tool_call_id": "big",
        "content": json.dumps({"status": "failed", "stderr_tail": "x" * 4000}),
    })
    requests: list[dict] = []

    class FakeClient:
        async def request(self, *, method, path, jwt, params=None, json_body=None):
            requests.append({"method": method, "path": path, "params": params})
            if method == "POST":
                return 201, {"data": {"role": (json_body or {}).get("role")}}
            if path.endswith("/messages/"):
                # Django honours ordering=-created_at → newest first.
                return 200, {"data": {"messages": list(reversed(chronological))}}
            return 200, {"data": {}}

    sent: dict = {}

    async def fake_acomplete(messages, resolution, **kw):
        sent["messages"] = messages
        return {"content": "ok", "provider": "p", "model_name": "m",
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    async def fake_resolve(**kw):
        return [LLMResolution(model="p/m", api_key="k", provider="p", model_name="m")]

    monkeypatch.setattr(chat, "get_django_client", lambda: FakeClient())
    monkeypatch.setattr(chat, "acomplete", fake_acomplete)
    monkeypatch.setattr(chat, "resolve_for_thread", fake_resolve)

    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[require_auth] = lambda: AuthContext(
        user_sub="u", raw_jwt="jwt", claims={},
    )
    resp = TestClient(app).post(
        "/threads/t1/messages/", json={"content": new_msg},
    )
    assert resp.status_code == 201

    hist_get = next(
        r for r in requests if r["method"] == "GET" and r["path"].endswith("/messages/")
    )
    assert hist_get["params"]["ordering"] == "-created_at"

    msgs = sent["messages"]
    users = [m["content"] for m in msgs if m["role"] == "user"]
    assert users == ["request 1", "request 2", "request 3", "request 4", new_msg]

    wf_calls = [
        json.loads(m["tool_calls"][0]["function"]["arguments"])
        for m in msgs
        if m.get("tool_calls")
        and m["tool_calls"][0]["function"]["name"] == "update_workflow"
    ]
    assert [c.is_trimmed_placeholder(a["nodes"]) for a in wf_calls] == [
        True, True, False, False,
    ]
    big = next(m for m in msgs if m.get("tool_call_id") == "big")
    assert big["content"].startswith("[tool result compacted:")
    assert 'status="failed"' in big["content"]
