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
    "Use facts injected into context automatically rather than asking again; call `search_memory` or `inspect_memory` when deeper history or past dates matter. "
    "Memory updates automatically after each reply and across `~/.claude/` sessions, and you can also call `update_memory` immediately when I ask you to remember or retract something. "
    "Never guess on `[disputed]` or `[stale]` facts—surface them to me and settle disputes with `resolve_dispute` only after I answer.\n"
    f"{MARK_END}\n"
)
SKILL = (
    f"---\nname: remember\ndescription: Store or update a note in MemoryMesh.\nargument-hint: <note to remember>\n---\n\n"
    f"<!-- {SKILL_TAG}; `memorymesh install --uninstall` removes it -->\n\n"
    "Pass the note below to MemoryMesh `update_memory` so the Curator reconciles it against existing memory (handling changes, corrections, refinements, coexistence, dependencies, and retractions). "
    "Never store or quote secrets; report what changed in one concise line and never resolve open disputes without asking me.\n\n"
    "Note:\n\n$ARGUMENTS\n"
)
SKILLS = {"remember": (SKILL, "The /remember skill")}
LEGACY_SKILLS = ("memorymesh",)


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


def _find_claude(home: Path) -> str:
    if found := shutil.which("claude"):
        return found
    for cand in (
        home / ".local" / "bin" / "claude",
        home / ".claude" / "local" / "claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return ""


class Installer:
    def __init__(self, home: Path | None = None, python: str | None = None, claude: str | None = None):
        self.home, self.python = Path(home or Path.home()), python or sys.executable
        self.claude = claude if claude is not None else _find_claude(self.home)
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        self.claude_dir, self.claude_json = (Path(cfg) if cfg else self.home / ".claude"), (Path(cfg) if cfg else self.home) / ".claude.json"
        self.server_args = ["-m", "memorymesh", "mcp"]
        self.desktop_server_args = ["-m", "memorymesh", "mcp", "--client", "desktop"]

    def has_code(self) -> bool:
        return bool(self.claude) or self.claude_dir.exists() or self.claude_json.exists()

    def has_desktop(self) -> bool:
        return self.desktop_config().parent.exists()

    def includes(self, remove: bool = False) -> tuple[bool, bool]:
        """(Claude Code, Claude Desktop). Installing for Claude Code needs its `claude` command; Claude Desktop
        makes ~/.claude on its own, so that folder alone doesn't mean Claude Code is there to set up."""
        desktop = self.desktop_config().exists() if remove else self.has_desktop()
        code = (self.has_code() if remove else bool(self.claude)) or not desktop
        return code, desktop

    def settings(self) -> dict:
        return _read_json(self.claude_dir / "settings.json")

    def auto_memory_on(self) -> bool:
        if os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "").strip().lower() in ("1", "true", "yes"):
            return False
        return self.settings().get("autoMemoryEnabled") is not False

    def set_auto_memory(self, on: bool) -> None:
        _edit_json(self.claude_dir / "settings.json", lambda s: s.pop("autoMemoryEnabled", None) if on else s.__setitem__("autoMemoryEnabled", False))

    def token_only(self) -> bool:
        """Signed in only through CLAUDE_CODE_OAUTH_TOKEN, which Claude Code doesn't pass on to hooks."""
        return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")) and not (self.claude_dir / ".credentials.json").exists()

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
        cur, entry = (_read_json(path).get("mcpServers") or {}).get(SERVER), {"command": self.python, "args": self.desktop_server_args}
        if remove:
            return Step(what, str(path), "remove", lambda: _edit_json(path, lambda s: s["mcpServers"].pop(SERVER, None))) if cur is not None else Step(what, str(path), "absent")
        return Step(what, str(path), "ok") if cur == entry else Step(what, str(path), "update" if cur else "add", lambda: _edit_json(path, lambda s: s.setdefault("mcpServers", {}).__setitem__(SERVER, entry)))

    def legacy_skill_steps(self) -> list[Step]:
        steps = []
        for name in LEGACY_SKILLS:
            path = self.claude_dir / "skills" / name / "SKILL.md"
            if path.exists() and SKILL_TAG in path.read_text():
                steps.append(Step(
                    f"The retired /{name} skill", str(path), "remove",
                    lambda p=path: (p.unlink(), p.parent.rmdir() if not any(p.parent.iterdir()) else None),
                ))
        return steps

    def plan(self, remove: bool = False) -> list[Step]:
        include_code, include_desktop = self.includes(remove)
        steps: list[Step] = []
        if not include_code and self.has_code():
            steps.append(Step("Claude Code", str(self.claude_dir), "skip",
                              detail="the `claude` command was not found; install Claude Code and run this again to add it"))
        if include_code:
            steps.extend([
                self.mcp_step(remove),
                self.claude_md_step(remove),
                *(self.hook_step(e, remove) for e in HOOKS),
                *(self.skill_step(n, remove) for n in SKILLS),
                *self.legacy_skill_steps(),
            ])
        if include_desktop:
            steps.append(self.desktop_step(remove))
        return steps


