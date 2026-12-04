"""Eval regression, the demo's guard, and extraction with a fake claude command (no network)."""

import json

import pytest

from memorymesh import MemoryMesh
from memorymesh.evaluation import run
from memorymesh.extract import Extraction, ExtractedFact, ExtractionError, extract_facts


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
