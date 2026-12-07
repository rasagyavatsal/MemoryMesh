#!/home/tester/e2e-venv/bin/python
"""Handle on one exploratory test box, run inside its container through `e2e/run.sh explore exec`.

Every call is its own process, so the box lives at a fixed path and is reopened each time. It reuses
the suite's harness: an isolated Claude Code config, MemoryMesh home and project, with the plugin
installed from the commit under test and sessions on the suite's model (Haiku by default).
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "suite"))
import harness  # noqa: E402
from harness import Box, ClaudeTimeout  # noqa: E402

# Not under /tmp: MemoryMesh's sync deliberately skips sessions started in temporary folders.
ROOT = Path.home() / "work" / "box"
NAME = os.environ.get("E2E_BOX_NAME", "box")
HOOKS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")


def _box() -> Box:
    if not (ROOT / "home").is_dir():
        sys.exit("box.py: this box is not set up; run: box.py setup")
    box = Box.attach(ROOT, NAME)
    # Keep numbering the saved command logs where the previous process stopped.
    box.logs.mkdir(parents=True, exist_ok=True)
    harness._counter = itertools.count(len(list(box.logs.glob("*.cmd"))) + 1)
    return box


def _save(box: Box) -> None:
    box.save_db()
    box.save_transcripts()


def cmd_setup(_a) -> int:
    if ROOT.exists():
        sys.exit("box.py: already set up")
    ROOT.mkdir(parents=True)
    box = Box(ROOT, NAME)
    box.install_plugin()
    box.warm()
    box.wait_idle()
    _save(box)
    return cmd_info(_a)


def cmd_info(_a) -> int:
    box = _box()
    print(json.dumps({
        "home": str(box.home), "claude_config": str(box.config), "memorymesh_home": str(box.mm_home),
        "db": str(box.db), "plugin_checkout": str(box.checkout), "default_project": str(box.project),
        "projects": sorted(p.name for p in (ROOT / "projects").iterdir()), "model": harness.MODEL,
    }, indent=1))
    return 0


def cmd_project(a) -> int:
    print(_box().make_project(a.name))
    return 0


def cmd_ask(a) -> int:
    box = _box()
    cwd = box.make_project(a.project) if a.project else box.project
    extra: tuple[str, ...] = ("--resume", a.resume) if a.resume else ("--continue",) if a.cont else ()
    try:
        run = box.ask(a.prompt, cwd=cwd, extra=extra, timeout=a.timeout)
    except ClaudeTimeout as e:
        print(f"TIMEOUT: {e}")
        _save(box)
        return 3
    if not a.no_wait:
        try:
            box.wait_idle()
        except AssertionError as e:
            print(f"WARNING: {e}")
    _save(box)
    print(f"session {run.session_id}  exit {run.rc}  {run.seconds:.0f}s  memorymesh server {run.mcp_status()}")
    for call in run.tool_calls("memorymesh"):
        print(f"tool {call.get('name')}: {json.dumps(call.get('input'))[:800]}")
    for event in HOOKS:
        out = run.hook_outputs(event).strip()
        if out:
            print(f"hook {event}: {out[:2000]}")
    print("reply:")
    print(run.text)
    if run.rc:
        print(run.stderr[-2000:], file=sys.stderr)
    return 0 if run.rc == 0 else 1


def cmd_facts(a) -> int:
    where = "" if a.all else " WHERE retired_at IS NULL"
    for row in _box().rows(f"SELECT * FROM memories{where} ORDER BY row_id"):
        print(json.dumps(row, default=str))
    return 0


def cmd_sql(a) -> int:
    for row in _box().rows(a.query):
        print(json.dumps(row, default=str))
    return 0


def cmd_mm(a) -> int:
    run = _box().mm(*a.args)
    sys.stdout.write(run.stdout)
    sys.stderr.write(run.stderr)
    return run.rc


def cmd_run(a) -> int:
    box = _box()
    args = a.args[1:] if a.args[:1] == ["--"] else a.args
    if not args:
        sys.exit("box.py run: give a command after --")
    cwd = box.make_project(a.project) if a.project else box.project
    return subprocess.run(args, cwd=cwd, env=box.env(), stdin=subprocess.DEVNULL).returncode


def cmd_wait(_a) -> int:
    box = _box()
    box.wait_idle()
    _save(box)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="box.py", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="install MemoryMesh into a fresh Claude Code and warm it up")
    sub.add_parser("info", help="paths, projects and model of this box")
    s = sub.add_parser("project", help="make (or find) a git project folder and print its path")
    s.add_argument("name")
    s = sub.add_parser("ask", help="one real `claude -p` session; prints tool calls, hook output and the reply")
    s.add_argument("prompt")
    s.add_argument("--project", help="run in this project folder (made if missing)")
    s.add_argument("--resume", help="resume this session id")
    s.add_argument("--continue", dest="cont", action="store_true", help="continue the last session here")
    s.add_argument("--no-wait", action="store_true", help="don't wait for background MemoryMesh work")
    s.add_argument("--timeout", type=float, default=None)
    s = sub.add_parser("facts", help="memory rows as JSON lines (live only unless --all)")
    s.add_argument("--all", action="store_true")
    s = sub.add_parser("sql", help="read-only SQL against the memory database")
    s.add_argument("query")
    s = sub.add_parser("mm", help="run `python -m memorymesh ...` with the plugin's interpreter")
    s.add_argument("args", nargs=argparse.REMAINDER)
    s = sub.add_parser("run", help="run any command with the box's HOME, Claude config and MemoryMesh home")
    s.add_argument("--project")
    s.add_argument("args", nargs=argparse.REMAINDER)
    sub.add_parser("wait", help="wait for background MemoryMesh work, then save the database")
    a = p.parse_args()
    return globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
