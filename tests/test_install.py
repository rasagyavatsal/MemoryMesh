"""memorymesh install / uninstall against a temporary HOME and a stand-in `claude` command."""

import io
import json
import os
import stat
import sys
import textwrap

import pytest

from memorymesh import hook, install
from memorymesh.db import MemoryDB

FAKE_CLAUDE = textwrap.dedent('''\
    #!{python}
    import json, os, sys
    path = os.path.join(os.environ["HOME"], ".claude.json")
    data = json.load(open(path)) if os.path.exists(path) else {{}}
    args = sys.argv[1:]
    with open(os.path.join(os.environ["HOME"], "claude-calls.log"), "a") as log:
        log.write(" ".join(args) + "\\n")
    assert args[0] == "mcp" and "--scope" in args and args[args.index("--scope") + 1] == "user"
    if args[1] == "add":
        cut = args.index("--")
        name = args[cut - 1]
        data.setdefault("mcpServers", {{}})[name] = {{
            "type": "stdio", "command": args[cut + 1], "args": args[cut + 2:], "env": {{}}}}
    elif args[1] == "remove":
        data["mcpServers"].pop(args[2])
    json.dump(data, open(path, "w"))
''')


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / ".claude").mkdir(parents=True)
    (h / ".claude" / "CLAUDE.md").write_text("# My rules\n\nUse British spelling.\n")
    (h / ".claude" / "settings.json").write_text(json.dumps({
        "model": "opus",
        "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
        },
    }))
    (h / ".claude.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}))
    return h


@pytest.fixture
def claude(tmp_path):
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir()
    path.write_text(FAKE_CLAUDE.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def run(home, claude, remove=False, dry_run=False, answer="y", memory="n", **kw):
    out = io.StringIO()
    code = install.run(remove=remove, yes=False, dry_run=dry_run, home=home, claude=claude, out=out,
                       ask=lambda q: memory if "auto-memory" in q else answer, **kw)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def _no_outside_sign_in(monkeypatch):
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


def snapshot(home):
    return {str(p.relative_to(home)): p.read_text() for p in sorted(home.rglob("*"))
            if p.is_file() and p.name != "claude-calls.log"}


def test_install_sets_everything_up_and_keeps_what_was_there(home, claude):
    code, out = run(home, claude)
    assert code == 0 and "will add" in out and "Undo with `memorymesh install --uninstall`" in out

    server = json.loads((home / ".claude.json").read_text())
    assert server["mcpServers"]["memorymesh"]["command"] == sys.executable
    assert server["mcpServers"]["memorymesh"]["args"] == ["-m", "memorymesh", "mcp"]
    assert server["mcpServers"]["other"] == {"command": "x"} and server["theme"] == "dark"

    md = (home / ".claude" / "CLAUDE.md").read_text()
    assert md.startswith("# My rules\n\nUse British spelling.\n\n<!-- memorymesh:start -->")
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    starts = settings["hooks"]["SessionStart"]
    assert starts[0]["hooks"][0]["command"] == "echo hi"
    assert "memorymesh hook session-start" in starts[1]["hooks"][0]["command"]
    assert settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"].endswith("memorymesh hook prompt")
    stops = settings["hooks"]["Stop"]
    assert stops[0]["hooks"][0]["command"] == "say done"
    assert stops[1]["hooks"][0]["command"].endswith("memorymesh hook after-answer")
    post = settings["hooks"]["PostToolUse"]
    assert post[0]["matcher"] == "Bash|Edit|Write"
    assert post[0]["hooks"][0]["command"].endswith("memorymesh hook tool-output")
    assert settings["model"] == "opus"

    skill = (home / ".claude" / "skills" / "remember" / "SKILL.md").read_text()
    assert "name: remember" in skill and "$ARGUMENTS" in skill and "update_memory" in skill
    assert not (home / ".claude" / "skills" / "memorymesh").exists()


def test_install_twice_changes_nothing_the_second_time(home, claude):
    run(home, claude)
    before = snapshot(home)
    calls = (home / "claude-calls.log").read_text()
    code, out = run(home, claude, answer="n")
    assert code == 0 and "Already set up; nothing to change." in out
    assert snapshot(home) == before
    assert (home / "claude-calls.log").read_text() == calls


def test_dry_run_and_declining_change_nothing(home, claude):
    before = snapshot(home)
    code, out = run(home, claude, dry_run=True)
    assert code == 0 and "Dry run" in out and snapshot(home) == before
    code, out = run(home, claude, answer="n")
    assert code == 1 and "Nothing was changed" in out and snapshot(home) == before


def test_uninstall_removes_only_what_install_added(home, claude):
    before = snapshot(home)
    run(home, claude)
    code, out = run(home, claude, remove=True)
    assert code == 0 and "memory is still in" in out
    after = snapshot(home)
    assert json.loads(after[".claude.json"]) == json.loads(before[".claude.json"])
    assert json.loads(after[".claude/settings.json"]) == json.loads(before[".claude/settings.json"])
    assert after[".claude/CLAUDE.md"] == before[".claude/CLAUDE.md"]
    assert not (home / ".claude" / "skills" / "remember").exists()
    assert not (home / ".claude" / "skills" / "memorymesh").exists()
    code, out = run(home, claude, remove=True)
    assert "Nothing to change." in out


def test_a_users_own_remember_skill_is_left_alone(home, claude):
    mine = home / ".claude" / "skills" / "remember" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: remember\n---\nmy own\n")
    code, out = run(home, claude)
    assert "skipped" in out and mine.read_text().endswith("my own\n")
    run(home, claude, remove=True)
    assert mine.exists()


def test_without_the_claude_command_it_prints_what_to_run(home):
    code, out = run(home, claude="")
    assert code == 1 and "claude mcp add --scope user memorymesh --" in out
    assert "memorymesh" not in json.loads((home / ".claude.json").read_text())["mcpServers"]


def test_desktop_config_is_auto_detected_and_removed(home, claude):
    cfg = install.Installer(home=home).desktop_config()
    cfg.parent.mkdir(parents=True)
    code, out = run(home, claude)
    assert code == 0 and "Claude Code and Claude Desktop" in out
    assert json.loads(cfg.read_text())["mcpServers"]["memorymesh"]["args"] == ["-m", "memorymesh", "mcp", "--client", "desktop"]
    run(home, claude, remove=True)
    assert json.loads(cfg.read_text())["mcpServers"] == {}


def test_desktop_only_machine_installs_cleanly_without_claude_cli(tmp_path):
    h = tmp_path / "desktop-only"
    cfg = install.Installer(home=h, claude="").desktop_config()
    cfg.parent.mkdir(parents=True)
    code, out = run(h, claude="")
    assert code == 0 and "Claude Desktop" in out and "Claude Code" not in out
    assert json.loads(cfg.read_text())["mcpServers"]["memorymesh"]["args"] == ["-m", "memorymesh", "mcp", "--client", "desktop"]
    assert not (h / ".claude").exists()
    code2, _ = run(h, claude="", remove=True)
    assert code2 == 0 and json.loads(cfg.read_text())["mcpServers"] == {}


def test_broken_settings_are_reported_not_overwritten(home, claude):
    (home / ".claude" / "settings.json").write_text("{not json")
    with pytest.raises(SystemExit, match="not valid JSON"):
        run(home, claude)
    assert (home / ".claude" / "settings.json").read_text() == "{not json"


def test_session_start_hook_lists_the_projects_questions_and_stale_facts(tmp_path):
    db = str(tmp_path / "memory.db")
    m = MemoryDB(db)
    d1 = m.apply_op({"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-15", "source": "pm", "confidence": 0.8, "project": "client-shop", "learned_at": "2026-08-01"})
    m.apply_op({"action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-22", "source": "cto", "confidence": 0.8, "project": "client-shop", "learned_at": "2026-08-02"})
    d2 = m.apply_op({"action": "add", "subject": "api", "attribute": "port", "value": "1", "source": "pm", "confidence": 0.8, "project": "client-api", "learned_at": "2026-08-03"})
    m.apply_op({"action": "dispute", "target_id": d2["memory_id"], "value": "2", "source": "cto", "confidence": 0.8, "project": "client-api", "learned_at": "2026-08-04"})
    m.close()
    repo = tmp_path / "client-shop"
    (repo / ".git").mkdir(parents=True)
    text = hook.session_start(json.dumps({"cwd": str(repo), "source": "startup"}), db=db, auto_sync=False)
    assert "project 'client-shop'" in text and "shop.launch_date" in text
    assert "port" not in text
    assert hook.session_start(json.dumps({"cwd": str(tmp_path / "elsewhere")}), db=db, auto_sync=False) == ""
    assert hook.session_start("", db=str(tmp_path / "missing.db"), auto_sync=False) == ""
    assert not (tmp_path / "missing.db").exists()


def test_cli_install_dry_run_touches_nothing(home, claude, monkeypatch, capsys):
    from memorymesh import cli
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(install.shutil, "which", lambda name: claude)
    before = snapshot(home)
    assert cli.main(["install", "--dry-run"]) == 0
    assert "will add" in capsys.readouterr().out and snapshot(home) == before
    assert cli.main(["install", "--yes"]) == 0
    assert cli.main(["install", "--yes"]) == 0
    assert "Already set up" in capsys.readouterr().out
    assert cli.main(["install", "--uninstall", "--yes"]) == 0
    assert os.path.exists(home / ".claude.json")


def test_an_earlier_install_gets_the_new_hooks_and_retires_old_skill(home, claude):
    run(home, claude)
    path = home / ".claude" / "settings.json"
    s = json.loads(path.read_text())
    del s["hooks"]["UserPromptSubmit"]
    del s["hooks"]["PostToolUse"]
    s["hooks"]["Stop"] = [g for g in s["hooks"]["Stop"] if "memorymesh" not in str(g)]
    path.write_text(json.dumps(s))
    old_skill = home / ".claude" / "skills" / "memorymesh" / "SKILL.md"
    old_skill.parent.mkdir(parents=True)
    old_skill.write_text(f"<!-- {install.SKILL_TAG} -->\nlegacy\n")
    code, out = run(home, claude)
    assert code == 0 and out.count("[will add]") == 3 and out.count("[will remove]") == 1 and out.count("[already set up]") == 4
    hooks = json.loads(path.read_text())["hooks"]
    assert hooks["UserPromptSubmit"] and hooks["PostToolUse"] and len(hooks["Stop"]) == 2 and len(hooks["SessionStart"]) == 2
    assert not old_skill.exists()


def test_a_users_own_bash_hooks_are_kept(home, claude):
    path = home / ".claude" / "settings.json"
    s = json.loads(path.read_text())
    theirs = {"matcher": "Bash", "hooks": [{"type": "command", "command": "log-bash"}]}
    s["hooks"]["PostToolUse"] = [theirs]
    path.write_text(json.dumps(s))
    run(home, claude)
    after = json.loads(path.read_text())["hooks"]["PostToolUse"]
    assert after[0] == theirs and after[1]["hooks"][0]["command"].endswith("memorymesh hook tool-output")
    run(home, claude, remove=True)
    assert json.loads(path.read_text())["hooks"]["PostToolUse"] == [theirs]


def test_install_refuses_a_python_that_uvx_or_pipx_may_delete(home, claude):
    out, before = io.StringIO(), snapshot(home)
    temp = str(home / ".cache" / "uv" / "archive-v0" / "AbC123" / "bin" / "python")
    code = install.run(remove=False, yes=True, dry_run=False, home=home, claude=claude, out=out, python=temp)
    assert code == 2 and f"uv tool install {install.SOURCE}" in out.getvalue()
    assert snapshot(home) == before
    assert not install.throwaway_python(str(home / ".local" / "share" / "uv" / "tools" / "memorymesh-agent" / "bin" / "python"))


def test_desktop_with_a_claude_folder_but_no_claude_command_sets_up_desktop_only(tmp_path):
    h = tmp_path / "desktop-made-claude-folder"
    (h / ".claude").mkdir(parents=True)  # Claude Desktop makes this on its own
    cfg = install.Installer(home=h, claude="").desktop_config()
    cfg.parent.mkdir(parents=True)
    code, out = run(h, claude="")
    assert code == 0 and "[skipped] Claude Code" in out and "needs you" not in out
    assert json.loads(cfg.read_text())["mcpServers"]["memorymesh"]["args"][-2:] == ["--client", "desktop"]
    assert not (h / ".claude" / "settings.json").exists()


def test_install_offers_to_turn_off_claude_codes_auto_memory_and_uninstall_turns_it_back_on(home, claude):
    settings = home / ".claude" / "settings.json"
    code, out = run(home, claude, memory="y")
    assert code == 0 and "auto-memory" in out and json.loads(settings.read_text())["autoMemoryEnabled"] is False
    code, out = run(home, claude, remove=True, memory="y")
    assert code == 0 and "autoMemoryEnabled" not in json.loads(settings.read_text())


def test_declining_the_auto_memory_offer_leaves_it_on(home, claude):
    run(home, claude, memory="n")
    assert "autoMemoryEnabled" not in json.loads((home / ".claude" / "settings.json").read_text())


def test_yes_only_mentions_auto_memory_unless_asked_to_turn_it_off(home, claude):
    out = io.StringIO()
    assert install.run(remove=False, yes=True, dry_run=False, home=home, claude=claude, out=out) == 0
    assert "--no-auto-memory" in out.getvalue()
    assert "autoMemoryEnabled" not in json.loads((home / ".claude" / "settings.json").read_text())
    out = io.StringIO()
    assert install.run(remove=False, yes=True, dry_run=False, home=home, claude=claude, out=out, no_auto_memory=True) == 0
    assert json.loads((home / ".claude" / "settings.json").read_text())["autoMemoryEnabled"] is False


def test_token_only_sign_in_gets_a_warning(home, claude, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-placeholder")
    _, out = run(home, claude, dry_run=True)
    assert "CLAUDE_CODE_OAUTH_TOKEN" in out and "memorymesh sync" in out
    (home / ".claude" / ".credentials.json").write_text("{}")
    _, out = run(home, claude, dry_run=True)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in out
