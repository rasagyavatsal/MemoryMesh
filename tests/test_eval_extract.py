"""Eval regression, the demo's guard, and extraction with a fake Claude client (no network)."""

from types import SimpleNamespace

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


class FakeClient:
    """Stands in for anthropic.Anthropic(); records the request it was given."""

    def __init__(self, response):
        self.response, self.kwargs = response, None
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def test_extract_facts_uses_structured_output():
    parsed = Extraction(facts=[ExtractedFact(
        subject="server-a", attribute="python_version", value="3.13", context="", valid_from="2026-11-24",
        valid_to=None, certainty=1.0, op="assert", kind="change", derived_from=None, multi_valued=False,
        quote="moved to 3.13",
        depends_on=[])])
    fake = FakeClient(SimpleNamespace(stop_reason="end_turn", parsed_output=parsed))
    facts = extract_facts("Ops: server-a moved to 3.13 last Tuesday.", "2026-12-01",
                          {"subjects": ["server-a"], "attributes": ["python_version"]}, client=fake)
    assert facts[0]["value"] == "3.13" and facts[0]["depends_on"] == []
    assert fake.kwargs["model"] == "claude-opus-5-5"
    assert fake.kwargs["output_format"] is Extraction
    assert "server-a" in fake.kwargs["messages"][0]["content"]


def test_extract_facts_handles_refusal():
    fake = FakeClient(SimpleNamespace(stop_reason="refusal", parsed_output=None))
    with pytest.raises(ExtractionError):
        extract_facts("text", client=fake)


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
