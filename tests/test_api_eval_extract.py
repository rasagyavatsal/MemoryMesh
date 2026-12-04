"""API smoke tests, eval regression, and extraction with a fake Claude client (no network)."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from memorymesh import MemoryMesh
from memorymesh.api import create_app
from memorymesh.evaluation import run
from memorymesh.extract import Extraction, ExtractedFact, ExtractionError, extract_facts

client = TestClient(create_app(":memory:", demo=True))


def test_api_end_to_end():
    assert client.post("/api/reset?demo=true").status_code == 200
    r = client.get("/api/current", params={"subject": "laptop", "attribute": "python_version"}).json()
    assert r["value"] == "3.12.4"
    r = client.get("/api/believed_at", params={"subject": "laptop", "attribute": "python_version",
                                                "at": "2026-07-01"}).json()
    assert r["value"] == "3.11"
    g = client.get("/api/graph").json()
    assert g["nodes"] and g["counts"]["disputed"] >= 1
    assert g["projects"] == ["client-api", "client-shop", "recipes-app"]
    qs = client.get("/api/questions", params={"status": "open", "project": "client-shop"}).json()
    assert len(qs) == 1 and qs[0]["project"] == "client-shop"
    later = next(o["belief_id"] for o in qs[0]["options"] if o["value"] == "2026-09-08")
    res = client.post(f"/api/questions/{qs[0]['id']}/resolve", json={"belief_id": later, "mode": "changed"})
    assert res.status_code == 200
    r = client.get("/api/current", params={"subject": "shop", "attribute": "launch_date",
                                           "project": "client-shop"}).json()
    assert r["value"] == "2026-09-08"
    hist = {h["value"]: h["status"] for h in r["history"]}
    assert hist["2026-09-01"] == "historical"
    ports = [client.get("/api/current", params={"subject": "api", "attribute": "port", "project": p}).json()["value"]
             for p in ("recipes-app", "client-api")]
    assert ports == ["8000", "3000"]


def test_api_ingest_and_validation():
    client.post("/api/reset?demo=false")
    r = client.post("/api/observations", json={"subject": "x", "attribute": "y", "value": "1", "source": "user"})
    assert r.status_code == 200 and r.json()["action"] == "add"
    bad = client.post("/api/observations", json={"subject": "x", "attribute": "y", "source": "user"})
    assert bad.status_code == 400


def test_api_marks_an_attribute_multi_valued():
    client.post("/api/reset?demo=false")
    for v in ("nginx", "redis"):
        client.post("/api/observations", json={"subject": "server-a", "attribute": "runs", "value": v})
    r = client.put("/api/attributes/runs", params={"multi_valued": True}).json()
    assert len(r["settled"]) == 2
    now = client.get("/api/current", params={"subject": "server-a", "attribute": "runs"}).json()
    assert now["status"] == "current" and sorted(now["values"]) == ["nginx", "redis"]


def test_reset_only_ever_wipes_the_demo(tmp_path):
    personal = TestClient(create_app(str(tmp_path / "memory.db")))
    personal.post("/api/observations", json={"subject": "laptop", "attribute": "os", "value": "macOS"})
    assert personal.get("/api/status").json()["mode"] == "personal"
    assert personal.post("/api/reset?demo=true").status_code == 403
    assert personal.get("/api/current", params={"subject": "laptop", "attribute": "os"}).json()["value"] == "macOS"

    # Pointing demo mode at a database with real facts neither loads the demo nor allows a reset.
    real = TestClient(create_app(str(tmp_path / "memory.db"), demo=True))
    assert real.get("/api/status").json()["can_reset"] is False
    assert real.post("/api/reset?demo=true").status_code == 403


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
    # The UI fires parallel requests; they share one SQLite connection.
    from concurrent.futures import ThreadPoolExecutor
    client.post("/api/reset?demo=true")
    urls = ["/api/graph", "/api/log", "/api/timeline", "/api/questions",
            "/api/slot?subject=laptop&attribute=python_version", "/api/graph?at=2026-07-01"] * 25
    with ThreadPoolExecutor(12) as ex:
        codes = list(ex.map(lambda u: client.get(u).status_code, urls))
    assert set(codes) == {200}
