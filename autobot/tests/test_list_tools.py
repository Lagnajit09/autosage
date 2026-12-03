"""List tools return compact rows; TURN_TOKENS shows per-call cost.

A list result is re-sent on every later round of a turn, so its size is
paid several times. These tests pin what each row keeps (enough to pick an
item and call the next tool) and that nothing secret slips back in.
"""

from __future__ import annotations

import asyncio
import json
import logging

from routers import chat
from tools import _listing
from tools import scripts as scripts_tool
from tools import vault as vault_tool
from tools import workflows as workflows_tool


class _Client:
    def __init__(self, data):
        self._data = data

    async def request(self, *, method, path, jwt, **kw):
        return 200, {"data": self._data}


def _run(module, handler, data, monkeypatch):
    monkeypatch.setattr(module, "get_django_client", lambda: _Client(data))
    return asyncio.run(handler({}, "jwt"))


_DJANGO_SCRIPT = {
    "id": 7, "name": "disk_check", "pathname": "scripts/disk_check.sh",
    "owner": 3, "owner_username": "user_2abcdefghijklmnopqrstuvwxyz",
    "content_type": "text/x-shellscript", "file_size": 2048,
    "uploaded_at": "2026-11-01T10:11:12.345678Z",
    "updated_at": "2026-11-30T14:05:59.123456Z", "version": 4,
    "parameters": [
        {"name": "THRESHOLD", "type": "number", "default": "80",
         "secret": False, "description": ""},
        {"name": "PATH", "type": "string", "default": "/", "secret": False,
         "description": "Mount point " * 20},
        {"name": "DB_PASS", "type": "password", "default": "leaked?",
         "secret": True, "description": ""},
    ],
}


def test_list_scripts_row(monkeypatch):
    out = _run(scripts_tool, scripts_tool._handler_list_scripts,
               [_DJANGO_SCRIPT], monkeypatch)
    row = out["scripts"][0]
    assert row["id"] == 7 and row["name"] == "disk_check"
    assert row["ext"] == "sh" and row["version"] == 4
    assert row["updated"] == "2026-11-30 14:05"
    for dropped in ("owner", "owner_username", "content_type", "file_size",
                    "uploaded_at", "pathname"):
        assert dropped not in row
    threshold, path, secret = row["parameters"]
    assert threshold == {"name": "THRESHOLD", "type": "number", "default": "80"}
    assert "type" not in path                      # string is the default
    assert len(path["description"]) <= 80
    # A secret's default never reaches the model, even if one were stored.
    assert secret == {"name": "DB_PASS", "type": "password", "secret": True}
    assert "leaked?" not in json.dumps(out)


def test_list_scripts_is_much_smaller(monkeypatch):
    out = _run(scripts_tool, scripts_tool._handler_list_scripts,
               [_DJANGO_SCRIPT] * 30, monkeypatch)
    before = chat.count_tokens(json.dumps({"scripts": [_DJANGO_SCRIPT] * 30}))
    after = chat.count_tokens(json.dumps(out))
    assert after < before / 2


def test_list_workflows_row(monkeypatch):
    wf = {
        "id": "0b1c", "name": "Nightly backup", "description": "x" * 400,
        "created_at": "2026-10-01T00:00:00Z",
        "modified_at": "2026-11-29T08:30:12.5Z",
        "total_nodes": 4, "total_edges": 3, "runs": 12,
        "last_run": "2026-12-02T02:00:01.1+00:00",
    }
    out = _run(workflows_tool, workflows_tool._handler_list_workflows,
               [wf, {**wf, "id": "x", "last_run": "Never", "description": ""}],
               monkeypatch)
    row, never = out["workflows"]
    assert row == {
        "id": "0b1c", "name": "Nightly backup",
        "description": row["description"], "nodes": 4, "runs": 12,
        "last_run": "2026-12-02 02:00", "modified": "2026-11-29 08:30",
    }
    assert len(row["description"]) <= 160 and row["description"].endswith("…")
    assert never["last_run"] == "Never" and "description" not in never


def test_list_vault_resources_drops_empty_fields(monkeypatch):
    data = [{
        "id": "v1", "name": "prod", "description": "",
        "servers": [{"id": "s1", "name": "web", "host": "10.0.0.1",
                     "port": 22, "connection_method": "ssh",
                     "credential": "c1", "password": "nope"}],
        "credentials": [{"id": "c1", "name": "deploy",
                         "credential_type": "ssh_key", "username": None,
                         "ssh_key": "-----BEGIN"}],
    }]
    out = _run(vault_tool, vault_tool._handler_list_vault_resources,
               data, monkeypatch)
    vault = out["vaults"][0]
    assert "description" not in vault
    assert vault["servers"][0]["credential_id"] == "c1"
    assert vault["credentials"][0] == {
        "id": "c1", "name": "deploy", "credential_type": "ssh_key",
    }
    assert "nope" not in json.dumps(out) and "BEGIN" not in json.dumps(out)


def test_short_time_and_clip():
    assert _listing.short_time("2026-12-03T05:58:38.789Z") == "2026-12-03 05:58"
    assert _listing.short_time("Never") == "Never"
    assert _listing.short_time(None) is None
    assert _listing.clip("abc", 10) == "abc"
    assert _listing.clip("a" * 20, 10) == "a" * 9 + "…"


def test_turn_tokens_shows_each_call_and_result(caplog):
    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._log_turn_end(
            thread_id="t1", rounds=2, tools_called=["list_scripts"],
            prompt_tokens=10405, completion_tokens=852, total_tokens=11257,
            provider="p", model="m", mode="research", panel="",
            breakdown=chat._PromptBreakdown(1443, 1326, 31), plan=None,
            calls=[(2900, 40), (7505, 812)],
            results=[("list_scripts", 4012)],
        )
    line = next(r.getMessage() for r in caplog.records
                if r.getMessage().startswith("TURN_TOKENS"))
    assert "called=list_scripts calls=2900/40,7505/812" in line
    assert "results=list_scripts:4012" in line
