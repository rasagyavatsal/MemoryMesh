"""The session digest: what /memorymesh reads from Claude Code's saved sessions."""

import asyncio
import json
import os

import pytest
from mcp import Client

from memorymesh import MemoryMesh
from memorymesh.mcp_server import build_server
from memorymesh import sessions
from memorymesh.sessions import MAX_PROMPT, digest, project_of

# Built from parts so no scanner mistakes this file for a leak.
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def user(text, folder, stamp="2026-12-01T10:00:00Z", **extra):
    return {"type": "user", "cwd": folder, "timestamp": stamp,
            "message": {"role": "user", "content": text}, **extra}


def reply(blocks, stamp="2026-12-01T10:01:00Z"):
    return {"type": "assistant", "timestamp": stamp,
            "message": {"role": "assistant", "content": blocks}}


def write(claude, name, records, mtime):
    path = claude / "projects" / "-tmp-x" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in records) + "\n")
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def setup(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setattr(sessions, "TEMP_ROOTS", ())  # pytest's folders are temporary too
    shop, blog = tmp_path / "shop", tmp_path / "blog"
    for repo in (shop, blog):
        (repo / ".git").mkdir(parents=True)
    worktree = shop / ".claude" / "worktrees" / "fix-cart"
    worktree.mkdir(parents=True)
    write(claude, "older", [
        user("Move the shop database to eu-west-1", str(shop), "2026-11-20T09:00:00Z"),
        reply([{"type": "text", "text": "Moved it."}], "2026-11-20T09:05:00Z"),
    ], 1_000)
    write(claude, "newer", [
        {"type": "custom-title", "customTitle": "Fix the cart total"},
        "this line is not JSON",
        user("<system-reminder>\nnoise the user didn't type\n</system-reminder>", str(worktree),
             turnOrigin="host_synthetic"),
        user("<task-notification>\n<status>completed</status>\n</task-notification>", str(worktree)),
        user([{"type": "text", "text": f"The cart total is wrong; my token is {TOKEN}"}], str(worktree)),
        reply([{"type": "thinking", "thinking": "hmm"},
               {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}}]),
        user([{"type": "tool_result", "tool_use_id": "t1", "content": "3 failed"}], str(worktree)),
        user("a subagent's prompt", str(worktree), isSidechain=True),
        user("Summary of the work so far: the cart rounds twice.", str(worktree), isCompactSummary=True),
        user("<command-message>remember is running…</command-message>\n"
             "<command-name>/remember</command-name>\n<command-args>prices are in cents</command-args>",
             str(worktree)),
        user("/memorymesh", str(worktree)),
        user("x" * (MAX_PROMPT * 2), str(worktree)),
        reply([{"type": "text", "text": "Fixed the rounding; want me to open a PR?"}], "2026-12-01T11:00:00Z"),
    ], 3_000)
    write(claude, "blog", [user("Write the launch post", str(blog))], 2_000)
    write(claude, "empty", [user("/memorymesh", str(shop))], 4_000)
    memory_dir = claude / "projects" / "-tmp-x" / "memory"
    memory_dir.mkdir()
    (memory_dir / "MEMORY.md").write_text("The shop uses Stripe in test mode.")
    return claude


def test_digest_keeps_what_the_work_was_about_and_drops_the_rest(setup):
    d = digest("shop")
    assert [s["id"] for s in d["sessions"]] == ["newer", "older"]
    s = d["sessions"][0]
    assert s["project"] == "shop" and s["title"] == "Fix the cart total"
    assert s["prompts"][0] == "The cart total is wrong; my token is [secret removed]"
    assert s["prompts"][1] == "/remember prices are in cents"
    assert len(s["prompts"]) == 3 and s["prompts"][2].endswith(" …")
    assert len(s["prompts"][2]) <= MAX_PROMPT + 2
    assert s["summary"] == "Summary of the work so far: the cart rounds twice."
    assert s["last_reply"] == "Fixed the rounding; want me to open a PR?"
    assert s["started"] == "2026-12-01T10:00:00Z" and s["ended"] == "2026-12-01T11:00:00Z"
    text = json.dumps(d)
    assert TOKEN not in text and "noise" not in text and "subagent" not in text and "3 failed" not in text
    assert d["claude_memories"] == [{"project": "shop", "file": "MEMORY.md",
                                     "text": "The shop uses Stripe in test mode."}]


