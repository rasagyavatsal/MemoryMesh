"""Learned trust: each source's trust moves with its track record, from an anchor a person controls."""

import asyncio
import sqlite3

import pytest
from mcp import Client

from memorymesh import MemoryMesh, review
from memorymesh.mcp_server import build_server
from memorymesh.store import Store
from memorymesh.trust import DRIFT_NOTICE, SET_WEIGHT, START_WEIGHT, learned


def fact(m, subject, value, source, at, attribute="port", **kw):
    return m.ingest({"subject": subject, "attribute": attribute, "value": value,
                     "source": source, "learned_at": at, **kw})


def answer(m, value, mode="correct", at=None):
    """The user answers the open question by choosing ``value``."""
    q = m.questions("open")[0]
    chosen = next(o["belief_id"] for o in q["options"] if o["value"] == value)
    return m.resolve_question(q["id"], chosen, mode, at)


def trust(m, name):
    return next(s for s in m.sources() if s["name"] == name)


def wrong_three_times(m, wrong="wiki", right="chat"):
    """``wrong`` and ``right`` disagree about three services; the user sides with ``right``."""
    for i, day in enumerate(("01", "02", "03")):
        fact(m, f"svc-{i}", "80", wrong, f"2026-06-{day}T00:00:00", origin="tool")
        r = fact(m, f"svc-{i}", "81", right, f"2026-06-{day}T01:00:00", origin="tool")
        assert r["action"] == "dispute"
        answer(m, "81", at=f"2026-06-{day}T02:00:00")


def test_learned_trust_is_a_beta_estimate_from_the_anchor():
    assert learned(0.7, START_WEIGHT, 0, 0) == 0.7
    assert learned(0.7, START_WEIGHT, 0, 1) == pytest.approx(5.6 / 9, abs=1e-4)
    assert learned(0.5, SET_WEIGHT, 1, 0) == pytest.approx(9 / 17, abs=1e-4)
    # However long the record, trust stays inside [0, 1] and never jumps on one outcome.
    assert 0 < learned(0.9, START_WEIGHT, 0, 1000) < learned(0.9, START_WEIGHT, 0, 1) < 0.9


def test_a_source_the_user_keeps_turning_down_stops_winning():
    m = MemoryMesh()
    wrong_three_times(m)
    assert trust(m, "wiki")["trust"] < 0.55 < 0.75 < trust(m, "chat")["trust"]
    # The fourth time they disagree, chat is believed without asking...
    fact(m, "svc-3", "80", "wiki", "2026-06-04T00:00:00", origin="tool")
    r = fact(m, "svc-3", "81", "chat", "2026-06-04T01:00:00", origin="tool")
    assert r["action"] == "replace" and "Correction" in r["reason"]
    assert m.current("svc-3", "port")["value"] == "81"
    # ...and the other way round, wiki's claim is turned away.
    fact(m, "svc-4", "81", "chat", "2026-06-05T00:00:00", origin="tool")
    assert fact(m, "svc-4", "80", "wiki", "2026-06-05T01:00:00", origin="tool")["action"] == "reject"


def test_without_learning_the_same_sources_keep_asking():
    m = MemoryMesh(learn_trust=False)
    wrong_three_times(m)
    assert trust(m, "wiki")["trust"] == trust(m, "chat")["trust"] == 0.7
    fact(m, "svc-3", "80", "wiki", "2026-06-04T00:00:00", origin="tool")
    assert fact(m, "svc-3", "81", "chat", "2026-06-04T01:00:00", origin="tool")["action"] == "dispute"


def test_every_change_to_trust_is_recorded_with_why():
    m = MemoryMesh()
    wrong_three_times(m)
    wiki = m.source("wiki")
    assert [e["event"] for e in wiki["history"]] == ["start", "answer_lost", "answer_lost", "answer_lost"]
    first = wiki["history"][1]
    assert (first["trust_before"], first["trust_after"]) == (0.7, learned(0.7, START_WEIGHT, 0, 1))
    assert "question #1" in first["reason"] and first["belief_id"]
    assert wiki["record"] == {"answer_lost": 3}
    assert wiki["drift"] <= -DRIFT_NOTICE
    assert "fallen from 0.70, where it started" in wiki["drifted"]
    assert "turned down by the user 3 times" in wiki["drifted"]
    # chat moved too, but not far enough to point out.
    assert 0 < m.source("chat")["drift"] < DRIFT_NOTICE and "drifted" not in m.source("chat")
    with pytest.raises(ValueError):
        m.source("nobody")


