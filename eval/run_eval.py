"""Run MemoryMesh conflict-scenario evaluations and optional Claude judge comparison."""

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
sys.path.insert(0, str(ROOT))
from memorymesh import evaluation as ev  # noqa: E402

JUDGE_SETS = {"main": ("judge_results", "Rules vs. a Claude judge"), "held-out": ("judge_held_out", "Rules vs. a Claude judge on the held-out scenarios")}
judge_paths = lambda s, sc: {"Held-out scenarios": EVAL / "held_out.json"} if s == "held-out" else {"Scenarios": Path(sc), **({"Prompt injection": EVAL / "injection.json"} if (EVAL / "injection.json").exists() else {})}
judge_command = lambda a: f"python eval/run_eval.py --judge {a.judge}" + (f" --judge-set {a.judge_set}" if a.judge_set != "main" else "") + (f" --judge-model {a.judge_model}" if a.judge_model else "")


def main(argv: list[str] | None = None, judge_factory: Callable[[], object] | None = None, out_dir: Path = EVAL) -> None:
    p = argparse.ArgumentParser()
    for flag, kw in [("--scenarios", {"default": str(EVAL / "scenarios.json")}), ("--verbose", {"action": "store_true"}),
                     ("--judge", {"type": int, "default": 0, "metavar": "RUNS"}), ("--judge-model", {}),
                     ("--judge-set", {"choices": sorted(JUDGE_SETS), "default": "main"}),
                     ("--judge-budget", {"type": float, "metavar": "USD"}), ("--workers", {"type": int, "default": 6})]:
        p.add_argument(flag, **kw)
    args = p.parse_args(argv)
    res = ev.run(args.scenarios)
    print(ev.format_table(res))
    if args.verbose:
        for d in (x for x in res["details"] if not x["ok"]):
            print(f"  {d['system']:<18} {d['scenario']} {d['type']:<12} {d['why']}")
    md = ev.format_markdown(res)
    if args.scenarios == str(EVAL / "scenarios.json"):
        for fname, heading, systems, key in (("held_out.json", "Held-out scenarios", None, "held_out"), ("limitations.json", "Known limitations", None, None),
                                             ("injection.json", "Prompt injection", None, None), ("learned_trust.json", "Learned trust", ev.LEARNED_TRUST_SYSTEMS, None)):
            if (path := EVAL / fname).exists():
                sub = ev.run(path, systems)
                print(f"\n{heading} (eval/{fname}):\n{ev.format_table(sub)}")
                md += f"\n## {heading}\n\n" + ev.format_markdown(sub).split("\n", 2)[2]
                if key:
                    res[key] = sub
    (out_dir / "results.md").write_text(md)
    (out_dir / "results.json").write_text(json.dumps(res, indent=2))
    if args.judge:
        if judge_factory is None:
            from memorymesh.judge import ClaudeJudge
            judge_factory = lambda: ClaudeJudge(model=args.judge_model)
        stem, title = JUDGE_SETS[args.judge_set]
        try:
            jr = ev.judge_comparison(judge_paths(args.judge_set, Path(args.scenarios)), judge_factory, runs=args.judge, workers=args.workers, budget_usd=args.judge_budget)
        except ev.JudgeBudgetExceeded as e:
            sys.exit(f"The judge {e}. Nothing was written.")
        (out_dir / f"{stem}.md").write_text(ev.format_judge_markdown(jr, title=title, command=judge_command(args)))
        (out_dir / f"{stem}.json").write_text(json.dumps(jr, indent=2))


if __name__ == "__main__":
    main()
