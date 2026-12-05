"""Eval regression, the demo's guard, and extraction with a fake claude command (no network)."""

import json

import pytest

from memorymesh import MemoryMesh
from memorymesh.evaluation import format_markdown, format_table, run
from memorymesh.extract import ExtractedFact, Extraction, ExtractionError, extract_facts


def test_the_demo_never_goes_into_a_memory_with_other_facts():
    from memorymesh.demo import load_demo
    m = MemoryMesh()
    m.ingest({"subject": "laptop", "attribute": "os", "value": "macOS"})
    with pytest.raises(ValueError, match="database of its own"):
        load_demo(m)


def test_eval_memorymesh_beats_baselines():
    res = run()
    assert res["n_scenarios"] >= 20
    mm = res["totals"]["MemoryMesh"]["accuracy"]
    assert mm == 1.0
    assert mm > res["totals"]["Latest-write-wins"]["accuracy"]
    assert mm > res["totals"]["Append-only"]["accuracy"]


def test_eval_memorymesh_never_asks_what_it_should_settle():
    d = run()["disputes"]["MemoryMesh"]
    assert d["should_settle"] >= 50 and d["false_disputes"] == 0
    assert d["precision"] == 1.0 and d["recall"] == 1.0


def test_dispute_rates_count_only_labelled_scenarios(tmp_path):
    first = {"subject": "db", "attribute": "port", "value": "5432", "source": "alice",
             "learned_at": "2026-06-01"}
    contradiction = {**first, "value": "5433", "source": "bob", "learned_at": "2026-06-02"}
    query = {"type": "current", "subject": "db", "attribute": "port", "expect": {}}
    sc = lambda id, steps, **kw: {"id": id, "category": "dispute", "name": id,
                                  "observations": steps, "queries": [query], **kw}
    scenarios = {"sources": {"alice": 0.7, "bob": 0.7}, "expect_dispute": False, "scenarios": [
        sc("asked-rightly", [first, contradiction], expect_dispute=True),
        sc("asked-wrongly", [first, contradiction]),
        sc("settled", [first, {**contradiction, "kind": "change"}]),
        sc("missed", [first, {**contradiction, "kind": "change"}], expect_dispute=True),
    ]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(scenarios))
    res = run(path)
    mm = res["disputes"]["MemoryMesh"]
    assert (mm["should_settle"], mm["false_disputes"], mm["false_dispute_rate"]) == (2, 1, 0.5)
    assert (mm["questions_asked"], mm["warranted"], mm["precision"]) == (2, 1, 0.5)
    assert (mm["should_ask"], mm["recall"]) == (2, 0.5)
    lww = res["disputes"]["Latest-write-wins"]
    assert lww["false_disputes"] == 0 and lww["precision"] is None and lww["recall"] == 0.0
    assert res["false_disputes"] == [{"scenario": "asked-wrongly", "name": "asked-wrongly",
                                      "system": "MemoryMesh"}]
    md = format_markdown(res)
    assert "| False dispute rate | 1/2 (50.0%) | 0/2 (0.0%) | 0/2 (0.0%) |" in md
    assert "| Dispute precision | 1/2 (50.0%) | n/a | n/a |" in md
    assert "asked-wrongly (asked-wrongly): asked a question it should have settled" in md
    assert "False dispute rate" in format_table(res)

    del scenarios["expect_dispute"]
    path.write_text(json.dumps(scenarios))
    res = run(path)
    assert res["disputes"]["MemoryMesh"]["should_settle"] == 0
    scenarios["scenarios"] = scenarios["scenarios"][1:3]
    path.write_text(json.dumps(scenarios))
    res = run(path)
    assert res["disputes"] is None and "False dispute rate" not in format_markdown(res)


