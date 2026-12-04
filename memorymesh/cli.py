"""The ``memorymesh`` command.

    memorymesh ui          write the personal memory as a web page and open it
    memorymesh demo        the same for the demo story, which never touches your memory
    memorymesh mcp         MCP server over stdio, for Claude Code and other agents
    memorymesh install     set up Claude Code to use the personal memory in every project
    memorymesh uninstall   undo what install set up (the memory itself is kept)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from . import __version__, paths


def _show(memory, out: Path, label: str, what: str, open_it: bool) -> None:
    from . import viewer
    path = viewer.write(memory, out, label)
    print(f"MemoryMesh {what}: {path}")
    if open_it:
        import webbrowser
        webbrowser.open(path.resolve().as_uri())


def cmd_ui(args) -> int:
    from .memory import MemoryMesh
    db = args.db or paths.personal_db()
    out = Path(args.out) if args.out else Path(db).with_suffix(".html")
    # Nothing remembered yet: show an empty memory rather than create the database.
    memory = MemoryMesh(db if Path(db).exists() else ":memory:")
    try:
        _show(memory, out, db, f"personal memory from {db}", not args.no_open)
    finally:
        memory.store.conn.close()
    return 0


def cmd_demo(args) -> int:
    from .demo import load_demo
    from .memory import MemoryMesh
    memory = MemoryMesh()  # the story is replayed in memory; no database is written
    load_demo(memory)
    out = Path(args.out) if args.out else paths.home() / "demo.html"
    _show(memory, out, "demo", "demo (Maya's story)", not args.no_open)
    return 0


def cmd_mcp(args) -> int:
    from .mcp_server import main
    main()
    return 0


def cmd_install(args) -> int:
    from .install import run
    return run(remove=False, yes=args.yes, dry_run=args.dry_run, desktop=args.desktop)


def cmd_uninstall(args) -> int:
    from .install import run
    return run(remove=True, yes=args.yes, dry_run=args.dry_run)


def cmd_hook(args) -> int:
    from .hook import main
    return main(args.name)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="memorymesh",
        description="A personal, conflict-aware memory for AI agents.")
    p.add_argument("--version", action="version", version=f"memorymesh {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    ui = sub.add_parser("ui", help="open your personal memory as a web page (no server)")
    ui.add_argument("--db", help="database file (default: ~/.memorymesh/memory.db)")
    ui.add_argument("--out", help="page to write (default: next to the database, as memory.html)")
    ui.set_defaults(func=cmd_ui)

    demo = sub.add_parser("demo", help="open the demo story as a web page (your memory is untouched)")
    demo.add_argument("--out", help="page to write (default: ~/.memorymesh/demo.html)")
    demo.set_defaults(func=cmd_demo)

    for s in (ui, demo):
        s.add_argument("--no-open", action="store_true", help="only write the page; don't open a browser")

    mcp = sub.add_parser("mcp", help="run the MCP server over stdio (Claude Code starts this)")
    mcp.set_defaults(func=cmd_mcp)

    install = sub.add_parser(
        "install", help="set up Claude Code to use your personal memory in every project",
        description="Registers the MCP server at user scope, adds a short note to your user-level "
                    "CLAUDE.md, a SessionStart hook and the /remember skill. It shows what it will "
                    "change and asks first. Safe to run again.")
    install.add_argument("--desktop", action="store_true", help="also add it to Claude Desktop")
    install.set_defaults(func=cmd_install)
    uninstall = sub.add_parser("uninstall", help="undo what install set up; your memory is kept")
    uninstall.set_defaults(func=cmd_uninstall)
    for s in (install, uninstall):
        s.add_argument("--yes", "-y", action="store_true", help="don't ask before changing anything")
        s.add_argument("--dry-run", action="store_true", help="only show what would change")

    hook = sub.add_parser("hook", help="run a Claude Code hook (install sets this up)")
    hook.add_argument("name", choices=["session-start", "prompt", "tool-output"])
    hook.set_defaults(func=cmd_hook)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
