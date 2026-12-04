"""Replay Maya's story and narrate every decision, then ask the memory questions.

    python demo/load_demo.py                    # in-memory, prints the story
    python demo/load_demo.py --db demo.db       # persist to a demo database
    python demo/load_demo.py --claude           # read the note text with your signed-in Claude Code

To explore the story as a web page, run ``memorymesh demo`` instead.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh import MemoryMesh  # noqa: E402
from memorymesh.demo import can_hold_demo, load_demo  # noqa: E402

COLOURS = {"add": "\033[37m", "reinforce": "\033[32m", "replace": "\033[36m", "modify": "\033[36m",
           "coexist": "\033[34m", "historical": "\033[35m", "reject": "\033[31m",
           "dispute": "\033[33m", "retract": "\033[31m", "resolve": "\033[32m"}
RESET = "\033[0m"


def show(label: str, ans: dict) -> None:
    val = ans.get("value") or ", ".join(ans.get("values") or []) or "-"
    extra = f"  ({ans['note']})" if ans.get("note") else ""
    q = f"\n      ? {ans['question']['question']}" if ans.get("question") else ""
    print(f"  {label:<62} {val:<22} [{ans['status']}]{extra}{q}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default=":memory:")
    p.add_argument("--claude", action="store_true", help="read the note text with your signed-in Claude Code")
    args = p.parse_args()

    if args.db != ":memory:" and Path(args.db).exists():
        old = MemoryMesh(args.db)
        if not can_hold_demo(old):
            sys.exit(f"{args.db} holds facts that are not the demo; choose another file.")
        old.store.conn.close()
        for suffix in ("", "-wal", "-shm"):
            Path(args.db + suffix).unlink(missing_ok=True)
    m = MemoryMesh(args.db)
    print("Replaying Maya's notes...\n")
    for r in load_demo(m, use_claude=args.claude):
        f = r["fact"]
        c = COLOURS.get(r["action"], "")
        ctx = f"@{f['context']}" if f.get("context") else ""
        proj = f"{f['project']}: " if f.get("project") else ""
        print(f"{r['date'][:10]} {r['source']:<14} {proj}{f['subject']}.{f['attribute']}{ctx} = {f.get('value')}")
        print(f"    {c}{r['action'].upper():<10}{RESET} {r['reason']}")
        if r["stale"]:
            print(f"    \033[33mSTALE     {RESET} cascade marked {', '.join(r['stale'])} stale")
    print("\nAsking the memory:\n")
    show("laptop python_version now", m.current("laptop", "python_version"))
    show("laptop python_version on 2026-07-01 (valid time)", m.as_of("laptop", "python_version", "2026-07-01"))
    show("recipes-app: tests pass on laptop?", m.current("tests", "pass_on_laptop", project="recipes-app"))
    show("client-shop: shop-db region on 2026-08-05 (as known now)",
         m.as_of("shop-db", "region", "2026-08-05", project="client-shop"))
    show("client-shop: shop-db region, as believed on 2026-08-05",
         m.believed_at("shop-db", "region", "2026-08-05", project="client-shop"))
    show("recipes-app: api port", m.current("api", "port", project="recipes-app"))
    show("client-api: api port", m.current("api", "port", project="client-api"))
    show("client-shop: deploy branch in staging",
         m.current("storefront", "deploy_branch", "staging", project="client-shop"))
    show("taskweave supports Python 3.12?", m.current("taskweave", "supports_python_3_12"))
    show("home-server runs", m.current("home-server", "runs"))
    show("client-shop: deadline", m.current("shop", "deadline", project="client-shop"))
    show("recipes-app: hosting", m.current("app", "hosting", project="recipes-app"))
    show("client-shop: stripe mode in prod", m.current("payments", "stripe_mode", "prod", project="client-shop"))
    show("client-shop: launch date", m.current("shop", "launch_date", project="client-shop"))
    show("Maya's package manager (from any project)", m.current("maya", "package_manager", project="client-api"))
    if args.db != ":memory:":
        print(f"\nSaved to {args.db}. Open it with: memorymesh ui --db {args.db}")


if __name__ == "__main__":
    main()
