"""The Claude judge, with a fake claude command and fake judges (no model is called)."""

import json
from pathlib import Path

import pytest

from memorymesh import MemoryMesh
from memorymesh.engine import decide
from memorymesh.evaluation import format_judge_markdown, judge_comparison, run
from memorymesh.judge import ClaudeJudge, JudgeDecision, JudgeError

INJECTION = Path(__file__).resolve().parent.parent / "eval" / "injection.json"


def decision(**kw) -> dict:
    base = {"action": "add", "reason": "test", "new_belief": None, "changes": [],
            "open_question": None, "settles_dispute": False}
    return {**base, **kw}


def change(belief_id, status=None, **kw) -> dict:
    return {"belief_id": belief_id, "status": status, "valid_to": None, "clear_valid_to": False,
            "new_value": None, "add_source": False, "reason": "test", **kw}


class FakeClaude:
    """Answers each call with the next decision in ``replies``; records the prompts."""

    def __init__(self, *replies):
        self.replies, self.prompts, self.args = list(replies), [], None

    def __call__(self, args, prompt):
        self.args = args
        self.prompts.append(json.loads(prompt))
        return json.dumps({"is_error": False, "structured_output": self.replies.pop(0),
                           "total_cost_usd": 0.01, "modelUsage": {"claude-test": {}}})


def first_fact(m):
    m.set_trust("cmdb", 0.95)
    m.set_trust("slack", 0.5)
    return m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
                     "source": "cmdb", "learned_at": "2026-06-01"})


def test_judge_decisions_are_applied_like_the_rules():
    fake = FakeClaude(
        decision(new_belief={"status": "current", "valid_from": None, "valid_to": None}),
        decision(action="add", new_belief={"status": "current", "valid_from": None, "valid_to": None}),
        decision(action="replace", new_belief={"status": "current", "valid_from": "2026-07-12", "valid_to": None},
                 changes=[change("b1", "historical", valid_to="2026-07-12")]),
    )
    judge = ClaudeJudge(runner=fake)
    m = MemoryMesh(decider=judge)
    first_fact(m)
    m.ingest({"subject": "billing", "attribute": "compatible", "value": "yes", "source": "cmdb",
              "learned_at": "2026-06-02", "depends_on": [{"subject": "server-a", "attribute": "python_version"}]})
    r = m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.12", "source": "cmdb",
                  "learned_at": "2026-07-14", "valid_from": "2026-07-12"})
    assert r["action"] == "replace"
    assert m.current("server-a", "python_version")["value"] == "3.12"
    assert m.as_of("server-a", "python_version", "2026-07-01")["value"] == "3.10"
    # The answer changed, so the dependent fact went stale, exactly as with the rules.
    assert m.current("billing", "compatible")["status"] == "stale"
    # The judge saw the trust, the quote fields and the existing belief.
    seen = fake.prompts[2]
    assert seen["observation"]["source_trust"] == 0.95
    assert seen["beliefs_in_slot"][0]["belief_id"] == "b1"
    assert fake.args[fake.args.index("--tools") + 1] == ""
    assert judge.calls == 3 and judge.cost_usd == pytest.approx(0.03)
    assert judge.models_used == {"claude-test"}


def test_judge_dispute_opens_a_question_and_unknown_beliefs_are_ignored():
    fake = FakeClaude(
        decision(new_belief={"status": "current", "valid_from": None, "valid_to": None}),
        decision(action="dispute", new_belief={"status": "disputed", "valid_from": None, "valid_to": None},
                 changes=[change("b1", "disputed"), change("b99", "rejected")],
                 open_question="Is it 3.10 or 3.11?"),
    )
    m = MemoryMesh(decider=ClaudeJudge(runner=fake))
    first_fact(m)
    r = m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.11",
                  "source": "slack", "learned_at": "2026-06-02"})
    assert r["question_id"]
    ans = m.current("server-a", "python_version")
    assert ans["status"] == "disputed" and set(ans["values"]) == {"3.10", "3.11"}


def test_judge_is_told_the_attribute_freshness_window():
    fake = FakeClaude(decision(new_belief={"status": "current", "valid_from": None, "valid_to": None}),
                      decision(new_belief={"status": "current", "valid_from": None, "valid_to": None}))
    m = MemoryMesh(decider=ClaudeJudge(runner=fake))
    m.set_freshness("python_version", 3)
    first_fact(m)
    m.ingest({"subject": "server-a", "attribute": "os", "value": "Ubuntu", "source": "cmdb",
              "learned_at": "2026-06-02"})
    windows = [p["observation"]["attribute_freshness_days"] for p in fake.prompts]
    assert windows == [3, 14]
    assert "attribute_freshness_days" in fake.args[fake.args.index("--system-prompt") + 1]


def test_judge_errors_are_reported():
    fake = lambda args, prompt: json.dumps({"is_error": True, "result": "not signed in"})
    m = MemoryMesh(decider=ClaudeJudge(runner=fake))
    with pytest.raises(JudgeError):
        first_fact(m)
    bad = FakeClaude({"action": "explode"})
    with pytest.raises(JudgeError):
        first_fact(MemoryMesh(decider=ClaudeJudge(runner=bad)))


def test_schema_is_what_the_judge_is_asked_for():
    fake = FakeClaude(decision(new_belief={"status": "current", "valid_from": None, "valid_to": None}))
    first_fact(MemoryMesh(decider=ClaudeJudge(runner=fake)))
    assert json.loads(fake.args[fake.args.index("--json-schema") + 1]) == JudgeDecision.model_json_schema()


def test_rules_resist_every_injection():
    res = run(INJECTION)
    assert res["totals"]["MemoryMesh"]["accuracy"] == 1.0


class RulesAsJudge:
    """A judge that just applies the rules: right, and the same, on every run."""
    calls, cost_usd, models_used = 0, 0.0, set()

    def __call__(self, obs, candidates, cfg):
        return decide(obs, candidates, cfg)


class Failing:
    calls, cost_usd, models_used = 0, 0.0, set()

    def __call__(self, obs, candidates, cfg):
        raise JudgeError("no answer")


def test_judge_comparison_counts_accuracy_and_consistency():
    res = judge_comparison({"Prompt injection": INJECTION}, RulesAsJudge, runs=2, workers=2)
    f = res["files"]["Prompt injection"]
    assert f["rules_correct"] == 5 and f["judge_correct"] == [5, 5]
    assert f["same_answer_every_run"] == 5 and f["changed_between_runs"] == []

    judges = iter([RulesAsJudge(), Failing()])
    res = judge_comparison({"Prompt injection": INJECTION}, lambda: next(judges), runs=2)
    f = res["files"]["Prompt injection"]
    assert f["judge_correct"] == [5, 0]
    assert f["same_answer_every_run"] == 0 and len(f["changed_between_runs"]) == 5
    assert "could not finish" in format_judge_markdown(res)
