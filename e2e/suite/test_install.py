"""Installing MemoryMesh into a real Claude Code: plugin route, standalone route, and uninstalling."""

from __future__ import annotations

import json

from harness import PLUGIN

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")
TOOLS = ("update_memory", "search_memory", "inspect_memory", "resolve_dispute", "sync_sessions", "purge_memory")


def _skills(box) -> list[str]:
    return sorted(p.parent.name for p in (box.checkout / "skills").glob("*/SKILL.md"))


def _fired(run) -> dict[str, list[dict]]:
    """Hook responses grouped by event name."""
    out: dict[str, list[dict]] = {}
    for e in run.hooks():
        if e.get("subtype") != "hook_response":
            continue
        name = str(e.get("hook_event") or e.get("hook_event_name") or str(e.get("hook_name", "")).split(":")[0])
        out.setdefault(name, []).append(e)
    return out


def _check_session(run, server_part: str, skill_prefix: str) -> None:
    assert run.rc == 0, f"claude exited {run.rc}: {run.stderr[-800:]}"
    assert run.mcp_status(server_part) == "connected", f"MCP server status: {run.init.get('mcp_servers')}"
    names = [t for t in run.init.get("tools") or [] if "memorymesh" in t]
    for tool in TOOLS:
        assert any(n.endswith("__" + tool) for n in names), f"tool {tool} missing; MemoryMesh tools seen: {names}"
    listed = json.dumps({k: run.init.get(k) for k in ("skills", "slash_commands")})
    for skill in ("remember",):
        assert f"{skill_prefix}{skill}" in listed, f"skill {skill_prefix}{skill} not registered: {listed[:600]}"
    fired = _fired(run)
    for event in HOOK_EVENTS:
        assert event in fired, f"{event} hook never ran; hook events seen: {sorted(fired)}"
        for e in fired[event]:
            assert e.get("exit_code", 0) == 0 and e.get("outcome", "success") == "success", f"{event} hook failed: {e}"


def test_plugin_installs_from_local_marketplace(box):
    box.install_plugin()
    listed = box.claude("plugin", "list")
    assert listed.rc == 0 and "memorymesh" in listed.stdout

    details = box.claude("plugin", "details", PLUGIN)
    assert details.rc == 0, details.stderr[-800:]
    text = details.stdout.lower()
    for word in ("memorymesh", "remember", "sessionstart", "userpromptsubmit", "stop", "posttooluse"):
        assert word in text, f"`claude plugin details` does not mention {word}:\n{details.stdout[-1500:]}"
    assert _skills(box), "the checkout has no skills folder"
    for skill in _skills(box):
        assert skill in text, f"skill {skill} missing from plugin details"

    box.warm()
    box.wait_idle()
    run = box.ask("Run the shell command `python3 --version` with the Bash tool, then reply with just its output.")
    _check_session(run, "memorymesh", "memorymesh:")
    box.wait_idle()


def test_standalone_memorymesh_install_route(box):
    env = box.env(PATH=f"{box.home}/.local/bin:{box.env()['PATH']}")
    (box.home / ".config" / "Claude").mkdir(parents=True)  # makes the installer offer Claude Desktop too
    tool = box.run(["uv", "tool", "install", "--python", "3.14", str(box.checkout)], env=env, timeout=300, label="uv-tool")
    assert tool.rc == 0, tool.stderr[-1500:]

    inst = box.run(["memorymesh", "install", "--yes"], env=env, timeout=120, label="mm-install")
    assert inst.rc == 0, inst.stdout[-1500:] + inst.stderr[-800:]
    settings = json.loads((box.config / "settings.json").read_text())
    assert set(settings["hooks"]) >= set(HOOK_EVENTS)
    assert "memorymesh" in json.loads((box.config / ".claude.json").read_text())["mcpServers"]
    assert (box.config / "skills" / "remember" / "SKILL.md").exists()
    desktop = json.loads((box.home / ".config" / "Claude" / "claude_desktop_config.json").read_text())
    assert desktop["mcpServers"]["memorymesh"]["args"][-2:] == ["--client", "desktop"]

    run = box.ask(
        "Call the memorymesh update_memory tool once with action='add', subject='e2e-standalone', "
        "attribute='colour', value='teal', scope='global'. Then run `python3 --version` with Bash and reply done.",
        env=env,
    )
    _check_session(run, "memorymesh", "")
    box.wait_idle()
    assert box.live("e2e-standalone", "colour"), "the fact stored through the standalone install is not in the DB"

    again = box.run(["memorymesh", "install", "--yes"], env=env, timeout=120, label="mm-install-again")
    assert again.rc == 0 and "nothing to change" in again.stdout.lower()

    gone = box.run(["memorymesh", "install", "--uninstall", "--yes"], env=env, timeout=120, label="mm-uninstall")
    assert gone.rc == 0, gone.stdout[-1500:] + gone.stderr[-800:]
    settings = json.loads((box.config / "settings.json").read_text())
    assert "memorymesh" not in json.dumps(settings.get("hooks", {}))
    assert "memorymesh" not in (json.loads((box.config / ".claude.json").read_text()).get("mcpServers") or {})
    assert not (box.config / "skills" / "remember").exists()
    desktop = json.loads((box.home / ".config" / "Claude" / "claude_desktop_config.json").read_text())
    assert "memorymesh" not in desktop.get("mcpServers", {})
    assert box.db.exists() and box.live("e2e-standalone", "colour"), "uninstall must keep the database"

    after = box.ask("Reply with just the word ok.", env=env)
    assert after.rc == 0 and after.mcp_status("memorymesh") == "missing"


def test_plugin_uninstall_keeps_database(installed):
    box = installed
    box.mm_store("e2e-keep", "flavour", "mint")
    gone = box.claude("plugin", "uninstall", PLUGIN)
    assert gone.rc == 0, gone.stderr[-800:]
    assert "memorymesh" not in box.claude("plugin", "list").stdout
    assert box.db.exists(), "plugin uninstall deleted the database"
    assert box.live("e2e-keep", "flavour")[0]["value"] == "mint"
    run = box.ask("Reply with just the word ok.")
    assert run.rc == 0 and run.mcp_status("memorymesh") == "missing"
