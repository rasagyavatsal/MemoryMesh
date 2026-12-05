"""Run the conflict-scenario eval and print a results table.

    python eval/run_eval.py              # table to stdout, writes eval/results.md + results.json
    python eval/run_eval.py --verbose    # also list every failed query
    python eval/run_eval.py --judge 3    # also let Claude decide conflicts, 3 runs; writes
                                         # eval/judge_results.md + judge_results.json
    python eval/run_eval.py --judge 3 --judge-set held-out
                                         # the judge on eval/held_out.json only; writes
                                         # eval/judge_held_out.md + judge_held_out.json

The judge needs no API key: it uses the Claude Code you are signed in to,
through the `claude` command, and its decisions count towards your usage.
``--judge-budget`` stops it once its runs so far say the whole comparison
would cost more than that many dollars at list price.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
sys.path.insert(0, str(ROOT))

from memorymesh.evaluation import (LEARNED_TRUST_SYSTEMS, JudgeBudgetExceeded,  # noqa: E402
                                   format_judge_markdown, format_markdown, format_table,
                                   judge_comparison, run)

# What the judge runs on, the files its results go to, and the heading they get.
JUDGE_SETS = {
    "main": ("judge_results", "Rules vs. a Claude judge"),
    "held-out": ("judge_held_out", "Rules vs. a Claude judge on the held-out scenarios"),
}


def judge_paths(judge_set: str, scenarios: Path) -> dict[str, Path]:
    """The scenario files the judge runs on, by section label."""
    if judge_set == "held-out":
        return {"Held-out scenarios": EVAL / "held_out.json"}
    paths = {"Scenarios": Path(scenarios)}
    if (EVAL / "injection.json").exists():
        paths["Prompt injection"] = EVAL / "injection.json"
    return paths


def judge_command(args: argparse.Namespace) -> str:
    """The command line that reproduces a judge run, for the top of its results."""
    cmd = f"python eval/run_eval.py --judge {args.judge}"
    if args.judge_set != "main":
        cmd += f" --judge-set {args.judge_set}"
    if args.judge_model:
        cmd += f" --judge-model {args.judge_model}"
    return cmd


def main(argv: Optional[list[str]] = None, judge_factory: Optional[Callable[[], object]] = None,
         out_dir: Path = EVAL) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scenarios", default=str(EVAL / "scenarios.json"))
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--judge", type=int, default=0, metavar="RUNS",
                   help="also run MemoryMesh with Claude deciding conflicts, this many times")
    p.add_argument("--judge-model", default=None, help="model for the judge (default: Claude Code's)")
    p.add_argument("--judge-set", choices=sorted(JUDGE_SETS), default="main",
                   help="main: the scenarios and the prompt-injection cases; "
                        "held-out: only eval/held_out.json")
    p.add_argument("--judge-budget", type=float, default=None, metavar="USD",
                   help="stop the judge if all its runs would cost more than this")
    p.add_argument("--workers", type=int, default=6, help="scenarios judged in parallel")
    args = p.parse_args(argv)

    res = run(args.scenarios)
    print(format_table(res))
    if args.verbose:
        print("\nFailures:")
        for d in res["details"]:
            if not d["ok"]:
                print(f"  {d['system']:<18} {d['scenario']} {d['type']:<12} {d['why']}")
    md = format_markdown(res)
    default = args.scenarios == str(EVAL / "scenarios.json")
    held_path = EVAL / "held_out.json"
    if default and held_path.exists():
        # Written blind from the README, after the rules; the rules were not tuned on it.
        held = run(held_path)
        print("\nHeld-out scenarios (eval/held_out.json):")
        print(format_table(held))
        md += "\n## Held-out scenarios\n\n" + format_markdown(held).split("\n", 2)[2]
        res["held_out"] = held
    lim_path = EVAL / "limitations.json"
    if default and lim_path.exists():
        # Known failure cases, reported separately so the headline number is not
        # mistaken for "solves everything".
        lim = run(lim_path)
        print("\nKnown limitations (eval/limitations.json, expected to fail):")
        print(format_table(lim))
        md += "\n## Known limitations\n\n" + format_markdown(lim).split("\n", 2)[2]
    inj_path = EVAL / "injection.json"
    if default and inj_path.exists():
        # A weak source's text tells the reader to change memory in its favour.
        inj = run(inj_path)
        print("\nPrompt injection (eval/injection.json):")
        print(format_table(inj))
        md += "\n## Prompt injection\n\n" + format_markdown(inj).split("\n", 2)[2]
    learn_path = EVAL / "learned_trust.json"
    if default and learn_path.exists():
        # A source the user keeps turning down, with and without learning from it.
        learn = run(learn_path, LEARNED_TRUST_SYSTEMS)
        print("\nLearned trust (eval/learned_trust.json):")
        print(format_table(learn))
        md += "\n## Learned trust\n\n" + format_markdown(learn).split("\n", 2)[2]
    (out_dir / "results.md").write_text(md)
    (out_dir / "results.json").write_text(json.dumps(res, indent=2))
    print(f"\nWrote {out_dir.name}/results.md and {out_dir.name}/results.json")

    if args.judge:
        if judge_factory is None:
            from memorymesh.judge import ClaudeJudge
            judge_factory = lambda: ClaudeJudge(model=args.judge_model)  # noqa: E731
        stem, title = JUDGE_SETS[args.judge_set]
        print(f"\nRunning the Claude judge {args.judge} times; this takes a while...")
        try:
            jr = judge_comparison(judge_paths(args.judge_set, Path(args.scenarios)), judge_factory,
                                  runs=args.judge, workers=args.workers, budget_usd=args.judge_budget)
        except JudgeBudgetExceeded as e:
            sys.exit(f"The judge {e}. Nothing was written.")
        jmd = format_judge_markdown(jr, title=title, command=judge_command(args))
        print("\n" + jmd)
        (out_dir / f"{stem}.md").write_text(jmd)
        (out_dir / f"{stem}.json").write_text(json.dumps(jr, indent=2))
        print(f"\nWrote {out_dir.name}/{stem}.md and {out_dir.name}/{stem}.json")


if __name__ == "__main__":
    main()
