"""Each claim records how it was obtained, and a new source's trust starts from that."""

import asyncio

import pytest
from mcp import Client

from memorymesh import MemoryMesh
from memorymesh.mcp_server import build_server


def claim(m, value, source, origin=None, **extra):
    item = {"subject": "shop-db", "attribute": "engine", "value": value, "source": source, **extra}
    if origin is not None:
        item["origin"] = origin
    return m.ingest(item)


def test_the_origin_is_kept_with_the_claims_source_and_in_the_log():
    m = MemoryMesh()
    r = claim(m, "postgres", "psql", "tool", learned_at="2026-06-01")
    assert r["belief"]["sources"][0]["origin"] == "tool"
    assert m.log()[0]["payload"]["origin"] == "tool"
    r = claim(m, "postgres", "user", "user", learned_at="2026-06-02")
    assert [s["origin"] for s in r["belief"]["sources"]] == ["tool", "user"]
    assert [s["origin"] for s in m.current("shop-db", "engine")["beliefs"][0]["sources"]] == ["tool", "user"]


def test_a_new_source_starts_at_a_trust_that_depends_on_the_origin():
    m = MemoryMesh()
    claim(m, "postgres", "psql", "tool", learned_at="2026-06-01")
    claim(m, "postgres", "user", "user", learned_at="2026-06-02")
    claim(m, "postgres", "claude", "inferred", learned_at="2026-06-03")
    claim(m, "postgres", "wiki", learned_at="2026-06-04")
    # Where each started; agreeing with each other has since moved them up a little.
    start = {s["name"]: s["anchor"] for s in m.sources()}
    assert start == {"psql": 0.7, "user": 0.7, "claude": 0.4, "wiki": 0.5}
    assert all(s["trust"] > s["anchor"] for s in m.sources())
    described = {s["name"]: s["description"] for s in m.sources()}
    assert described["claude"] == "auto-registered: its first claim was inferred by the agent"
    assert described["wiki"] == "auto-registered (default trust)"


def test_the_origin_is_only_a_starting_point():
    m = MemoryMesh()
    m.set_trust("claude", 0.9)
    claim(m, "postgres", "claude", "inferred", learned_at="2026-06-01")
    claim(m, "postgres", "psql", "inferred", learned_at="2026-06-02")
    claim(m, "postgres", "psql", "tool", learned_at="2026-06-03")  # already known: unchanged
    start = {s["name"]: (s["anchor"], s["anchored_by"]) for s in m.sources()}
    assert start == {"claude": (0.9, "set"), "psql": (0.4, "start")}


def test_a_value_read_from_tool_output_overrules_an_inference():
    m = MemoryMesh()
    claim(m, "mysql", "claude", "inferred", learned_at="2026-06-01")
    r = claim(m, "postgres", "psql", "tool", learned_at="2026-06-01T01:00:00")
    assert r["action"] == "replace" and "Correction" in r["reason"]
    assert m.current("shop-db", "engine")["value"] == "postgres"


def test_the_user_and_tool_output_disagreeing_opens_a_question():
    m = MemoryMesh()
    claim(m, "mysql", "user", "user", learned_at="2026-06-01")
    r = claim(m, "postgres", "psql", "tool", learned_at="2026-06-01T01:00:00")
    assert r["action"] == "dispute" and r["question_id"]


def test_a_value_read_from_a_file_was_read_from_tool_output(tmp_path):
    f = tmp_path / "compose.yml"
    f.write_text("image: postgres:16\n")
    m = MemoryMesh()
    r = claim(m, "postgres", "compose-file", from_file=str(f))
    assert r["belief"]["sources"][0]["origin"] == "tool"
    assert m.sources()[0]["trust"] == 0.7


def test_claims_without_an_origin_work_as_before():
    m = MemoryMesh()
    first = claim(m, "postgres", "wiki", learned_at="2026-06-01")
    assert "origin" not in first["belief"]["sources"][0]
    assert "origin" not in m.log()[0]["payload"]
    unknown = claim(m, "postgres", "docs", "unknown", learned_at="2026-06-02")
    assert "origin" not in unknown["belief"]["sources"][1]
    assert unknown["belief"]["confidence"] == 0.75  # two 0.5 sources, as before origins
    # An old claim and a new one with an origin combine as any two sources do.
    mixed = claim(m, "postgres", "psql", "tool", learned_at="2026-06-03")
    assert mixed["belief"]["confidence"] == 0.925


def test_an_unknown_origin_is_refused():
    with pytest.raises(ValueError, match="origin must be one of"):
        claim(MemoryMesh(), "postgres", "psql", "guessed")


def test_remember_over_mcp_takes_an_origin():
    memory = MemoryMesh()

    async def go(**args):
        async with Client(build_server(memory)) as client:
            return await client.call_tool("remember", {"subject": "shop-db", "attribute": "engine",
                                                       "value": "postgres", **args})
    result = asyncio.run(go(source="claude", origin="inferred"))
    assert not result.is_error
    assert result.structured_content["belief"]["sources"][0]["origin"] == "inferred"
    assert result.structured_content["belief"]["confidence"] == 0.4
    plain = asyncio.run(go(source="user"))  # the default, 'unknown', records none
    assert "origin" not in plain.structured_content["belief"]["sources"][1]