def test_a_trust_the_user_set_is_the_anchor_and_moves_half_as_fast():
    m = MemoryMesh()
    m.set_trust("wiki", 0.7)
    wrong_three_times(m)
    wiki = trust(m, "wiki")
    assert (wiki["anchor"], wiki["anchored_by"]) == (0.7, "set")
    assert wiki["trust"] == learned(0.7, SET_WEIGHT, 0, 3) > learned(0.7, START_WEIGHT, 0, 3)
    # Setting it again puts it exactly there, and the record starts over.
    m.set_trust("wiki", 0.6)
    wiki = trust(m, "wiki")
    assert (wiki["trust"], wiki["anchor"], wiki["record"], wiki["drift"]) == (0.6, 0.6, {}, 0)
    assert m.source("wiki")["history"][-1]["event"] == "set"


def test_learning_never_rewrites_past_decisions():
    m = MemoryMesh()
    first = fact(m, "web", "80", "wiki", "2026-05-31", origin="tool")
    before = m.believed_at("web", "port", "2026-05-31T12:00:00")
    wrong_three_times(m)
    old = m.belief(first["belief_id"])["versions"]
    assert len(old) == 1 and old[0]["sources"][0]["trust"] == 0.7 and old[0]["confidence"] == 0.7
    assert m.believed_at("web", "port", "2026-05-31T12:00:00") == before


def test_a_person_answering_changed_holds_nothing_against_the_old_value():
    m = MemoryMesh()
    fact(m, "svc", "80", "wiki", "2026-06-01T00:00:00", origin="tool")
    fact(m, "svc", "81", "chat", "2026-06-01T01:00:00", origin="tool")
    answer(m, "81", mode="changed", at="2026-06-01T02:00:00")
    assert trust(m, "wiki")["trust"] == 0.7 and trust(m, "wiki")["record"] == {}
    assert trust(m, "chat")["record"] == {"answer_won": 1}


def test_independent_agreement_counts_a_little_and_once_per_claim():
    m = MemoryMesh()
    fact(m, "svc", "80", "wiki", "2026-06-01", origin="tool")
    fact(m, "svc", "80", "chat", "2026-06-02", origin="tool")
    fact(m, "svc", "80", "docs", "2026-06-03", origin="tool")
    fact(m, "svc", "80", "wiki", "2026-06-04", origin="tool")  # its own claim again: nothing
    assert trust(m, "wiki")["record"] == {"confirmed": 1}
    assert trust(m, "wiki")["trust"] == learned(0.7, START_WEIGHT, 0.25, 0)
    assert trust(m, "docs")["record"] == {"confirmed": 1}


def test_copies_never_count():
    m = MemoryMesh()
    quote = "the api listens on port 80 in every environment"
    fact(m, "svc", "80", "wiki", "2026-06-01", quote=quote)
    fact(m, "svc", "80", "mirror", "2026-06-02", quote=quote)          # the same quote
    fact(m, "svc", "80", "digest", "2026-06-03", derived_from="wiki")  # says it copied
    assert all(s["record"] == {} for s in m.sources())
    # A copied claim that is turned away isn't held against the copier either.
    m.set_trust("cmdb", 0.95)
    fact(m, "api", "443", "cmdb", "2026-06-04")
    assert fact(m, "api", "8443", "digest", "2026-06-05", derived_from="old wiki")["action"] == "reject"
    assert trust(m, "digest")["record"] == {}


