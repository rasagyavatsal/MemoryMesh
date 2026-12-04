"""The ``memorymesh`` command.

    memorymesh ui          write the personal memory as a web page and open it
    memorymesh demo        the same for the demo story, which never touches your memory
    memorymesh review      go through what waits for you: aliases, disputes, stale and old facts, drifted trust
    memorymesh purge       remove a value stored by mistake, such as a password, history included
    memorymesh freshness   show or set how long an attribute's values stay fresh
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


def cmd_review(args) -> int:
    from . import review
    from .memory import MemoryMesh
    db = args.db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        print("Nothing to review: nothing has been remembered yet.")
        return 0
    project = None if args.all else (args.project if args.project is not None
                                     else paths.detect_project())
    memory = MemoryMesh(db)
    try:
        review.run(memory, project, args.days, list_only=args.list)
    finally:
        memory.store.conn.close()
    return 0


def cmd_purge(args) -> int:
    from .memory import MemoryMesh
    db = args.db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        print("Nothing to purge: nothing has been remembered yet.")
        return 1
    memory = MemoryMesh(db)
    try:
        kw = {"value": args.value, "context": args.context}
        try:
            if args.project is not None:
                plan = memory.purge(args.subject, args.attribute, project=args.project, dry_run=True, **kw)
            else:
                # The current folder's project first, then wherever the fact is known.
                try:
                    plan = memory.purge(args.subject, args.attribute, project=paths.detect_project(),
                                        dry_run=True, **kw)
                except ValueError:
                    plan = memory.purge(args.subject, args.attribute, dry_run=True, **kw)
        except ValueError as e:
            print(e)
            return 1
        where = f" in project '{plan['project']}'" if plan["project"] else ""
        print(f"This removes {plan['subject']}.{plan['attribute']}{where} from every version, the "
              f"log and the search index, keeping only a record that it was purged. It can't be "
              f"undone.")
        for b in plan["beliefs"]:
            ctx = f" @{b['context']}" if b["context"] else ""
            print(f"  {b['belief_id']}{ctx}  {b['status']:<10}  {b['value']}  "
                  f"({b['versions']} version{'s' * (b['versions'] != 1)})")
        if not args.yes:
            try:
                answer = input("Purge? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer not in ("y", "yes"):
                print("Nothing was changed.")
                return 1
        out = memory.purge(args.subject, args.attribute, project=plan["project"], **kw)
        print(f"Purged {len(out['beliefs'])} belief(s), {out['versions']} versions.")
        if out.get("note"):
            print(out["note"])
        page = Path(db).with_suffix(".html")
        if db != ":memory:" and page.exists():  # the page written by `memorymesh ui` holds a copy
            from . import viewer
            viewer.write(memory, page, db)
            print(f"Rewrote {page} without it.")
    finally:
        memory.store.conn.close()
    return 0


def cmd_freshness(args) -> int:
    from .memory import MemoryMesh
    db = args.db or paths.personal_db()
    changing = args.days is not None or args.reset
    if changing and not args.attribute:
        print("Name the attribute whose freshness window to set.")
        return 1
    if args.days is not None and args.reset:
        print("Give a number of days or --reset, not both.")
        return 1
    # Only setting a window creates the database; showing one never does.
    memory = MemoryMesh(db if changing or Path(db).exists() else ":memory:")
    try:
        if changing:
            try:
                out = memory.set_freshness(args.attribute, None if args.reset else args.days)
            except ValueError as e:
                print(e)
                return 1
            how = "the default, " if out["default"] else ""
            print(f"{out['attribute']}: values stay fresh for {how}{out['freshness_days']:g} days.")
            return 0
        windows = memory.freshness_windows()
        if args.attribute:
            from .normalize import normalize_attribute
            a = normalize_attribute(args.attribute, memory.store.aliases("attribute"))
            days = windows["attributes"].get(a)
            how = "the default, " if days is None else ""
            print(f"{a}: values stay fresh for {how}{days or windows['default']:g} days.")
            return 0
        print(f"Values stay fresh for {windows['default']:g} days unless their attribute says otherwise.")
        for a, days in windows["attributes"].items():
            print(f"  {a}: {days:g} days")
    finally:
        memory.store.conn.close()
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

    from .memory import REVIEW_AFTER_DAYS
    review = sub.add_parser(
        "review", help="go through what waits for you: aliases, disputes, stale and old facts, drifted trust",
        description="Gathers what the memory needs a person for into one list and asks about each "
                    "item in turn: attributes that may be two names for one thing or hold several "
                    "values, open questions (oldest first), stale facts, and facts nobody has "
                    "confirmed in a while. Nothing changes without your answer; Enter skips an "
                    "item and q stops. Covers the current project and global facts.")
    review.add_argument("--list", action="store_true", help="only print the list; ask nothing")
    review.add_argument("--project", help="review this project instead of the current folder's")
    review.add_argument("--all", action="store_true", help="review every project")
    review.add_argument("--days", type=float, default=REVIEW_AFTER_DAYS,
                        help=f"raise facts unconfirmed for this many days (default {REVIEW_AFTER_DAYS})")
    review.add_argument("--db", help="database file (default: ~/.memorymesh/memory.db)")
    review.set_defaults(func=cmd_review)

    purge = sub.add_parser(
        "purge", help="remove a value stored by mistake, such as a password, history included",
        description="Removes the values of a fact from everywhere the memory keeps them: every "
                    "version of it, the log of what the memory was told, quotes, the search index "
                    "and cached embeddings. The log keeps a record that a purge happened, when and "
                    "on which fact, without the value. It shows what it will remove and asks "
                    "first. For an ordinary correction, retract the value instead; that keeps it "
                    "as history.")
    purge.add_argument("subject", help="the fact's subject, e.g. 'shop-db'")
    purge.add_argument("attribute", help="the fact's attribute, e.g. 'admin_password'")
    purge.add_argument("--value", help="purge only this value; without it, every value the fact held")
    purge.add_argument("--context", help="purge only values in this context, e.g. 'prod'")
    purge.add_argument("--project", help="the fact's project; default: the "
                                         "current folder's, else wherever the fact is known")
    purge.add_argument("--yes", "-y", action="store_true", help="don't ask before purging")
    purge.add_argument("--db", help="database file (default: ~/.memorymesh/memory.db)")
    purge.set_defaults(func=cmd_purge)

    freshness = sub.add_parser(
        "freshness", help="show or set how long an attribute's values stay fresh",
        description="A value nobody has confirmed for its attribute's freshness window may have "
                    "changed, so a later claim that contradicts it without saying whether it "
                    "changed or was wrong is read as a possible change. Every attribute uses the "
                    "default window unless it is given its own: shorter for one that changes "
                    "often, longer for one that rarely does. With no arguments, lists the "
                    "attributes that have their own.")
    freshness.add_argument("attribute", nargs="?", help="the attribute, e.g. 'node_version'")
    freshness.add_argument("days", nargs="?", type=float, help="its window in days")
    freshness.add_argument("--reset", action="store_true", help="return the attribute to the default")
    freshness.add_argument("--db", help="database file (default: ~/.memorymesh/memory.db)")
    freshness.set_defaults(func=cmd_freshness)

    mcp = sub.add_parser("mcp", help="run the MCP server over stdio (Claude Code starts this)")
    mcp.set_defaults(func=cmd_mcp)

    install = sub.add_parser(
        "install", help="set up Claude Code to use your personal memory in every project",
        description="Registers the MCP server at user scope, adds a short note to your user-level "
                    "CLAUDE.md, three hooks and the /remember skill. It shows what it will "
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
