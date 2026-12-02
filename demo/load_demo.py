"""Replay the demo notes and narrate every decision, then ask the memory questions.

    python demo/load_demo.py                    # in-memory, prints the story
    python demo/load_demo.py --db memorymesh.db # persist (the web UI reads this file)
    python demo/load_demo.py --claude           # extract facts from note text with Claude
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh import MemoryMesh  # noqa: E402
from memorymesh.demo import load_demo  # noqa: E402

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
    p.add_argument("--claude", action="store_true", help="extract facts from text with Claude")
    args = p.parse_args()

    if args.db != ":memory:" and Path(args.db).exists():
        Path(args.db).unlink()
    m = MemoryMesh(args.db)
    print("Replaying team notes...\n")
    for r in load_demo(m, use_claude=args.claude):
        f = r["fact"]
        c = COLOURS.get(r["action"], "")
        ctx = f"@{f['context']}" if f.get("context") else ""
        print(f"{r['date'][:10]} {r['source']:<12} {f['subject']}.{f['attribute']}{ctx} = {f.get('value')}")
        print(f"    {c}{r['action'].upper():<10}{RESET} {r['reason']}")
        if r["stale"]:
            print(f"    \033[33mSTALE     {RESET} cascade marked {', '.join(r['stale'])} stale")
    print("\nAsking the memory:\n")
    show("server-a python_version now", m.current("server-a", "python_version"))
    show("server-a python_version on 2026-07-01 (valid time)", m.as_of("server-a", "python_version", "2026-07-01"))
    show("what did we believe on 2026-07-13? (transaction time)", m.believed_at("server-a", "python_version", "2026-07-13"))
    show("billing-worker release_status now", m.current("billing-worker", "release_status"))
    show("payments-db primary_region (no context)", m.current("payments-db", "primary_region"))
    show("payments-db primary_region in staging", m.current("payments-db", "primary_region", "staging"))
    show("payments-db port on 2026-06-10 (as we know it now)", m.as_of("payments-db", "port", "2026-06-10T18:00:00"))
    show("payments-db port, as believed on 2026-06-10", m.believed_at("payments-db", "port", "2026-06-10T18:00:00"))
    show("platform-team on_call", m.current("platform-team", "on_call"))
    show("db-vendor support_tier", m.current("db-vendor", "support_tier"))
    if args.db != ":memory:":
        print(f"\nSaved to {args.db}. Start the UI with: uvicorn memorymesh.api:app --reload")


if __name__ == "__main__":
    main()
