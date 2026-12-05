"""The ``memorymesh`` CLI."""

from __future__ import annotations

import argparse
import contextlib
import sys
import webbrowser
from pathlib import Path

from . import __version__, paths


@contextlib.contextmanager
def _open_memory(db: str):
    from .memory import MemoryMesh
    m = MemoryMesh(db)
    try:
        yield m
    finally:
        m.store.conn.close()


def _show(memory, out: Path, label: str, what: str, open_it: bool) -> None:
    from . import viewer
    path = viewer.write(memory, out, label)
    print(f"MemoryMesh {what}: {path}")
    if open_it:
        webbrowser.open(path.resolve().as_uri())


def cmd_ui(args) -> int:
    db = args.db or paths.personal_db()
    with _open_memory(db if Path(db).exists() else ":memory:") as m:
        _show(m, Path(args.out) if args.out else Path(db).with_suffix(".html"), db, f"personal memory from {db}", not args.no_open)
    return 0


def cmd_demo(args) -> int:
    from .demo import load_demo
    with _open_memory(":memory:") as m:
        load_demo(m)
        _show(m, Path(args.out) if args.out else paths.home() / "demo.html", "demo", "demo (Maya's story)", not args.no_open)
    return 0


def cmd_review(args) -> int:
    from . import review
    db = args.db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        print("Nothing to review: nothing has been remembered yet.")
        return 0
    project = None if args.all else (args.project if args.project is not None else paths.detect_project())
    with _open_memory(db) as m:
        review.run(m, project, args.days, list_only=args.list)
    return 0


def cmd_purge(args) -> int:
    db = args.db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        print("Nothing to purge: nothing has been remembered yet.")
        return 1
    with _open_memory(db) as m:
        kw = {"value": args.value, "context": args.context}
        try:
            try:
                proj = args.project if args.project is not None else paths.detect_project()
                plan = m.purge(args.subject, args.attribute, project=proj, dry_run=True, **kw)
            except ValueError:
                if args.project is not None:
                    raise
                plan = m.purge(args.subject, args.attribute, dry_run=True, **kw)
        except ValueError as e:
            print(e)
            return 1
        where = f" in project {plan['project']!r}" if plan["project"] else ""
        print(f"This removes {plan['subject']}.{plan['attribute']}{where} from every version, log and index. It can't be undone.")
        for b in plan["beliefs"]:
            print(f"  {b['belief_id']}{' @' + b['context'] if b['context'] else ''}  {b['status']:<10}  {b['value']}  ({b['versions']} version{'s' * (b['versions'] != 1)})")
        if not args.yes:
            try:
                ans = input("Purge? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = ""
            if ans not in ("y", "yes"):
                print("Nothing was changed.")
                return 1
        out = m.purge(args.subject, args.attribute, project=plan["project"], **kw)
        print(f"Purged {len(out['beliefs'])} belief(s), {out['versions']} versions." + (f"\n{out['note']}" if out.get("note") else ""))
        page = Path(db).with_suffix(".html")
        if db != ":memory:" and page.exists():
            from . import viewer
            viewer.write(m, page, db)
            print(f"Rewrote {page} without it.")
    return 0


def cmd_freshness(args) -> int:
    db, changing = args.db or paths.personal_db(), args.days is not None or args.reset
    if (changing and not args.attribute) or (args.days is not None and args.reset):
        print("Give an attribute and either a number of days or --reset.")
        return 1
    with _open_memory(db if changing or Path(db).exists() else ":memory:") as m:
        if changing:
            try:
                out = m.set_freshness(args.attribute, None if args.reset else args.days)
            except ValueError as e:
                print(e)
                return 1
            print(f"{out['attribute']}: values stay fresh for {'the default, ' if out['default'] else ''}{out['freshness_days']:g} days.")
            return 0
        windows = m.freshness_windows()
        if args.attribute:
            from .normalize import normalize_attribute
            a = normalize_attribute(args.attribute, m.store.aliases("attribute"))
            days = windows["attributes"].get(a)
            print(f"{a}: values stay fresh for {'the default, ' if days is None else ''}{days or windows['default']:g} days.")
            return 0
        print(f"Values stay fresh for {windows['default']:g} days unless their attribute says otherwise.")
        for a, days in windows["attributes"].items():
            print(f"  {a}: {days:g} days")
    return 0


def build_parser() -> argparse.ArgumentParser:
    from .memory import REVIEW_AFTER_DAYS
    p = argparse.ArgumentParser(prog="memorymesh", description="A personal, conflict-aware memory for AI agents.")
    p.add_argument("--version", action="version", version=f"memorymesh {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")
    specs = [
        ("ui", "open your personal memory as a web page", cmd_ui, [("--db", {}), ("--out", {}), ("--no-open", {"action": "store_true"})]),
        ("demo", "open the demo story as a web page", cmd_demo, [("--out", {}), ("--no-open", {"action": "store_true"})]),
        ("review", "go through pending housekeeping", cmd_review,
         [("--list", {"action": "store_true"}), ("--project", {}), ("--all", {"action": "store_true"}), ("--days", {"type": float, "default": REVIEW_AFTER_DAYS}), ("--db", {})]),
        ("purge", "remove a value from history", cmd_purge,
         [("subject", {}), ("attribute", {}), ("--value", {}), ("--context", {}), ("--project", {}), ("--yes", {"action": "store_true"}), ("-y", {"dest": "yes", "action": "store_true"}), ("--db", {})]),
        ("freshness", "show or set attribute freshness windows", cmd_freshness,
         [("attribute", {"nargs": "?"}), ("days", {"nargs": "?", "type": float}), ("--reset", {"action": "store_true"}), ("--db", {})]),
        ("mcp", "run the MCP server over stdio", lambda a: (__import__("memorymesh.mcp_server", fromlist=["main"]).main(), 0)[1], []),
        ("install", "set up Claude Code integration", lambda a: __import__("memorymesh.install", fromlist=["run"]).run(False, a.yes, a.dry_run, desktop=a.desktop),
         [("--desktop", {"action": "store_true"}), ("--yes", {"action": "store_true"}), ("-y", {"dest": "yes", "action": "store_true"}), ("--dry-run", {"action": "store_true"})]),
        ("uninstall", "undo what install set up", lambda a: __import__("memorymesh.install", fromlist=["run"]).run(True, a.yes, a.dry_run),
         [("--yes", {"action": "store_true"}), ("-y", {"dest": "yes", "action": "store_true"}), ("--dry-run", {"action": "store_true"})]),
        ("hook", "run a Claude Code hook", lambda a: __import__("memorymesh.hook", fromlist=["main"]).main(a.name),
         [("name", {"choices": ["session-start", "prompt", "after-answer", "after-answer-worker", "tool-output"]})]),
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
