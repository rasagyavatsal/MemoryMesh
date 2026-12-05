"""Replay the SNH '26 MemoryMesh demo in the terminal and run bitemporal & conflict queries."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memorymesh.db import MemoryDB  # noqa: E402
from memorymesh.demo import load_snh_demo  # noqa: E402

QUERIES = [
    ("infra: server-a python_version (now)", "current", ("server-a", "python_version"), {"project": "infra"}),
    ("infra: server-a python_version (as of 2026-06-15)", "as_of", ("server-a", "python_version", "2026-06-15"), {"project": "infra"}),
    ("infra: payments-app tests_pass (now — dependency cascade)", "current", ("payments-app", "tests_pass"), {"project": "infra"}),
    ("infra: server-a runs (multi-valued coexist)", "current", ("server-a", "runs"), {"project": "infra"}),
    ("client-shop: storefront deploy_branch (staging)", "current", ("storefront", "deploy_branch"), {"context": "staging", "project": "client-shop"}),
    ("client-shop: storefront deploy_branch (prod)", "current", ("storefront", "deploy_branch"), {"context": "prod", "project": "client-shop"}),
    ("client-shop: shop-db region on 2026-08-05 (as_of, known now)", "as_of", ("shop-db", "primary_region", "2026-08-05"), {"project": "client-shop"}),
    ("client-shop: shop-db region on 2026-08-05 (believed_at then)", "believed_at", ("shop-db", "primary_region", "2026-08-05"), {"project": "client-shop"}),
    ("client-shop: shop launch_date (open dispute)", "current", ("shop", "launch_date"), {"project": "client-shop"}),
    ("global: user package_manager (visible in any project)", "current", ("user", "package_manager"), {"project": "infra"}),
]


def main() -> None:
    p = argparse.ArgumentParser(description="Replay the SNH '26 MemoryMesh demo in the terminal.")
    p.add_argument("--db", default=":memory:")
    args = p.parse_args()
    db = MemoryDB(args.db)
    print("Replaying SNH '26 demo...\n")
    for r in load_snh_demo(db):
        m = r["memory"] or {}
        label = f"{m.get('project') + ': ' if m.get('project') else ''}{m.get('subject', '')}.{m.get('attribute', '')} = {m.get('value', '')}"
        print(f"  {r['action'].upper():<10} {label:<46} {r['reason']}")
        if r["stale"]:
            print(f"  STALE      cascaded stale to {', '.join(r['stale'])}")
    print("\nQuerying the bitemporal memory graph:\n")
    for title, method, pos, kw in QUERIES:
        ans = getattr(db, method)(*pos, **kw)
        val = ans.get("value") or ", ".join(ans.get("values") or []) or "-"
        print(f"  {title:<62} {val:<16} [{ans['status']}]")
        if ans.get("question"):
            print(f"      ? {ans['question']['question']}")
    db.close()


if __name__ == "__main__":
    main()
