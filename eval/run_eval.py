"""Run the conflict-scenario eval and print a results table.

    python eval/run_eval.py              # table to stdout, writes eval/results.md + results.json
    python eval/run_eval.py --verbose    # also list every failed query
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh.evaluation import format_markdown, format_table, run  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.json"))
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()

    res = run(args.scenarios)
    print(format_table(res))
    if args.verbose:
        print("\nFailures:")
        for d in res["details"]:
            if not d["ok"]:
                print(f"  {d['system']:<18} {d['scenario']} {d['type']:<12} {d['why']}")
    md = format_markdown(res)
    lim_path = ROOT / "eval" / "limitations.json"
    if args.scenarios == str(ROOT / "eval" / "scenarios.json") and lim_path.exists():
        # Known failure cases, reported separately so the headline number is not
        # mistaken for "solves everything".
        lim = run(lim_path)
        print("\nKnown limitations (eval/limitations.json, expected to fail):")
        print(format_table(lim))
        md += "\n## Known limitations\n\n" + format_markdown(lim).split("\n", 2)[2]
    (ROOT / "eval" / "results.md").write_text(md)
    (ROOT / "eval" / "results.json").write_text(json.dumps(res, indent=2))
    print("\nWrote eval/results.md and eval/results.json")


if __name__ == "__main__":
    main()
