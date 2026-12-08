"""Tests for the streamlined agent-first MCP server (memorymesh.mcp_server)."""

from __future__ import annotations

import asyncio
import json

from mcp import Client

from memorymesh.curator import Curator, CuratorError
from memorymesh.db import MemoryDB
from memorymesh.mcp_server import DESKTOP_INSTRUCTIONS, INSTRUCTIONS, build_server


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
        "inspect_memory", "purge_memory", "resolve_dispute",
        "search_memory", "sync_sessions", "update_memory",
    ]


def test_update_search_time_travel_inspect_and_resolve(tmp_path):
    db = MemoryDB(":memory:")
    repo = tmp_path / "infra"
    repo.mkdir()
    cfg = repo / ".python-version"
    cfg.write_text("3.10\n")
    server = build_server(db, project="infra", folder=str(repo))

    r1 = run(call(server, "update_memory", {
        "action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.10",
        "source": "file", "origin": "file", "from_file": ".python-version", "valid_from": "2026-06-01",
    }))
    assert not r1.is_error
    m1 = r1.structured_content["memory_id"]
    assert r1.structured_content["memory"]["from_file"] == str(cfg.resolve())

    r2 = run(call(server, "update_memory", {
        "action": "replace", "target_id": m1, "subject": "server-a", "attribute": "python_version",
        "value": "3.12", "source": "terminal", "origin": "tool", "valid_from": "2026-07-01",
    }))
    assert not r2.is_error

    hits = run(call(server, "search_memory", {"query": "server-a python"}))
    assert hits.structured_content["results"][0]["value"] == "3.12"

    insp = run(call(server, "inspect_memory", {"subject": "server-a"}))
    assert insp.structured_content["facts"][0]["value"] == "3.12"
    assert len(insp.structured_content["facts"][0]["history"]) == 2

    insp_attr = run(call(server, "inspect_memory", {"subject": "server-a", "attribute": "python_version"}))
    assert len(insp_attr.structured_content["facts"]) == 1

    past = run(call(server, "inspect_memory", {"subject": "server-a", "attribute": "python_version", "date": "2026-06-15", "mode": "as_of"}))
    assert past.structured_content["value"] == "3.10"

    bad_tt = run(call(server, "inspect_memory", {"subject": "server-a", "date": "2026-06-15"}))
    assert bad_tt.is_error

    d1 = run(call(server, "update_memory", {"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "source": "pm", "confidence": 0.8}))
    d2 = run(call(server, "update_memory", {"action": "dispute", "target_id": d1.structured_content["memory_id"], "subject": "shop", "attribute": "launch_date", "value": "2026-09-15", "source": "cto", "confidence": 0.8}))
    qid = d2.structured_content["question_id"]
    oq = run(call(server, "search_memory", {"attention": True}))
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


def test_desktop_mode_instructions_briefing_resource_prompt_and_fallback():
    db = MemoryDB(":memory:")
    db.apply_op({"action": "add", "subject": "user", "attribute": "package_manager", "value": "uv", "source": "user", "confidence": 0.9})
    d1 = db.apply_op({"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "source": "pm", "confidence": 0.8})
    db.apply_op({"action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-15", "source": "cto", "confidence": 0.8})

    def fail_runner(args, prompt):
        raise CuratorError("claude CLI not found")

    server = build_server(db, client="desktop", curator=Curator(runner=fail_runner))
    assert server.instructions is not None
    assert DESKTOP_INSTRUCTIONS in server.instructions
    assert "package_manager = uv" in server.instructions
    assert "launch_date" in server.instructions

    async def inspect_mcp():
        async with Client(server) as client:
            resources = await client.list_resources()
            brief = await client.read_resource("memorymesh://briefing")
            prompts = await client.list_prompts()
            rem = await client.get_prompt("remember", {"note": "I prefer ruff"})
            err = await client.call_tool("update_memory", {"note": "I prefer ruff"})
            return resources, brief, prompts, rem, err

    resources, brief, prompts, rem, err = run(inspect_mcp())
    assert any(str(r.uri) == "memorymesh://briefing" for r in resources.resources)
    assert "package_manager = uv" in brief.contents[0].text
    assert any(p.name == "remember" for p in prompts.prompts)
    assert "structured fields" in rem.messages[0].content.text
    assert err.is_error and "structured fields" in err.content[0].text


def _opened(claude_dir, folder: str) -> None:
    d = claude_dir / "projects" / folder.replace("/", "-")
    d.mkdir(parents=True)
    (d / "s1.jsonl").write_text(json.dumps({"cwd": folder, "timestamp": "2026-12-01T10:00:00Z"}) + "\n")


def test_update_memory_refuses_a_project_name_nobody_uses(tmp_path):
    db = MemoryDB(":memory:")
    server = build_server(db, project="e2e-app", claude_dir=tmp_path)
    fact = {"action": "add", "subject": "e2e-api", "attribute": "python_version", "value": "3.11"}
    bad = run(call(server, "update_memory", {**fact, "project": "e2e-api"}))
    assert bad.is_error and "not a known project" in bad.content[0].text and "'e2e-app'" in bad.content[0].text
    assert db.projects() == []
    for ok in ({}, {"project": "e2e-app"}, {"scope": "global"}):
        assert not run(call(server, "update_memory", {**fact, **ok})).is_error
    assert db.projects() == ["e2e-app"]


def test_update_memory_accepts_projects_with_facts_or_opened_folders(tmp_path):
    db = MemoryDB(":memory:")
    db.apply_op({"action": "add", "subject": "db", "attribute": "engine", "value": "postgres", "project": "billing"})
    _opened(tmp_path, "/Users/me/code/shop-web")
    _opened(tmp_path, "/Users/me/code/my-api")
    server = build_server(db, project="e2e-app", claude_dir=tmp_path)
    fact = {"action": "add", "subject": "api", "attribute": "port", "value": "80"}
    for proj in ("billing", "shop-web"):
        assert not run(call(server, "update_memory", {**fact, "project": proj})).is_error, proj
    # A folder named my-api ends in "-api", but its project is my-api, not api.
    assert run(call(server, "update_memory", {**fact, "project": "api"})).is_error
