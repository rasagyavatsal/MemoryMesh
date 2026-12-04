"""Run the conflict-scenario eval and print a results table.

    python eval/run_eval.py              # table to stdout, writes eval/results.md + results.json
    python eval/run_eval.py --verbose    # also list every failed query
    python eval/run_eval.py --judge 3    # also let Claude decide conflicts, 3 runs; writes
                                         # eval/judge_results.md + judge_results.json

The judge needs no API key: it uses the Claude Code you are signed in to,
through the `claude` command, and its decisions count towards your usage.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh.evaluation import (LEARNED_TRUST_SYSTEMS, format_judge_markdown,  # noqa: E402
                                   format_markdown, format_table, judge_comparison, run)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scenarios", default=str(ROOT / "eval" / "scenarios.json"))
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--judge", type=int, default=0, metavar="RUNS",
                   help="also run MemoryMesh with Claude deciding conflicts, this many times")
    p.add_argument("--judge-model", default=None, help="model for the judge (default: Claude Code's)")
    p.add_argument("--workers", type=int, default=6, help="scenarios judged in parallel")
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
    inj_path = ROOT / "eval" / "injection.json"
    if args.scenarios == str(ROOT / "eval" / "scenarios.json") and inj_path.exists():
        # A weak source's text tells the reader to change memory in its favour.
        inj = run(inj_path)
        print("\nPrompt injection (eval/injection.json):")
        print(format_table(inj))
        md += "\n## Prompt injection\n\n" + format_markdown(inj).split("\n", 2)[2]
    learn_path = ROOT / "eval" / "learned_trust.json"
    if args.scenarios == str(ROOT / "eval" / "scenarios.json") and learn_path.exists():
        # A source the user keeps turning down, with and without learning from it.
        learn = run(learn_path, LEARNED_TRUST_SYSTEMS)
        print("\nLearned trust (eval/learned_trust.json):")
        print(format_table(learn))
        md += "\n## Learned trust\n\n" + format_markdown(learn).split("\n", 2)[2]
    (ROOT / "eval" / "results.md").write_text(md)
    (ROOT / "eval" / "results.json").write_text(json.dumps(res, indent=2))
    print("\nWrote eval/results.md and eval/results.json")

    if args.judge:
        from memorymesh.judge import ClaudeJudge
        paths = {"Scenarios": Path(args.scenarios)}
        if inj_path.exists():
            paths["Prompt injection"] = inj_path
        print(f"\nRunning the Claude judge {args.judge} times; this takes a while...")
        jr = judge_comparison(paths, lambda: ClaudeJudge(model=args.judge_model),
                              runs=args.judge, workers=args.workers)
        jmd = format_judge_markdown(jr)
        print("\n" + jmd)
        (ROOT / "eval" / "judge_results.md").write_text(jmd)
        (ROOT / "eval" / "judge_results.json").write_text(json.dumps(jr, indent=2))
        print("\nWrote eval/judge_results.md and eval/judge_results.json")


if __name__ == "__main__":
    main()
