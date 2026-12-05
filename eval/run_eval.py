"""Run MemoryMesh evaluations against naive baselines (and optionally the live Claude Curator)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
sys.path.insert(0, str(ROOT))

from memorymesh import evaluation as ev  # noqa: E402
from memorymesh.curator import Curator  # noqa: E402


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Score MemoryMesh against Store->Retrieve baselines.")
    p.add_argument("--scenarios", default=str(EVAL / "scenarios.json"))
    p.add_argument("--curator", action="store_true", help="Also run the live Claude Curator via signed-in claude CLI.")
    p.add_argument("--model", help="Optional Claude model for --curator.")
    args = p.parse_args(argv)

    systems = {
        "Latest-write-wins": lambda _: ev.LatestWriteWinsBaseline(),
        "Append-only": lambda _: ev.AppendOnlyBaseline(),
    }
    if args.curator:
        cur = Curator(model=args.model)
        systems = {"MemoryMesh (Curator)": lambda srcs: ev.AgentMemoryAdapter(srcs, cur), **systems}

    res = ev.run_eval(args.scenarios, systems=systems)
    print(ev.format_table(res))


if __name__ == "__main__":
    main()
