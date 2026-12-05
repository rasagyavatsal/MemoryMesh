"""Replay Maya's demo story in the terminal and query the resulting memory."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memorymesh import MemoryMesh  # noqa: E402
from memorymesh.demo import can_hold_demo, load_demo  # noqa: E402

COLOURS = {"add": 37, "reinforce": 32, "replace": 36, "modify": 36, "coexist": 34, "historical": 35, "reject": 31, "dispute": 33, "retract": 31, "resolve": 32}
QUERIES = [
    ("laptop python_version now", "current", ("laptop", "python_version"), None), ("laptop python_version on 2026-07-01", "as_of", ("laptop", "python_version", "2026-07-01"), None),
    ("recipes-app: tests pass on laptop?", "current", ("tests", "pass_on_laptop"), "recipes-app"), ("client-shop: shop-db region on 2026-08-05 (known now)", "as_of", ("shop-db", "region", "2026-08-05"), "client-shop"),
    ("client-shop: shop-db region (believed 2026-08-05)", "believed_at", ("shop-db", "region", "2026-08-05"), "client-shop"), ("recipes-app: api port", "current", ("api", "port"), "recipes-app"),
    ("client-api: api port", "current", ("api", "port"), "client-api"), ("client-shop: deploy branch in staging", "current", ("storefront", "deploy_branch", "staging"), "client-shop"),
    ("taskweave supports Python 3.12?", "current", ("taskweave", "supports_python_3_12"), None), ("home-server runs", "current", ("home-server", "runs"), None),
    ("client-shop: deadline", "current", ("shop", "deadline"), "client-shop"), ("recipes-app: hosting", "current", ("app", "hosting"), "recipes-app"),
    ("client-shop: stripe mode in prod", "current", ("payments", "stripe_mode", "prod"), "client-shop"), ("client-shop: launch date", "current", ("shop", "launch_date"), "client-shop"),
    ("Maya's package manager (from any project)", "current", ("maya", "package_manager"), "client-api"),
]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default=":memory:")
    p.add_argument("--claude", action="store_true")
    args = p.parse_args()
    if args.db != ":memory:" and Path(args.db).exists():
        old = MemoryMesh(args.db)
        if not can_hold_demo(old):
            sys.exit(f"{args.db} holds facts that are not the demo; choose another file.")
        old.store.conn.close()
        for s in ("", "-wal", "-shm"):
            Path(args.db + s).unlink(missing_ok=True)
    m = MemoryMesh(args.db)
    print("Replaying Maya's notes...\n")
    for r in load_demo(m, use_claude=args.claude):
        f = r["fact"]
        ctx, proj, col = (f"@{f['context']}" if f.get("context") else ""), (f"{f['project']}: " if f.get("project") else ""), (f"\033[{COLOURS[r['action']]}m" if r["action"] in COLOURS else "")
        print(f"{r['date'][:10]} {r['source']:<14} {proj}{f['subject']}.{f['attribute']}{ctx} = {f.get('value')}\n    {col}{r['action'].upper():<10}\033[0m {r['reason']}")
        if r["stale"]:
            print(f"    \033[33mSTALE     \033[0m cascade marked {', '.join(r['stale'])} stale")
    print("\nAsking the memory:\n")
    for label, method, a, proj in QUERIES:
        ans = getattr(m, method)(*a, project=proj)
        val = ans.get("value") or ", ".join(ans.get("values") or []) or "-"
        print(f"  {label:<62} {val:<22} [{ans['status']}]" + (f"  ({ans['note']})" if ans.get("note") else "") + (f"\n      ? {ans['question']['question']}" if ans.get("question") else ""))


if __name__ == "__main__":
    main()
