"""Recall and describe_subject list the facts that depend on each fact they return."""

from memorymesh import MemoryMesh
from memorymesh.demo import load_demo


def tell(m, day, **fact):
    return m.ingest({"source": "cmdb", "learned_at": f"2026-07-{day:02d}", **fact})


TESTS = {"subject": "tests", "attribute": "pass_on_laptop", "value": "yes", "context": "",
         "project": "recipes-app"}


def test_recall_lists_a_stale_dependent_in_the_demo():
    m = MemoryMesh(":memory:")
    load_demo(m)
    [fact] = m.recall("laptop python", limit=1)
    assert (fact["subject"], fact["value"]) == ("laptop", "3.12.4")
    assert fact["dependents"] == [{**TESTS, "status": "stale"}]


def test_recall_at_a_past_moment_lists_dependents_as_they_were_then():
    m = MemoryMesh(":memory:")
    load_demo(m)
    [then] = m.recall("laptop python", at="2026-07-05", limit=1)
    assert then["value"] == "3.11"
    assert then["dependents"] == [{**TESTS, "status": "current"}]
    # The tests fact was stored on 3 June, so before then nothing depended on the version.
    [before] = m.recall("laptop python", at="2026-06-02", limit=1)
    assert "dependents" not in before


def test_a_dependent_that_is_a_result_of_its_own_is_not_repeated():
    m = MemoryMesh(":memory:")
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    tell(m, 2, subject="server-a", attribute="worker_runs", value="yes",
         depends_on=[{"subject": "server-a", "attribute": "python_version"}])
    results = m.recall("server-a python version worker runs")
    assert {r["attribute"] for r in results} == {"python_version", "worker_runs"}
    assert all("dependents" not in r for r in results)
    [alone] = m.recall("python version", limit=1)
    assert [d["attribute"] for d in alone["dependents"]] == ["worker_runs"]


def test_dependents_follow_the_context_of_the_value_found():
    m = MemoryMesh(":memory:")
    tell(m, 1, subject="shop-db", attribute="version", value="15", context="staging")
    tell(m, 1, subject="shop-db", attribute="version", value="14", context="prod")
    tell(m, 2, subject="migrations", attribute="apply_cleanly", value="yes", context="staging",
         depends_on=[{"subject": "shop-db", "attribute": "version", "context": "staging"}])
    [staging] = m.recall("shop-db version", context="staging", limit=1)
    assert [d["subject"] for d in staging["dependents"]] == ["migrations"]
    assert staging["dependents"][0]["context"] == "staging"
    [prod] = m.recall("shop-db version", context="prod", limit=1)
    assert "dependents" not in prod
    # With no context the value depends on context, so every context's dependents are listed.
    [either] = m.recall("shop-db version", limit=1)
    assert [d["subject"] for d in either["dependents"]] == ["migrations"]


def test_a_dependent_no_longer_in_force_is_left_out():
    m = MemoryMesh(":memory:")
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    tell(m, 2, subject="worker", attribute="compatible", value="yes",
         depends_on=[{"subject": "server-a", "attribute": "python_version"}])
    tell(m, 3, subject="worker", attribute="compatible", value="no", kind="change")
    [fact] = m.recall("server-a python", limit=1)
    assert "dependents" not in fact


def test_describe_subject_lists_dependents_from_other_subjects_only():
    m = MemoryMesh(":memory:")
    load_demo(m)
    facts = {f["attribute"]: f for f in m.subject("laptop")}
    assert facts["python_version"]["dependents"] == [{**TESTS, "status": "stale"}]
