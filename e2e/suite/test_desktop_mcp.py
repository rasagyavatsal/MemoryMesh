"""The MCP server exactly as Claude Desktop starts it on Linux, without the Desktop app itself.

`memorymesh install` writes a command into ~/.config/Claude/claude_desktop_config.json; these tests
start that exact command and talk to it, once with the `mcp` client library and once over raw stdio.
"""

from __future__ import annotations

import asyncio
import json
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from harness import Box
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TOOLS = {"update_memory", "search_memory", "inspect_memory", "resolve_dispute", "sync_sessions", "purge_memory"}


@pytest.fixture(scope="module")
def desktop(scratch):
    box = Box(Path(tempfile.mkdtemp(prefix="desktop-mcp-", dir=scratch)), "desktop-mcp")
    env = box.env(PATH=f"{box.home}/.local/bin:{box.env()['PATH']}")
    (box.home / ".config" / "Claude").mkdir(parents=True)
    tool = box.run(["uv", "tool", "install", "--python", "3.14", str(box.checkout)], env=env, timeout=300, label="uv-tool")
    assert tool.rc == 0, tool.stderr[-1500:]
    inst = box.run(["memorymesh", "install", "--yes"], env=env, timeout=120, label="mm-install")
    assert inst.rc == 0, inst.stdout[-1500:]
    cfg = json.loads((box.home / ".config" / "Claude" / "claude_desktop_config.json").read_text())
    box.server = cfg["mcpServers"]["memorymesh"]
    (box.logs / "claude_desktop_config.json").write_text(json.dumps(cfg, indent=1))
    yield box
    box.save_db()


class Raw:
    """The configured server command spoken to over raw newline-delimited JSON-RPC."""

    def __init__(self, box: Box, mm_home: Path | None = None):
        env = box.env(**({"MEMORYMESH_HOME": str(mm_home)} if mm_home else {}))
        self.start = time.monotonic()
        self.proc = subprocess.Popen(
            [box.server["command"], *box.server["args"]], cwd="/", env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        self.ids = iter(range(1, 10_000))

    def request(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        rid = next(self.ids)
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.proc.stdout], [], [], 0.5)
            if ready:
                line = self.proc.stdout.readline()
                if not line:
                    break
                msg = json.loads(line)
                if msg.get("id") == rid:
                    return msg
        raise AssertionError(f"no reply to {method} within {timeout}s (stderr: {self._stderr()})")

    def initialize(self) -> dict:
        reply = self.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"},
        }, timeout=60)
        self.ready_after = time.monotonic() - self.start
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        return reply["result"]

    def call(self, tool: str, **args) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": args})["result"]

    def close(self, timeout: float = 10) -> int:
        self.proc.stdin.close()
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise AssertionError(f"the server did not exit within {timeout}s of stdin closing") from None

    def _stderr(self) -> str:
        if self.proc.poll() is None:
            return "(still running)"
        return self.proc.stderr.read()[-800:]


def test_config_points_at_desktop_mode(desktop):
    assert Path(desktop.server["command"]).is_file(), desktop.server
    assert desktop.server["args"] == ["-m", "memorymesh", "mcp", "--client", "desktop"]
    assert "/.local/share/uv/tools/" in desktop.server["command"], "expected the uv tool's own interpreter"


def test_tools_resource_prompt_and_instructions(desktop):
    async def check():
        params = StdioServerParameters(command=desktop.server["command"], args=desktop.server["args"],
                                       env=desktop.env(), cwd="/")
        with open(desktop.logs / "mcp-client-stderr.log", "w") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as s:
                init = await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                resources = {str(r.uri) for r in (await s.list_resources()).resources}
                empty = (await s.read_resource("memorymesh://briefing")).contents[0].text
                prompts = {p.name for p in (await s.list_prompts()).prompts}
                prompt = await s.get_prompt("remember", {"note": "e2e-desk uses the Fira Code font"})
                stored = await s.call_tool("update_memory", {
                    "action": "add", "subject": "e2e-desk", "attribute": "font", "value": "Fira Code", "scope": "global"})
                briefing = (await s.read_resource("memorymesh://briefing")).contents[0].text
                return init, tools, resources, empty, prompts, prompt, stored, briefing

    init, tools, resources, empty, prompts, prompt, stored, briefing = asyncio.run(asyncio.wait_for(check(), 120))
    assert TOOLS <= tools, f"missing tools: {TOOLS - tools}"
    assert "memorymesh://briefing" in resources
    assert prompts == {"remember"} or "remember" in prompts
    text = json.dumps(prompt.model_dump(), default=str)
    assert "update_memory" in text and "Fira Code" in text
    assert "proactive" in (init.instructions or "").lower() and "Claude Desktop" in (init.instructions or "")
    assert not stored.is_error, stored
    assert "e2e-desk.font = Fira Code" in briefing, briefing
    assert empty, "the briefing resource returned nothing"


def test_startup_time_and_clean_exit(desktop):
    srv = Raw(desktop)
    info = srv.initialize()
    assert info["serverInfo"]["name"] == "memorymesh"
    assert srv.ready_after < 5, f"warm start took {srv.ready_after:.1f}s"
    assert srv.close() == 0
    (desktop.logs / "startup.json").write_text(json.dumps({"warm_seconds": round(srv.ready_after, 2)}))


def test_cold_first_start_with_no_memory_folder(desktop):
    fresh = desktop.root / "fresh-home" / "memorymesh"
    shutil.rmtree(fresh.parent, ignore_errors=True)
    srv = Raw(desktop, mm_home=fresh)
    srv.initialize()
    assert srv.ready_after < 15, f"cold start took {srv.ready_after:.1f}s"
    found = srv.call("search_memory", query="anything")
    assert not found.get("isError"), found
    assert srv.close() == 0
    assert (fresh / "memory.db").exists(), "the first start did not create the database"


def test_two_copies_at_once_share_the_database(desktop):
    a, b = Raw(desktop), Raw(desktop)
    a.initialize()
    b.initialize()
    ra = a.call("update_memory", action="add", subject="e2e-twin", attribute="left", value="alpha", scope="global")
    rb = b.call("update_memory", action="add", subject="e2e-twin", attribute="right", value="beta", scope="global")
    assert not ra.get("isError") and not rb.get("isError"), (ra, rb)
    seen = json.dumps(a.call("inspect_memory", subject="e2e-twin"))
    assert "alpha" in seen and "beta" in seen, seen
    assert a.close() == 0 and b.close() == 0
    leftovers = desktop.own_processes("memorymesh")
    assert not leftovers, leftovers