throwaway_python = lambda python: bool(THROWAWAY.search(python))


TOKEN_ONLY = (
    "\nNote: Claude Code is signed in with CLAUDE_CODE_OAUTH_TOKEN, which Claude Code doesn't pass to hooks, so MemoryMesh "
    "can't save facts after each reply. Nothing is lost: run `memorymesh sync` now and then to catch up, or sign in "
    "with /login inside `claude` so it happens automatically."
)
AUTO_MEMORY = (
    "\nClaude Code's own auto-memory (MEMORY.md files) is on, so some facts may be kept in two places. "
    "MemoryMesh reads those files when it syncs, but answers come from MemoryMesh."
)


def _auto_memory(inst: Installer, remove: bool, yes: bool, dry_run: bool, turn_off: bool, out, ask: Callable[[str], str]) -> None:
    """Offer to turn Claude Code's built-in auto-memory off (or, when uninstalling, back on)."""
    path = inst.claude_dir / "settings.json"
    if remove:
        if inst.settings().get("autoMemoryEnabled") is not False:
            return
        if not yes and not dry_run and ask("\nClaude Code's own auto-memory is off. Turn it back on? [y/N] ").strip().lower() in ("y", "yes"):
            inst.set_auto_memory(True)
            print(f"  turned on: Claude Code's auto-memory ({path})", file=out)
        else:
            print(f"\nClaude Code's own auto-memory is still off; remove \"autoMemoryEnabled\" from {path} to turn it back on.", file=out)
        return
    if not inst.auto_memory_on():
        return
    if turn_off or (not yes and not dry_run and ask(AUTO_MEMORY + " Turn it off? [y/N] ").strip().lower() in ("y", "yes")):
        inst.set_auto_memory(False)
        print(f"  turned off: Claude Code's auto-memory (\"autoMemoryEnabled\": false in {path})", file=out)
    elif yes or dry_run:
        print(AUTO_MEMORY + " Run `memorymesh install --no-auto-memory` to turn it off.", file=out)


def run(remove: bool, yes: bool, dry_run: bool, home: Path | None = None,
        claude: str | None = None, out=None, ask: Callable[[str], str] = input, python: str | None = None,
        no_auto_memory: bool = False) -> int:
    out, inst = out or sys.stdout, Installer(home=home, python=python, claude=claude)
    if not remove and throwaway_python(inst.python):
        print(f"memorymesh is running from a temporary environment. Install permanently first:\n    uv tool install {SOURCE}\n    (or: pipx install {SOURCE})", file=out)
        return 2
    steps = inst.plan(remove)
    include_code, include_desktop = inst.includes(remove)
    targets = " and ".join(t for t, ok in (("Claude Code", include_code), ("Claude Desktop", include_desktop)) if ok)
    pending, rc = [s for s in steps if s.apply], (0 if all(s.status != "manual" for s in steps) else 1)
    print("memorymesh install --uninstall removes what `memorymesh install` set up:" if remove else f"memorymesh install sets up {targets} ({paths.default_personal_db()}):", file=out)
    for s in steps:
        print(f"  [{LABELS[s.status]}] {s.what}\n      {s.where}" + (f"\n      {s.detail}" if s.detail else ""), file=out)
    if include_code and not remove and inst.token_only():
        print(TOKEN_ONLY, file=out)
    if not pending:
        print("\nNothing to change." if remove else "\nAlready set up; nothing to change.", file=out)
        if include_code:
            _auto_memory(inst, remove, yes, dry_run, no_auto_memory, out, ask)
        return rc
    if dry_run:
        print("\nDry run: nothing was changed.", file=out)
        if include_code:
            _auto_memory(inst, remove, yes, dry_run, False, out, ask)
        return 0
    if not yes and ask("\nMake these changes? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was changed.", file=out)
        return 1
    for s in pending:
        s.apply()
        print(f"  {DONE[s.status]}: {s.what}", file=out)
    if include_code:
        _auto_memory(inst, remove, yes, dry_run, no_auto_memory, out, ask)
    if remove:
        print(f"\nYour memory is still in {paths.home()}; delete that folder to remove it too.", file=out)
    else:
        paths.home().mkdir(parents=True, exist_ok=True)
        print("\nDone. Start a new Claude session (or restart Claude Desktop) to use it. Undo with `memorymesh install --uninstall`.", file=out)
    return rc
