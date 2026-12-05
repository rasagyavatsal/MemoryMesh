"""Install and uninstall MemoryMesh integration for Claude Code and Claude Desktop."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import paths

SERVER, SOURCE = "memorymesh", "git+https://github.com/rasagyavatsal/MemoryMesh"
MARK_START, MARK_END, SKILL_TAG = "<!-- memorymesh:start -->", "<!-- memorymesh:end -->", "installed by `memorymesh install`"
THROWAWAY = re.compile(r"[/\\](archive-v\d+|builds-v\d+)[/\\]|[/\\]pipx[/\\]\.cache[/\\]")
LABELS = {"add": "will add", "update": "will update", "remove": "will remove", "ok": "already set up", "absent": "not installed", "skip": "skipped", "manual": "needs you"}
DONE = {"add": "added", "update": "updated", "remove": "removed"}
HOOKS = {
    "SessionStart": ("session-start", "A SessionStart hook that syncs sessions, checks files, and injects memory briefing", ""),
    "UserPromptSubmit": ("prompt", "A UserPromptSubmit hook that automatically recalls relevant facts on every message", ""),
    "Stop": ("after-answer", "A Stop hook that checks after every Claude reply for memory updates in the background", ""),
    "PostToolUse": ("tool-output", "A PostToolUse hook that watches Bash version output and edited source files", "Bash|Edit|Write"),
}
CLAUDE_MD = (
    f"{MARK_START}\n## MemoryMesh (personal memory)\n\n"
    "MemoryMesh is my personal bitemporal long-term memory across all projects through the `memorymesh` MCP server and automatic hooks. "
    "Use facts injected into context automatically rather than asking again; call `search_memory` or `time_travel` when deeper history or past dates matter. "
    "Memory updates automatically after each reply and across `~/.claude/` sessions, and you can also call `update_memory` immediately when I ask you to remember or retract something. "
    "Never guess on `[disputed]` or `[stale]` facts—surface them to me and settle disputes with `resolve_dispute` only after I answer.\n"
    f"{MARK_END}\n"
)
SKILL = (
    f"---\nname: remember\ndescription: Store or update a note in MemoryMesh.\nargument-hint: <note to remember>\n---\n\n"
    f"<!-- {SKILL_TAG}; `memorymesh uninstall` removes it -->\n\n"
    "Pass the note below to MemoryMesh `update_memory` so the Curator reconciles it against existing memory (handling changes, corrections, refinements, coexistence, dependencies, and retractions). "
    "Never store or quote secrets; report what changed in one concise line and never resolve open disputes without asking me.\n\n"
    "Note:\n\n$ARGUMENTS\n"
)
DIGEST_SKILL = (
    f"---\nname: memorymesh\ndescription: Sync ~/.claude sessions into MemoryMesh, summarize recent work, and open the graph.\nargument-hint: [all]\n---\n\n"
    f"<!-- {SKILL_TAG}; `memorymesh uninstall` removes it -->\n\n"
    "1. Call `sync_sessions` (`all_projects` true if argument is 'all') to extract any unsynced Claude Code sessions.\n"
    "2. Call `open_dashboard` so I can inspect the live graph.\n"
    "3. Summarize in plain prose: what you've been working on, recommended next steps, new facts stored, and any open disputes waiting for me.\n\n"
    "Argument: $ARGUMENTS\n"
)
SKILLS = {"remember": (SKILL, "The /remember skill"), "memorymesh": (DIGEST_SKILL, "The /memorymesh skill")}


@dataclass
class Step:
    what: str
    where: str
    status: str
    apply: Callable[[], None] | None = None
    detail: str = ""


def _read_json(path: Path) -> dict:
    if not path.exists() or not path.read_text().strip():
        return {}
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise SystemExit(f"{path} is not valid JSON ({e}); fix it and run this again.") from e
    if not isinstance(data, dict):
        raise SystemExit(f"{path} does not hold a JSON object; fix it and run this again.")
    return data


def _edit_json(path: Path, fn: Callable[[dict], None]) -> None:
    data = _read_json(path)
    fn(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


class Installer:
    def __init__(self, home: Path | None = None, python: str | None = None, claude: str | None = None, desktop: bool = False):
        self.home, self.python, self.desktop = Path(home or Path.home()), python or sys.executable, desktop
        self.claude = claude if claude is not None else (shutil.which("claude") or "")
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        self.claude_dir, self.claude_json = (Path(cfg) if cfg else self.home / ".claude"), (Path(cfg) if cfg else self.home) / ".claude.json"
        self.server_args = ["-m", "memorymesh", "mcp"]

    def _run_claude(self, *args: str) -> None:
        out = subprocess.run([self.claude, "mcp", *args], capture_output=True, text=True, env={**os.environ, "HOME": str(self.home)})
        if out.returncode != 0:
            raise SystemExit(f"`claude mcp {' '.join(args)}` failed: {out.stderr.strip() or out.stdout.strip()}")

    def mcp_step(self, remove: bool = False) -> Step:
        what, where = "Claude Code MCP server 'memorymesh' (user scope)", f"{self.claude_json} (via `claude mcp`)"
        cur = (_read_json(self.claude_json).get("mcpServers") or {}).get(SERVER)
        if remove:
            if cur is None:
                return Step(what, where, "absent")
            return Step(what, where, "remove", lambda: self._run_claude("remove", SERVER, "--scope", "user")) if self.claude else Step(what, where, "manual", detail=f"run: claude mcp remove {SERVER} --scope user")
        if cur and cur.get("command") == self.python and list(cur.get("args") or []) == self.server_args:
            return Step(what, where, "ok")
        if not self.claude:
            return Step(what, where, "manual", detail=f"the `claude` command was not found; run: {shlex.join(['claude', 'mcp', 'add', '--scope', 'user', SERVER, '--', self.python, *self.server_args])}")
        return Step(what, where, "update" if cur else "add", lambda: (self._run_claude("remove", SERVER, "--scope", "user") if cur is not None else None, self._run_claude("add", "--scope", "user", SERVER, "--", self.python, *self.server_args)))

    def claude_md_step(self, remove: bool = False) -> Step:
        path, what = self.claude_dir / "CLAUDE.md", "A short MemoryMesh section in your user-level CLAUDE.md"
        text = path.read_text() if path.exists() else ""
        has = MARK_START in text and MARK_END in text
        start, end = text.find(MARK_START), (text.find(MARK_END) + len(MARK_END) + 1 if has else -1)
        if remove:
            rest = (text[:start].rstrip("\n") + "\n" + text[end:].lstrip("\n")).strip("\n")
            return Step(what, str(path), "remove", lambda: path.write_text(rest + "\n" if rest else "")) if has else Step(what, str(path), "absent")
        if has and text[start:end].rstrip("\n") == CLAUDE_MD.rstrip("\n"):
            return Step(what, str(path), "ok")
        new = (text[:start] + CLAUDE_MD + text[end:].lstrip("\n")) if has else ((text.rstrip("\n") + "\n\n" if text.strip() else "") + CLAUDE_MD)
        return Step(what, str(path), "update" if has else "add", lambda: (path.parent.mkdir(parents=True, exist_ok=True), path.write_text(new)))

    def hook_step(self, event: str = "SessionStart", remove: bool = False) -> Step:
        name, what, matcher = HOOKS[event]
        path, tag = self.claude_dir / "settings.json", f"memorymesh hook {name}"
        ours = [g for g in (_read_json(path).get("hooks") or {}).get(event) or [] if any((h.get("command") or "").endswith(tag) for h in g.get("hooks", []))]
        entry = {**({"matcher": matcher} if matcher else {}), "hooks": [{"type": "command", "command": f"{shlex.quote(self.python)} -m memorymesh hook {name}", "timeout": 10}]}
        if remove:
            def drop(s):
                if kept := [g for g in s["hooks"][event] if g not in ours]:
                    s["hooks"][event] = kept
                else:
                    s["hooks"].pop(event, None)
                    if not s["hooks"]:
                        s.pop("hooks", None)
            return Step(what, str(path), "remove", lambda: _edit_json(path, drop)) if ours else Step(what, str(path), "absent")
        return Step(what, str(path), "ok") if ours == [entry] else Step(what, str(path), "update" if ours else "add", lambda: _edit_json(path, lambda s: s.setdefault("hooks", {}).__setitem__(event, [g for g in s["hooks"].get(event) or [] if g not in ours] + [entry])))

    def skill_step(self, name: str, remove: bool = False) -> Step:
        path, (skill, what) = self.claude_dir / "skills" / name / "SKILL.md", SKILLS[name]
        text = path.read_text() if path.exists() else None
        mine = text is not None and SKILL_TAG in text
        if remove:
            return Step(what, str(path), "remove", lambda: (path.unlink(), path.parent.rmdir() if not any(path.parent.iterdir()) else None)) if mine else Step(what, str(path), "absent")
        if text is not None and not mine:
            return Step(what, str(path), "skip", detail=f"skill '{name}' not installed by MemoryMesh; left as it is")
        return Step(what, str(path), "ok") if text == skill else Step(what, str(path), "update" if mine else "add", lambda: (path.parent.mkdir(parents=True, exist_ok=True), path.write_text(skill)))

    def desktop_config(self) -> Path:
        base = self.home / "Library" / "Application Support" if sys.platform == "darwin" else Path(os.environ.get("APPDATA") or self.home / "AppData" / "Roaming") if sys.platform.startswith("win") else self.home / ".config"
        return base / "Claude" / "claude_desktop_config.json"

    def desktop_step(self, remove: bool = False) -> Step:
        path, what = self.desktop_config(), "Claude Desktop MCP server 'memorymesh'"
        cur, entry = (_read_json(path).get("mcpServers") or {}).get(SERVER), {"command": self.python, "args": self.server_args}
        if remove:
            return Step(what, str(path), "remove", lambda: _edit_json(path, lambda s: s["mcpServers"].pop(SERVER, None))) if cur is not None else Step(what, str(path), "absent")
        return Step(what, str(path), "ok") if cur == entry else Step(what, str(path), "update" if cur else "add", lambda: _edit_json(path, lambda s: s.setdefault("mcpServers", {}).__setitem__(SERVER, entry)))

    def plan(self, remove: bool = False) -> list[Step]:
        steps = [self.mcp_step(remove), self.claude_md_step(remove), *(self.hook_step(e, remove) for e in HOOKS), *(self.skill_step(n, remove) for n in SKILLS)]
        return steps + ([self.desktop_step(remove)] if self.desktop or (remove and self.desktop_config().exists()) else [])


throwaway_python = lambda python: bool(THROWAWAY.search(python))


def run(remove: bool, yes: bool, dry_run: bool, desktop: bool = False, home: Path | None = None,
        claude: str | None = None, out=None, ask: Callable[[str], str] = input, python: str | None = None) -> int:
    out, inst = out or sys.stdout, Installer(home=home, python=python, claude=claude, desktop=desktop)
    if not remove and throwaway_python(inst.python):
        print(f"memorymesh is running from a temporary environment. Install permanently first:\n    uv tool install {SOURCE}\n    (or: pipx install {SOURCE})", file=out)
        return 2
    steps = inst.plan(remove)
    pending, rc = [s for s in steps if s.apply], (0 if all(s.status != "manual" for s in steps) else 1)
    print("memorymesh uninstall removes what `memorymesh install` set up:" if remove else f"memorymesh install sets up Claude Code ({paths.default_personal_db()}):", file=out)
    for s in steps:
        print(f"  [{LABELS[s.status]}] {s.what}\n      {s.where}" + (f"\n      {s.detail}" if s.detail else ""), file=out)
    if not pending:
        print("\nNothing to change." if remove else "\nAlready set up; nothing to change.", file=out)
        return rc
    if dry_run:
        print("\nDry run: nothing was changed.", file=out)
        return 0
    if not yes and ask("\nMake these changes? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was changed.", file=out)
        return 1
    for s in pending:
        s.apply()
        print(f"  {DONE[s.status]}: {s.what}", file=out)
    if remove:
        print(f"\nYour memory is still in {paths.home()}; delete that folder to remove it too.", file=out)
    else:
        paths.home().mkdir(parents=True, exist_ok=True)
        print("\nDone. Start a new Claude Code session to use it. Undo with `memorymesh uninstall`.", file=out)
    return rc
