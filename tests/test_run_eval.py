"""The eval runner: the held-out section, and limiting the judge to the held-out set."""

import importlib.util
import json
from pathlib import Path

import pytest

from memorymesh.engine import decide
from memorymesh.evaluation import JudgeBudgetExceeded, judge_comparison

EVAL = Path(__file__).resolve().parent.parent / "eval"
spec = importlib.util.spec_from_file_location("run_eval", EVAL / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)


class RulesAsJudge:
    """A judge that just applies the rules, at a made-up price per run."""

    def __init__(self, cost_usd: float = 0.0):
        self.calls, self.cost_usd, self.models_used = 0, cost_usd, {"claude-test"}

    def __call__(self, obs, candidates, cfg):
        self.calls += 1
        return decide(obs, candidates, cfg)


def test_held_out_set_is_its_own_file_with_labelled_scenarios():
    data = json.loads((EVAL / "held_out.json").read_text())
    ids = [s["id"] for s in data["scenarios"]]
    assert len(ids) == len(set(ids)) >= 25
    assert all("expect_dispute" in s for s in data["scenarios"])
    main_ids = {s["id"] for s in json.loads((EVAL / "scenarios.json").read_text())["scenarios"]}
    assert not main_ids & set(ids)


def test_judge_set_picks_the_files():
    held = run_eval.judge_paths("held-out", EVAL / "scenarios.json")
    assert held == {"Held-out scenarios": EVAL / "held_out.json"}
    main = run_eval.judge_paths("main", EVAL / "scenarios.json")
    assert list(main) == ["Scenarios", "Prompt injection"]


def test_results_have_a_held_out_section_and_the_held_out_judge_has_its_own_files(tmp_path):
    run_eval.main(["--judge", "2", "--judge-set", "held-out", "--judge-model", "claude-test",
                   "--workers", "2"], judge_factory=RulesAsJudge, out_dir=tmp_path)
    md = (tmp_path / "results.md").read_text()
    assert "\n## Held-out scenarios\n" in md
    res = json.loads((tmp_path / "results.json").read_text())
    n = len(json.loads((EVAL / "held_out.json").read_text())["scenarios"])
    assert res["held_out"]["n_scenarios"] == n
    assert res["n_scenarios"] > n  # the main scenarios are still the top level

    assert not (tmp_path / "judge_results.md").exists()
    jmd = (tmp_path / "judge_held_out.md").read_text()
    assert jmd.startswith("# Rules vs. a Claude judge on the held-out scenarios")
    assert "`python eval/run_eval.py --judge 2 --judge-set held-out --judge-model claude-test`" in jmd
    jr = json.loads((tmp_path / "judge_held_out.json").read_text())
    assert list(jr["files"]) == ["Held-out scenarios"]
    f = jr["files"]["Held-out scenarios"]
    assert f["n_scenarios"] == n and f["judge_correct"] == [f["rules_correct"]] * 2


def test_judge_stops_when_its_runs_would_go_over_budget():
    paths = {"Prompt injection": EVAL / "injection.json"}
    with pytest.raises(JudgeBudgetExceeded) as e:
        judge_comparison(paths, lambda: RulesAsJudge(cost_usd=2.0), runs=3, budget_usd=5.0)
    assert e.value.spent == 2.0 and e.value.projected == 6.0
    res = judge_comparison(paths, lambda: RulesAsJudge(cost_usd=1.0), runs=3, budget_usd=5.0)
    assert res["cost_usd"] == 3.0


def test_runner_exits_without_writing_when_over_budget(tmp_path):
    with pytest.raises(SystemExit, match="over the \\$1.00 budget"):
        run_eval.main(["--judge", "2", "--judge-set", "held-out", "--judge-budget", "1"],
                      judge_factory=lambda: RulesAsJudge(cost_usd=1.0), out_dir=tmp_path)
    assert not (tmp_path / "judge_held_out.md").exists()
