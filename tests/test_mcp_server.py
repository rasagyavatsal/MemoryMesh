"""Tests for the streamlined agent-first MCP server (memorymesh.mcp_server)."""

from __future__ import annotations

import asyncio
import json

from mcp import Client

from memorymesh.curator import Curator
from memorymesh.db import MemoryDB
from memorymesh.mcp_server import INSTRUCTIONS, build_server


def run(coro):
    return asyncio.run(coro)


async def call(server, tool: str, args: dict | None = None):
    async with Client(server) as client:
        return await client.call_tool(tool, args or {})


def test_mcp_tool_list_and_instructions():
    server = build_server(MemoryDB(":memory:"))
    assert "purge_memory" in INSTRUCTIONS and "secrets" in INSTRUCTIONS

    async def get_names():
        async with Client(server) as client:
            return sorted(t.name for t in (await client.list_tools()).tools)

    names = run(get_names())
    assert names == [
        "inspect_subject", "open_dashboard", "open_questions", "purge_memory",
        "resolve_dispute", "search_memory", "sync_sessions", "time_travel", "update_memory",
    ]


def test_update_search_time_travel_inspect_and_resolve(tmp_path):
    db = MemoryDB(":memory:")
    repo = tmp_path / "infra"
    repo.mkdir()
    cfg = repo / ".python-version"
    cfg.write_text("3.10\n")
    server = build_server(db, project="infra", folder=str(repo))

    # 1. Direct structured write with relative from_file
    r1 = run(call(server, "update_memory", {
        "action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.10",
        "source": "file", "origin": "file", "from_file": ".python-version", "valid_from": "2026-06-01",
    }))
    assert not r1.is_error
    m1 = r1.structured_content["memory_id"]
    assert r1.structured_content["memory"]["from_file"] == str(cfg.resolve())

    # 2. Replace with newer version
    r2 = run(call(server, "update_memory", {
        "action": "replace", "target_id": m1, "subject": "server-a", "attribute": "python_version",
        "value": "3.12", "source": "terminal", "origin": "tool", "valid_from": "2026-07-01",
    }))
    assert not r2.is_error

    # 3. Search & inspect
    hits = run(call(server, "search_memory", {"query": "server-a python"}))
    assert hits.structured_content["results"][0]["value"] == "3.12"

    insp = run(call(server, "inspect_subject", {"subject": "server-a"}))
    assert insp.structured_content["facts"][0]["value"] == "3.12"
    assert len(insp.structured_content["facts"][0]["history"]) == 2

    # 4. Bitemporal time_travel
    past = run(call(server, "time_travel", {"subject": "server-a", "attribute": "python_version", "date": "2026-06-15", "mode": "as_of"}))
    assert past.structured_content["value"] == "3.10"

    # 5. Dispute and resolve_dispute
    d1 = run(call(server, "update_memory", {"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "source": "pm", "confidence": 0.8}))
    d2 = run(call(server, "update_memory", {"action": "dispute", "target_id": d1.structured_content["memory_id"], "subject": "shop", "attribute": "launch_date", "value": "2026-09-15", "source": "cto", "confidence": 0.8}))
    qid = d2.structured_content["question_id"]
    oq = run(call(server, "open_questions"))
    assert len(oq.structured_content["questions"]) == 1

    res = run(call(server, "resolve_dispute", {"question_id": qid, "chosen_id": d2.structured_content["memory_id"], "mode": "correct"}))
    assert not res.is_error
    assert db.current("shop", "launch_date", project="infra")["value"] == "2026-09-15"


def test_update_memory_with_free_text_note_and_sync_sessions(tmp_path):
    claude_dir = tmp_path / ".claude"
    sess = claude_dir / "projects" / "app" / "s1.jsonl"
    sess.parent.mkdir(parents=True)
    sess.write_text(json.dumps({"type": "user", "cwd": "/Users/demo/code/app", "timestamp": "2026-07-01T10:00:00Z", "message": {"content": "App uses Postgres 16."}}) + "\n")

    responses = iter([
        {"summary": "", "open_tasks": [], "operations": [{"action": "add", "subject": "api", "attribute": "port", "value": "8080", "project": "app", "source": "user", "origin": "user", "confidence": 0.85}]},
        {"summary": "App uses Postgres 16.", "open_tasks": [], "operations": [{"action": "add", "subject": "db", "attribute": "engine", "value": "Postgres 16", "project": "app", "source": "user", "origin": "user", "confidence": 0.85}]},
    ])
    curator = Curator(runner=lambda args, prompt: json.dumps({"structured_output": next(responses), "total_cost_usd": 0.001, "modelUsage": {"haiku": {}}}))
    db = MemoryDB(":memory:")
    server = build_server(db, project="app", curator=curator, claude_dir=claude_dir)

    r_note = run(call(server, "update_memory", {"note": "The API listens on port 8080"}))
    assert not r_note.is_error
    assert db.current("api", "port", project="app")["value"] == "8080"

    r_sync = run(call(server, "sync_sessions"))
    assert not r_sync.is_error
    assert r_sync.structured_content["sync"]["synced"] == 1
    assert db.current("db", "engine", project="app")["value"] == "Postgres 16"


def test_secret_refusal_and_purge_over_mcp(tmp_path):
    db = MemoryDB(str(tmp_path / "m.db"))
    server = build_server(db, project="app")

    bad = run(call(server, "update_memory", {"action": "add", "subject": "stripe", "attribute": "key", "value": "sk_live_1234567890abcdef1234"}))
    assert bad.is_error

    run(call(server, "update_memory", {"action": "add", "subject": "shop", "attribute": "note", "value": "temp-secret-token-999"}))
    purged = run(call(server, "purge_memory", {"subject": "shop", "attribute": "note"}))
    assert not purged.is_error
    assert purged.structured_content["compacted"] is True
    db.close()