def test_corrected_rejected_and_retracted_claims_count_against_their_source():
    m = MemoryMesh()
    m.set_trust("cmdb", 0.95)
    m.set_trust("slack", 0.5)
    fact(m, "a", "80", "slack", "2026-06-01")
    fact(m, "a", "81", "cmdb", "2026-06-02", kind="correction")        # corrected
    fact(m, "b", "81", "cmdb", "2026-06-03")
    fact(m, "b", "80", "slack", "2026-06-04")                          # rejected
    fact(m, "c", "80", "slack", "2026-06-05")
    m.retract("c", "port", "80", "slack", "2026-06-06")                # retracted
    assert trust(m, "slack")["record"] == {"corrected": 1, "rejected": 1, "retracted": 1}
    assert trust(m, "slack")["trust"] == learned(0.5, SET_WEIGHT, 0, 1.0)
    assert trust(m, "cmdb")["record"] == {}


def on_trust(reply):
    """A person who answers ``reply`` about a source's trust and skips everything else."""
    return lambda prompt: reply if prompt.startswith("[k]eep") else ""


def test_trust_drift_comes_up_in_the_review_and_can_be_kept_reset_or_left():
    m = MemoryMesh()
    wrong_three_times(m)
    item = next(i for i in m.review()["trust"] if i["name"] == "wiki")
    assert item["key"].startswith("trust:wiki:")
    said = []
    out = review.run(m, ask=on_trust("r"), say=said.append)
    assert out["answered"] == 1 and "wiki: Trust has fallen" in "\n".join(said)
    assert trust(m, "wiki")["trust"] == 0.7 and m.review()["trust"] == []

    m2 = MemoryMesh()
    wrong_three_times(m2)
    review.run(m2, ask=on_trust("l"), say=lambda s: None)
    assert m2.review()["trust"] == [] and trust(m2, "wiki")["trust"] < 0.55  # left learning

    m3 = MemoryMesh()
    wrong_three_times(m3)
    learned_value = trust(m3, "wiki")["trust"]
    review.run(m3, ask=on_trust("k"), say=lambda s: None)
    assert (trust(m3, "wiki")["anchor"], trust(m3, "wiki")["anchored_by"]) == (learned_value, "set")


def test_list_sources_over_mcp_shows_drift_and_history():
    m = MemoryMesh()
    wrong_three_times(m)

    async def go():
        async with Client(build_server(m)) as client:
            every = await client.call_tool("list_sources", {})
            one = await client.call_tool("list_sources", {"source": "wiki"})
            declined = await client.call_tool("decline_suggestion",
                                              {"key": m.review()["trust"][0]["key"]})
            return every, one, declined
    every, one, declined = asyncio.run(go())
    wiki = next(s for s in every.structured_content["sources"] if s["name"] == "wiki")
    assert wiki["drifted"] and wiki["anchor"] == 0.7
    assert len(one.structured_content["source"]["history"]) == 4
    assert not declined.is_error and m.review()["trust"] == []


def test_a_memory_from_before_learning_keeps_its_trust_as_the_anchor(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE sources (name TEXT PRIMARY KEY, trust REAL NOT NULL, "
                "description TEXT NOT NULL DEFAULT '')")
    old.executemany("INSERT INTO sources VALUES (?, ?, ?)",
                    [("cmdb", 0.9, ""), ("psql", 0.75, "auto-registered: its first claim was read")])
    old.commit()
    old.close()
    rows = {r["name"]: dict(r) for r in Store(str(path)).list_sources()}
    assert (rows["cmdb"]["anchor"], rows["cmdb"]["anchored_by"]) == (0.9, "set")
    assert (rows["psql"]["anchor"], rows["psql"]["anchored_by"]) == (0.75, "start")
    assert rows["psql"]["trust"] == 0.75


def test_the_learned_trust_eval_shows_what_learning_adds():
    from pathlib import Path

    from memorymesh.evaluation import LEARNED_TRUST_SYSTEMS, run
    res = run(Path(__file__).resolve().parent.parent / "eval" / "learned_trust.json", LEARNED_TRUST_SYSTEMS)
    assert res["totals"]["MemoryMesh"]["accuracy"] == 1.0
    assert res["totals"]["MemoryMesh (fixed)"]["correct"] < res["totals"]["MemoryMesh"]["correct"]