def test_a_confirmed_alias_counts_only_when_the_system_asked(tmp_path):
    steps = [
        {"subject": "server-a", "attribute": "python_version", "value": "3.10", "source": "cmdb",
         "learned_at": "2026-06-01"},
        {"subject": "server-a", "attribute": "interpreter", "value": "Python 3.12",
         "source": "deploy-log", "learned_at": "2026-07-14", "valid_from": "2026-07-12"},
        {"confirm_alias": {"alias": "interpreter", "canonical": "python_version"}},
    ]
    query = {"type": "current", "subject": "server-a", "attribute": "python_version",
             "expect": {"value": "3.12"}}
    scenarios = {"sources": {"cmdb": 0.95, "deploy-log": 0.9}, "scenarios": [
        {"id": "A", "category": "matching", "name": "asked", "observations": steps,
         "queries": [query]},
        # Not asked: the new name shares nothing with the old one, so no confirmation is given.
        {"id": "B", "category": "matching", "name": "not asked", "observations": [
            steps[0], {**steps[1], "attribute": "runtime_build", "value": "3.12"},
            {"confirm_alias": {"alias": "runtime_build", "canonical": "python_version"}}],
         "queries": [query]},
    ]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(scenarios))
    ok = {(d["scenario"], d["system"]): d["ok"] for d in run(path)["details"]}
    assert ok[("A", "MemoryMesh")] and not ok[("B", "MemoryMesh")]
    assert not ok[("A", "Latest-write-wins")] and not ok[("A", "Append-only")]


class FakeClaude:
    """Stands in for the claude command; records the arguments and prompt it was given."""

    def __init__(self, reply: dict):
        self.reply, self.args, self.prompt = reply, None, None

    def __call__(self, args, prompt):
        self.args, self.prompt = args, prompt
        return json.dumps(self.reply)


def test_extract_facts_uses_structured_output():
    fact = ExtractedFact(
        subject="server-a", attribute="python_version", value="3.13", context="", valid_from="2026-11-24",
        valid_to=None, certainty=1.0, op="assert", kind="change", derived_from=None, multi_valued=False,
        quote="moved to 3.13", depends_on=[])
    fake = FakeClaude({"is_error": False, "structured_output": Extraction(facts=[fact]).model_dump()})
    facts = extract_facts("Ops: server-a moved to 3.13 last Tuesday.", "2026-12-01",
                          {"subjects": ["server-a"], "attributes": ["python_version"]}, runner=fake)
    assert facts[0]["value"] == "3.13" and facts[0]["depends_on"] == []
    assert fake.args[:2] == ["claude", "-p"]
    # No tools and no settings, so the user's hooks don't fire and nothing reaches their memory.
    assert fake.args[fake.args.index("--tools") + 1] == ""
    assert fake.args[fake.args.index("--setting-sources") + 1] == ""
    assert json.loads(fake.args[fake.args.index("--json-schema") + 1]) == Extraction.model_json_schema()
    assert "server-a" in fake.prompt


def test_extract_facts_reports_errors():
    with pytest.raises(ExtractionError):
        extract_facts("text", runner=FakeClaude({"is_error": True, "result": "not signed in"}))
    with pytest.raises(ExtractionError):
        extract_facts("text", runner=FakeClaude({"is_error": False, "stop_reason": "refusal"}))
    with pytest.raises(ExtractionError):
        extract_facts("text", runner=FakeClaude({"is_error": False, "structured_output": {"facts": [{}]}}))


def test_concurrent_reads_are_safe():
    # The MCP server may answer from several threads; they share one SQLite connection.
    from concurrent.futures import ThreadPoolExecutor

    from memorymesh.demo import load_demo
    m = MemoryMesh()
    load_demo(m)
    calls = [lambda: m.snapshot(), lambda: m.log(), lambda: m.timeline(), lambda: m.questions(),
             lambda: m.slot_versions("laptop", "python_version"), lambda: m.snapshot("2026-07-01")] * 25
    with ThreadPoolExecutor(12) as ex:
        results = list(ex.map(lambda f: f(), calls))
    assert len(results) == len(calls) and all(r is not None for r in results)
