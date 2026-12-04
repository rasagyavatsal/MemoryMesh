"""The ``memorymesh`` command.

    memorymesh ui          web UI on the personal memory (~/.memorymesh/memory.db)
    memorymesh demo        web UI on the demo story, in a database of its own
    memorymesh mcp         MCP server over stdio, for Claude Code and other agents
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from . import __version__, paths


def _serve(app, host: str, port: int, what: str) -> None:
    import uvicorn
    print(f"MemoryMesh {what}: http://{host}:{port}  (Ctrl+C to stop)")
    uvicorn.run(app, host=host, port=port, log_level="warning")


def cmd_ui(args) -> int:
    from .api import create_app
    db = args.db or paths.personal_db()
    _serve(create_app(db), args.host, args.port, f"personal memory at {db}")
    return 0


def cmd_demo(args) -> int:
    from .api import create_app
    db = args.db or paths.demo_db()
    if paths.is_personal(db):
        print("The demo needs a database of its own, not the personal memory.", file=sys.stderr)
        return 2
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(db + suffix).unlink(missing_ok=True)
    _serve(create_app(db, demo=True), args.host, args.port, f"demo (Maya's story) at {db}")
    return 0


def cmd_mcp(args) -> int:
    from .mcp_server import main
    main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="memorymesh",
        description="A personal, conflict-aware memory for AI agents.")
    p.add_argument("--version", action="version", version=f"memorymesh {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    ui = sub.add_parser("ui", help="open the web UI on your personal memory")
    ui.add_argument("--db", help="database file (default: ~/.memorymesh/memory.db)")
    ui.set_defaults(func=cmd_ui)

    demo = sub.add_parser("demo", help="open the web UI on the demo story (a separate database)")
    demo.add_argument("--db", help="demo database file (default: ~/.memorymesh/demo.db)")
    demo.add_argument("--keep", action="store_true",
                      help="keep the demo database as it is instead of replaying the story")
    demo.set_defaults(func=cmd_demo)

    for s, port in ((ui, 8765), (demo, 8766)):
        s.add_argument("--host", default="127.0.0.1")
        s.add_argument("--port", type=int, default=port)

    mcp = sub.add_parser("mcp", help="run the MCP server over stdio (Claude Code starts this)")
    mcp.set_defaults(func=cmd_mcp)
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
