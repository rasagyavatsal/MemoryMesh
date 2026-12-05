"""The `memorymesh` CLI."""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

from . import __version__, paths
from .db import MemoryDB


@contextlib.contextmanager
def _open_db(db: str):
    m = MemoryDB(db)
    try:
        yield m
    finally:
        m.close()


def cmd_sync(args) -> int:
    from . import sync
    from .curator import Curator
    db_path = args.db or paths.personal_db()
    project = None if args.all else (args.project if args.project is not None else None)
    with _open_db(db_path) as db:
        curator = Curator(model=args.model)
        res = sync.sync_all(db, curator, project=project, limit=args.limit, force=args.force)
    if not args.quiet:
        print(
            f"MemoryMesh sync ({db_path}): synced {res['synced']}, skipped {res['skipped']}, "
            f"failed {res['failed']}, extracted {res['facts']} fact(s)."
        )
        for err in res["errors"][:5]:
            print(f"  error [{err['session_id']}]: {err['error']}")
    return 0 if res["failed"] == 0 else 1


def cmd_serve(args) -> int:
    from . import demo, server
    if args.demo:
        with _open_db(":memory:") as db:
            demo.load_snh_demo(db)
            server.serve(db, args.host, args.port, db_label="SNH '26 demo", open_browser=not args.no_open)
        return 0
    db_path = args.db or paths.personal_db()
    with _open_db(db_path) as db:
        server.serve(db, args.host, args.port, db_label=db_path, open_browser=not args.no_open)
    return 0


def cmd_ui(args) -> int:
    from . import server
    db_path = args.db or paths.personal_db()
    out = Path(args.out) if args.out else Path(db_path).with_suffix(".html")
    with _open_db(db_path if Path(db_path).exists() else ":memory:") as db:
        page = server.write_dashboard(db, out, db_path)
    print(f"MemoryMesh dashboard snapshot: {page}")
    if not args.no_open:
        server.open_in_browser(page)
    return 0


def cmd_demo(args) -> int:
    from . import demo, server
    out = Path(args.out) if args.out else paths.home() / "demo.html"
    with _open_db(":memory:") as db:
        demo.load_snh_demo(db)
        page = server.write_dashboard(db, out, "SNH '26 demo")
    print(f"MemoryMesh SNH '26 demo: {page}")
    if not args.no_open:
        server.open_in_browser(page)
    return 0


def cmd_review(args) -> int:
    from . import review
    db_path = args.db or paths.personal_db()
    if db_path != ":memory:" and not Path(db_path).exists():
        print("Nothing to review: nothing has been remembered yet.")
        return 0
    project = None if args.all else (args.project if args.project is not None else paths.detect_project())
    with _open_db(db_path) as db:
        review.run(db, project, args.days, list_only=args.list)
    return 0


def cmd_purge(args) -> int:
    from . import server
    db_path = args.db or paths.personal_db()
    if db_path != ":memory:" and not Path(db_path).exists():
        print("Nothing to purge: nothing has been remembered yet.")
        return 1
    with _open_db(db_path) as db:
        kw = {"value": args.value, "context": args.context}
        try:
            proj = args.project if args.project is not None else paths.detect_project()
            try:
                plan = db.purge(args.subject, args.attribute, project=proj, dry_run=True, **kw)
            except ValueError:
                if args.project is not None:
                    raise
                plan = db.purge(args.subject, args.attribute, dry_run=True, **kw)
        except ValueError as e:
            print(e)
            return 1
        where = f" in project {plan['project']!r}" if plan["project"] else ""
        print(f"This removes {plan['subject']}.{plan['attribute']}{where} from every version, log, and search index. It can't be undone.")
        for m in plan["memories"]:
            ctx = f" @{m['context']}" if m["context"] else ""
            print(f"  {m['memory_id']}{ctx}  {m['status']:<10}  {m['value']}  ({m['versions']} version{'s' * (m['versions'] != 1)})")
        if not args.yes:
            try:
                ans = input("Purge? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = ""
            if ans not in ("y", "yes"):
                print("Nothing was changed.")
                return 1
        out = db.purge(args.subject, args.attribute, project=plan["project"], **kw)
        print(f"Purged {len(out['memories'])} memory(s), {out['versions']} versions.")
        page = Path(db_path).with_suffix(".html")
        if db_path != ":memory:" and page.exists():
            server.write_dashboard(db, page, db_path)
            print(f"Rewrote {page} without it.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    from .review import REVIEW_AFTER_DAYS
    p = argparse.ArgumentParser(prog="memorymesh", description="Agent-first, conflict-aware bitemporal memory.")
    p.add_argument("--version", action="version", version=f"memorymesh {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")
    specs = [
        ("sync", "incrementally extract all ~/.claude/ sessions into memory", cmd_sync, [
            ("--project", {}), ("--all", {"action": "store_true"}), ("--limit", {"type": int}),
            ("--force", {"action": "store_true"}), ("--model", {}), ("--quiet", {"action": "store_true"}), ("--db", {}),
        ]),
        ("serve", "run the live interactive MemoryMesh web dashboard", cmd_serve, [
            ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 8765}),
            ("--demo", {"action": "store_true"}), ("--no-open", {"action": "store_true"}), ("--db", {}),
        ]),
        ("ui", "export your personal memory as an offline web page", cmd_ui, [
            ("--db", {}), ("--out", {}), ("--no-open", {"action": "store_true"}),
        ]),
        ("demo", "export the SNH '26 demo as an offline web page", cmd_demo, [
            ("--out", {}), ("--no-open", {"action": "store_true"}),
        ]),
        ("review", "review open disputes, stale facts, and old facts", cmd_review, [
            ("--list", {"action": "store_true"}), ("--project", {}), ("--all", {"action": "store_true"}),
            ("--days", {"type": float, "default": REVIEW_AFTER_DAYS}), ("--db", {}),
        ]),
        ("purge", "permanently remove a value from history and indexes", cmd_purge, [
            ("subject", {}), ("attribute", {}), ("--value", {}), ("--context", {}), ("--project", {}),
            ("--yes", {"action": "store_true"}), ("-y", {"dest": "yes", "action": "store_true"}), ("--db", {}),
        ]),
        ("mcp", "run the MCP server over stdio", lambda a: (__import__("memorymesh.mcp_server", fromlist=["main"]).main(), 0)[1], []),
        ("install", "set up Claude Code hooks, MCP server, and skills", lambda a: __import__("memorymesh.install", fromlist=["run"]).run(False, a.yes, a.dry_run, desktop=a.desktop), [
            ("--desktop", {"action": "store_true"}), ("--yes", {"action": "store_true"}),
            ("-y", {"dest": "yes", "action": "store_true"}), ("--dry-run", {"action": "store_true"}),
        ]),
        ("uninstall", "undo what install set up", lambda a: __import__("memorymesh.install", fromlist=["run"]).run(True, a.yes, a.dry_run), [
            ("--yes", {"action": "store_true"}), ("-y", {"dest": "yes", "action": "store_true"}), ("--dry-run", {"action": "store_true"}),
        ]),
        ("hook", "run a Claude Code hook", lambda a: __import__("memorymesh.hook", fromlist=["main"]).main(a.name), [
            ("name", {"choices": ["session-start", "prompt", "after-answer", "after-answer-worker", "tool-output"]}),
        ]),
    ]
    for name, help_text, fn, flags in specs:
        sp = sub.add_parser(name, help=help_text)
        for flag, kw in flags:
            sp.add_argument(flag, **kw)
        sp.set_defaults(func=fn)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