def test_digest_covers_every_project_and_counts_what_it_leaves_out(setup):
    assert [s["project"] for s in digest(None)["sessions"]] == ["shop", "blog", "shop"]
    d = digest(None, sessions=1)
    assert [s["id"] for s in d["sessions"]] == ["newer"] and d["left_out"] == 2
    d = digest(None, budget=10)  # the newest always fits; the rest wait for a bigger budget
    assert [s["id"] for s in d["sessions"]] == ["newer"] and d["left_out"] == 2
    for n in range(4):
        write(setup, f"blog-{n}", [user(f"Draft post {n}", str(setup.parent / "blog"))], 5_000 + n)
    d = digest(None)  # the blog's four new sessions don't push the shop out
    assert [s["project"] for s in d["sessions"]] == ["blog", "blog", "blog", "shop", "shop"]
    assert d["left_out"] == 2
    d = digest("blog")
    assert len(d["sessions"]) == 5 and d["left_out"] == 0


def test_no_saved_sessions_is_an_empty_digest(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "nothing"))
    assert digest(None) == {"sessions": [], "left_out": 0, "claude_memories": []}


def test_a_brief_from_another_session_is_kept(setup):
    write(setup, "side", [user("<system-reminder>linked sessions</system-reminder>\nBackground: fix "
                               "the cart rounding", str(setup.parent / "shop"), turnOrigin="host_synthetic")],
          9_000)
    assert digest("shop")["sessions"][0]["prompts"] == ["Background: fix the cart rounding"]


def test_sessions_in_a_temporary_folder_are_left_out_of_every_project(setup, monkeypatch):
    monkeypatch.setattr(sessions, "TEMP_ROOTS", ((setup.parent / "blog").resolve(),))
    assert [s["project"] for s in digest(None)["sessions"]] == ["shop", "shop"]
    assert [s["project"] for s in digest("blog")["sessions"]] == ["blog"]  # asked for by name


def test_a_worktree_belongs_to_its_repository(tmp_path):
    (tmp_path / "shop" / ".git").mkdir(parents=True)
    assert project_of(str(tmp_path / "shop" / ".claude" / "worktrees" / "x")) == "shop"
    assert project_of("") == ""


def test_session_digest_over_mcp_writes_and_opens_the_graph(setup, tmp_path, monkeypatch):
    from memorymesh import viewer
    opened = []
    monkeypatch.setattr(viewer, "open_in_browser", lambda page: opened.append(page) or True)
    memory = MemoryMesh(":memory:")
    memory.ingest({"subject": "shop-db", "attribute": "region", "value": "eu-west-1",
                   "source": "user", "project": "shop"})
    graph = tmp_path / "out" / "memory.html"

    async def go(**args):
        async with Client(build_server(memory, "shop", graph=graph)) as client:
            return (await client.call_tool("session_digest", args)).structured_content
    d = asyncio.run(go())
    assert [s["id"] for s in d["sessions"]] == ["newer", "older"]
    assert d["memory"]["profile"][0]["value"] == "eu-west-1"
    assert d["memory"]["questions"] == [] and d["graph"] == str(graph.resolve())
    assert graph.exists() and d["graph_opened"] is True and opened == [graph.resolve()]
    d = asyncio.run(go(open_graph=False))
    assert d["graph_opened"] is False and len(opened) == 1


def test_show_graph_draws_facts_stored_after_the_digest(setup, tmp_path, monkeypatch):
    from memorymesh import viewer
    monkeypatch.setattr(viewer, "open_in_browser", lambda page: True)
    graph = tmp_path / "memory.html"

    async def go():
        async with Client(build_server(MemoryMesh(":memory:"), "shop", graph=graph)) as client:
            d = (await client.call_tool("session_digest", {"open_graph": False})).structured_content
            stored = (await client.call_tool("remember", {
                "subject": "shop-db", "attribute": "region", "value": "eu-west-1", "source": "user",
                "origin": "user", "quote": "Move the shop database to eu-west-1",
                "valid_from": d["sessions"][-1]["started"]})).structured_content
            return d, stored, (await client.call_tool("show_graph", {})).structured_content
    d, stored, shown = asyncio.run(go())
    assert d["graph_opened"] is False and "eu-west-1" not in d.get("graph_error", "")
    assert stored["action"] == "add"
    assert shown == {"graph": str(graph.resolve()), "graph_opened": True}
    assert "eu-west-1" in graph.read_text()
