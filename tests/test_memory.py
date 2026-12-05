"""Integration tests: the memory end to end against SQLite."""

import pytest

from memorymesh import MemoryMesh


@pytest.fixture
def m():
    mem = MemoryMesh()
    for name, trust in {"cmdb": 0.95, "deploy-log": 0.9, "runbook": 0.85, "standup": 0.7,
                        "slack": 0.5, "wiki": 0.3}.items():
        mem.set_trust(name, trust)
    return mem


def python_upgrade(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
              "source": "cmdb", "learned_at": "2026-06-01"})
    return m.ingest({"subject": "Server A", "attribute": "python", "value": "Python 3.12",
                     "source": "deploy-log", "learned_at": "2026-07-14", "valid_from": "2026-07-12"})


def test_problem_statement_example(m):
    r = python_upgrade(m)
    assert r["action"] == "replace"
    now = m.current("server-a", "python_version")
    assert now["value"] == "Python 3.12" and now["status"] == "current"
    assert m.as_of("server-a", "python_version", "2026-07-01")["value"] == "3.10"
    assert m.as_of("server-a", "python_version", "2026-07-01")["status"] == "historical"
    # Before the deploy log arrived, the agent believed 3.10 - even for 13 July.
    assert m.believed_at("server-a", "python_version", "2026-07-13")["value"] == "3.10"
    assert m.believed_at("server-a", "python_version", "2026-07-13", valid_at="2026-07-13")["value"] == "3.10"
    # Today we know 13 July was already 3.12.
    assert m.as_of("server-a", "python_version", "2026-07-13")["value"] == "Python 3.12"
    statuses = {h["value"]: h["status"] for h in now["history"]}
    assert statuses == {"3.10": "historical", "Python 3.12": "current"}


def test_beliefs_are_versioned_never_edited(m):
    python_upgrade(m)
    rows = m.store.rows_for_slot_all_versions("server-a", "python_version")
    b1 = [r for r in rows if r.belief_id == "b1"]
    assert [r.version for r in b1] == [1, 2]
    assert b1[0].status.value == "current" and b1[0].retired_at == "2026-07-14T00:00:00"
    assert b1[1].status.value == "historical" and b1[1].retired_at is None
    assert b1[0].value == b1[1].value  # version 1 kept its original content


def test_stale_cascade_and_revalidation(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10", "source": "cmdb",
              "learned_at": "2026-06-01"})
    m.ingest({"subject": "worker", "attribute": "compatible", "value": "yes", "source": "standup",
              "learned_at": "2026-06-02", "depends_on": [{"subject": "server-a", "attribute": "python_version"}]})
    m.ingest({"subject": "worker", "attribute": "release", "value": "verified", "source": "standup",
              "learned_at": "2026-06-03", "depends_on": [{"subject": "worker", "attribute": "compatible"}]})
    r = m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.12", "source": "deploy-log",
                  "learned_at": "2026-07-14", "valid_from": "2026-07-12"})
    assert len(r["stale"]) == 2
    assert m.current("worker", "compatible")["status"] == "stale"
    assert m.current("worker", "release")["status"] == "stale"
    m.ingest({"subject": "worker", "attribute": "compatible", "value": "yes", "source": "standup",
              "learned_at": "2026-07-15"})
    assert m.current("worker", "compatible")["status"] == "current"
    assert m.current("worker", "release")["status"] == "stale"  # still needs its own re-check


def test_dependency_cycle_does_not_loop(m):
    m.ingest({"subject": "a", "attribute": "x", "value": "1", "source": "cmdb", "learned_at": "2026-06-01",
              "depends_on": [{"subject": "b", "attribute": "y"}]})
    m.ingest({"subject": "b", "attribute": "y", "value": "1", "source": "cmdb", "learned_at": "2026-06-01",
              "depends_on": [{"subject": "a", "attribute": "x"}]})
    r = m.ingest({"subject": "b", "attribute": "y", "value": "2", "source": "cmdb", "learned_at": "2026-06-02",
                  "valid_from": "2026-06-02"})
    assert r["stale"] == ["b1"]


def test_dispute_question_and_user_resolution(m):
    m.ingest({"subject": "release", "attribute": "freeze", "value": "Friday", "source": "standup", "learned_at": "2026-07-20"})
    r = m.ingest({"subject": "release", "attribute": "freeze", "value": "Thursday", "source": "slack", "learned_at": "2026-07-21"})
    assert r["action"] == "dispute" and r["question_id"]
    ans = m.current("release", "freeze")
    assert ans["status"] == "disputed" and ans["value"] is None and ans["question"]
    q = m.questions("open")[0]
    thursday = next(o["belief_id"] for o in q["options"] if o["value"] == "Thursday")
    m.resolve_question(q["id"], thursday, mode="correct", at="2026-07-22")
    assert m.current("release", "freeze")["value"] == "Thursday"
    assert m.questions("open") == []
    # The user's answer counts in each source's record, against the trust they were set
    # at (worth 16 outcomes): the right one gains, the wrong one loses.
    trust = {s["name"]: s["trust"] for s in m.sources()}
    assert trust["slack"] == pytest.approx((16 * 0.5 + 1) / 17, abs=1e-4)
    assert trust["standup"] == pytest.approx(16 * 0.7 / 17, abs=1e-4)


def test_context_aware_retrieval(m):
    m.ingest({"subject": "db", "attribute": "region", "value": "us-east-1", "context": "prod", "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "db", "attribute": "region", "value": "eu-west-1", "context": "staging", "source": "cmdb", "learned_at": "2026-06-02"})
    assert m.current("db", "region", "prod")["value"] == "us-east-1"
    assert m.current("db", "region")["status"] == "context_dependent"
    m.ingest({"subject": "svc", "attribute": "log_level", "value": "info", "source": "runbook", "learned_at": "2026-06-03"})
    fallback = m.current("svc", "log_level", "prod")
    assert fallback["value"] == "info" and "global" in fallback["note"]


def test_recall_finds_slot_by_keywords(m):
    python_upgrade(m)
    res = m.recall("what python does server a run?")
    assert res and res[0]["attribute"] == "python_version"
    past = m.recall("server a python", at="2026-07-01")
    assert past[0]["value"] == "3.10"


def scheduled_upgrade(m, year):
    m.ingest({"subject": "payments-db", "attribute": "postgres_version", "value": "15",
              "source": "cmdb", "learned_at": f"{year}-07-01"})
    m.ingest({"subject": "payments-db", "attribute": "postgres_version", "value": "16",
              "source": "deploy-log", "learned_at": f"{year}-07-02", "valid_from": f"{year}-08-01"})


def test_scheduled_change_waits_for_its_date(m):
    scheduled_upgrade(m, 2026)
    before = m.believed_at("payments-db", "postgres_version", "2026-07-03")
    assert before["value"] == "15" and before["status"] == "current"
    assert [s["value"] for s in before["scheduled"]] == ["16"]
    assert before["scheduled"][0]["valid_from"].startswith("2026-08-01")
    assert "Scheduled to change to '16' on 2026-08-01 (deploy-log)" in before["note"]
    after = m.believed_at("payments-db", "postgres_version", "2026-08-02")
    assert after["value"] == "16" and after["scheduled"] == []
    assert m.as_of("payments-db", "postgres_version", "2026-07-15")["value"] == "15"


def test_current_mentions_upcoming_change(m):
    # Dated ahead of the wall clock, so "now" is the memory's clock: before the change.
    scheduled_upgrade(m, 2099)
    now = m.current("payments-db", "postgres_version")
    assert now["value"] == "15" and now["status"] == "current"
    assert [s["value"] for s in now["scheduled"]] == ["16"]


@pytest.mark.parametrize("learned_at, starts", [
    ("2026-12-02T15:58:00", "2026-12-02T15:58:00"),   # told the same day: in force by then
    ("2026-12-05T10:00:00", "2026-12-02T23:59:59"),   # told later: in force by the end of that day
])
def test_bare_date_on_same_day_as_undated_value_is_a_change(m, learned_at, starts):
    m.ingest({"subject": "moldgpt", "attribute": "location", "value": "mac", "source": "slack",
              "learned_at": "2026-12-02T09:00:00"})
    r = m.ingest({"subject": "moldgpt", "attribute": "location", "value": "pavilion", "source": "slack",
                  "learned_at": learned_at, "valid_from": "2026-12-02"})
    assert r["action"] == "replace"
    now = m.current("moldgpt", "location")
    assert now["value"] == "pavilion"
    assert now["beliefs"][0]["valid_from"] == starts
    assert m.as_of("moldgpt", "location", "2026-12-02T10:00:00")["value"] == "mac"


def test_bare_date_on_an_earlier_day_is_still_history(m):
    m.ingest({"subject": "moldgpt", "attribute": "location", "value": "mac", "source": "slack",
              "learned_at": "2026-12-02T09:00:00"})
    r = m.ingest({"subject": "moldgpt", "attribute": "location", "value": "laptop", "source": "slack",
                  "learned_at": "2026-12-02T10:00:00", "valid_from": "2026-11-20"})
    assert r["action"] == "historical"
    assert m.current("moldgpt", "location")["value"] == "mac"


def test_alias_moves_facts_stored_under_the_old_name(m):
    m.ingest({"subject": "my-house", "attribute": "location", "value": "~/code/my-house",
              "context": "pavilion", "source": "slack", "learned_at": "2026-12-02"})
    m.ingest({"subject": "house-3d-map", "attribute": "github_repo", "value": "me/house-3d-map",
              "source": "slack", "learned_at": "2026-12-03"})
    r = m.add_alias("subject", "my-house", "house-3d-map")
    assert len(r["moved"]) == 1 and r["disputed"] == []
    for name in ("my-house", "house-3d-map"):
        here = m.current(name, "location", context="pavilion")
        assert here["value"] == "~/code/my-house" and here["status"] == "current"
    assert m.current("house-3d-map", "github_repo")["value"] == "me/house-3d-map"
    # Before the alias existed, the memory did not know the two names were one thing.
    assert m.believed_at("house-3d-map", "location", "2026-12-02T12:00:00", context="pavilion")["value"] is None


def test_alias_merging_different_values_opens_a_question(m):
    m.ingest({"subject": "srv-a", "attribute": "os", "value": "debian", "source": "slack",
              "learned_at": "2026-12-01"})
    m.ingest({"subject": "server-a", "attribute": "os", "value": "ubuntu", "source": "slack",
              "learned_at": "2026-12-02"})
    r = m.add_alias("subject", "srv-a", "server-a")
    assert len(r["disputed"]) == 2
    now = m.current("server-a", "os")
    assert now["status"] == "disputed" and sorted(now["values"]) == ["debian", "ubuntu"]
    assert any(q["subject_norm"] == "server-a" for q in m.store.list_questions("open"))


def test_alias_merge_applies_a_dated_change(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
              "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "server-a", "attribute": "interpreter", "value": "Python 3.12",
              "source": "deploy-log", "learned_at": "2026-06-05", "valid_from": "2026-06-04"})
    r = m.add_alias("attribute", "interpreter", "python_version")
    assert [d["action"] for d in r["decisions"]] == ["replace"] and r["disputed"] == []
    now = m.current("server-a", "python_version")
    assert now["value"] == "Python 3.12" and now["status"] == "current"
    assert m.as_of("server-a", "python_version", "2026-06-02")["value"] == "3.10"
    # The merge is recorded when it happens, so the past belief is unchanged.
    assert m.believed_at("server-a", "python_version", "2026-06-10")["value"] == "3.10"


def test_alias_merge_lets_a_much_more_trusted_source_correct(m):
    m.ingest({"subject": "payments-db", "attribute": "listen_port", "value": "5433",
              "source": "wiki", "learned_at": "2026-06-01"})
    m.ingest({"subject": "payments-db", "attribute": "port", "value": "5432",
              "source": "cmdb", "learned_at": "2026-06-02"})
    r = m.add_alias("attribute", "listen_port", "port")
    assert [d["action"] for d in r["decisions"]] == ["replace"]
    assert m.current("payments-db", "port")["value"] == "5432"
    wiki = m.store.active_row(r["moved"][0])
    assert wiki.status.value == "rejected"


def test_alias_merge_folds_agreeing_facts_into_one_belief(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.12",
              "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "server-a", "attribute": "interpreter", "value": "Python 3.12.4",
              "source": "deploy-log", "learned_at": "2026-06-02"})
    r = m.add_alias("attribute", "interpreter", "python_version")
    assert [d["action"] for d in r["decisions"]] == ["modify"]
    now = m.current("server-a", "python_version")
    assert now["value"] == "Python 3.12.4" and len(now["beliefs"]) == 1
    assert {s["source"] for s in now["beliefs"][0]["sources"]} == {"cmdb", "deploy-log"}
    assert m.store.active_row(r["moved"][0]) is None


def test_new_attribute_lists_similar_ones_the_subject_already_has(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
              "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "release", "attribute": "deploy_freeze_day", "value": "friday",
              "source": "runbook", "learned_at": "2026-06-01"})
    # The value names the existing attribute: "Python 3.12" for python_version.
    r = m.ingest({"subject": "server-a", "attribute": "interpreter", "value": "Python 3.12",
                  "source": "deploy-log", "learned_at": "2026-07-14"})
    assert r["action"] == "add"
    assert r["similar_attributes"] == [{"attribute": "python_version", "values": ["3.10"]}]
    # The names share a meaningful word.
    r = m.ingest({"subject": "release", "attribute": "freeze_weekday", "value": "thursday",
                  "source": "slack", "learned_at": "2026-07-15"})
    assert [s["attribute"] for s in r["similar_attributes"]] == ["deploy_freeze_day"]


def test_no_similar_attributes_for_known_or_unrelated_names(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
              "source": "cmdb", "learned_at": "2026-06-01"})
    unrelated = m.ingest({"subject": "server-a", "attribute": "os", "value": "Ubuntu 24.04",
                          "source": "cmdb", "learned_at": "2026-06-02"})
    known = m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
                      "source": "slack", "learned_at": "2026-06-03"})
    for r in (unrelated, known):
        assert "similar_attributes" not in r


def test_new_attribute_lists_names_other_subjects_use_for_it(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.10",
              "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "server-a", "attribute": "disk_type", "value": "ssd",
              "source": "cmdb", "learned_at": "2026-06-01"})
    r = m.ingest({"subject": "server-b", "attribute": "interpreter", "value": "Python 3.12",
                  "source": "slack", "learned_at": "2026-06-04"})
    assert r["similar_attributes"] == [{"attribute": "python_version", "values": ["3.10"],
                                        "subjects": ["server-a"]}]
    # Names sharing a word but holding another kind of value are something else.
    for i, (attribute, value) in enumerate((("disk_size", "512GB"), ("python_path", "/usr/bin/python3"))):
        r = m.ingest({"subject": "server-b", "attribute": attribute, "value": value,
                      "source": "slack", "learned_at": f"2026-06-0{5 + i}"})
        assert "similar_attributes" not in r
    # A name some subject in reach already uses is established, so it isn't questioned again.
    r = m.ingest({"subject": "server-c", "attribute": "interpreter", "value": "Python 3.11",
                  "source": "slack", "learned_at": "2026-06-08"})
    assert "similar_attributes" not in r


def test_names_alike_only_in_a_generic_word_are_not_similar(m):
    # The terminal hook stores many "<tool>_version" facts about one machine.
    for i, tool in enumerate(("go", "pip", "git")):
        m.ingest({"subject": "laptop", "attribute": f"{tool}_version", "value": "1.2",
                  "source": "cmdb", "learned_at": f"2026-06-0{i + 1}"})
    node = m.ingest({"subject": "laptop", "attribute": "node_version", "value": "22.1",
                     "source": "cmdb", "learned_at": "2026-06-05"})
    assert "similar_attributes" not in node
    typo = m.ingest({"subject": "laptop", "attribute": "pipp_version", "value": "24.0",
                     "source": "cmdb", "learned_at": "2026-06-06"})
    assert [s["attribute"] for s in typo["similar_attributes"]] == ["pip_version"]


def test_transaction_time_must_move_forward(m):
    m.ingest({"subject": "a", "attribute": "x", "value": "1", "source": "cmdb", "learned_at": "2026-06-05"})
    with pytest.raises(ValueError):
        m.ingest({"subject": "a", "attribute": "x", "value": "2", "source": "cmdb", "learned_at": "2026-06-01"})


def test_unknown_source_gets_default_trust(m):
    m.ingest({"subject": "a", "attribute": "x", "value": "1", "source": "mystery", "learned_at": "2026-06-05"})
    assert {s["name"]: s["trust"] for s in m.sources()}["mystery"] == 0.5


def test_snapshot_replays_graph(m):
    python_upgrade(m)
    before = m.snapshot("2026-07-01")
    after = m.snapshot()
    assert {n["status"] for n in before["nodes"] if n["type"] == "belief"} == {"current"}
    assert any(e["kind"] == "supersedes" for e in after["edges"])
    assert not any(e["kind"] == "supersedes" for e in before["edges"])


def test_persists_to_disk(tmp_path):
    db = str(tmp_path / "mm.db")
    m1 = MemoryMesh(db)
    m1.ingest({"subject": "a", "attribute": "x", "value": "1", "source": "cmdb", "learned_at": "2026-06-05"})
    m1.store.conn.close()
    assert MemoryMesh(db).current("a", "x")["value"] == "1"


def test_demo_loads_and_tells_its_story():
    from memorymesh.demo import load_demo
    m = MemoryMesh()
    actions = {r["action"] for r in load_demo(m)}
    assert {"add", "reinforce", "replace", "modify", "coexist", "historical", "reject", "dispute",
            "retract"} <= actions
    assert m.current("tests", "pass_on_laptop", project="recipes-app")["status"] == "stale"


def test_multi_valued_attribute_keeps_several_values(m):
    first = m.ingest({"subject": "server-a", "attribute": "runs", "value": "nginx",
                      "source": "standup", "learned_at": "2026-06-01", "multi_valued": True})
    assert first["action"] == "add"
    r = m.ingest({"subject": "server-a", "attribute": "runs", "value": "redis",
                  "source": "slack", "learned_at": "2026-06-02"})
    assert r["action"] == "add" and "several values" in r["reason"]
    now = m.current("server-a", "runs")
    assert now["status"] == "current" and now["multi_valued"] is True
    assert sorted(now["values"]) == ["nginx", "redis"]
    # Retracting one value leaves the other.
    m.retract("server-a", "runs", "redis", "slack", "2026-06-03")
    assert m.current("server-a", "runs")["values"] == ["nginx"]


def test_an_attribute_can_have_its_own_freshness_window(m):
    m.ingest({"subject": "laptop", "attribute": "node_version", "value": "20.11",
              "source": "slack", "learned_at": "2026-06-01"})
    m.ingest({"subject": "laptop", "attribute": "region", "value": "eu-west-1",
              "source": "slack", "learned_at": "2026-06-01"})
    out = m.set_freshness("Node version", 3)
    assert out == {"attribute": "node_version", "freshness_days": 3.0, "default": False}
    assert m.freshness_windows() == {"default": 14, "attributes": {"node_version": 3.0}}
    # Seven days on, an undated claim from a much more trusted source: past node_version's
    # 3-day window it is a change, so the old value stays as history...
    node = m.ingest({"subject": "laptop", "attribute": "node_version", "value": "22.3",
                     "source": "deploy-log", "learned_at": "2026-06-08"})
    assert node["action"] == "replace" and "3-day freshness window" in node["reason"]
    assert m.as_of("laptop", "node_version", "2026-06-03")["value"] == "20.11"
    # ...while region keeps the default 14 days, so the same claim corrects it.
    region = m.ingest({"subject": "laptop", "attribute": "region", "value": "us-east-1",
                       "source": "deploy-log", "learned_at": "2026-06-08"})
    assert region["action"] == "replace"
    assert m.as_of("laptop", "region", "2026-06-03")["value"] == "us-east-1"
    # None returns the attribute to the default.
    assert m.set_freshness("node_version", None)["freshness_days"] == 14
    assert m.freshness_windows()["attributes"] == {}
    with pytest.raises(ValueError):
        m.set_freshness("node_version", 0)


def test_a_freshness_window_still_lets_the_first_claim_declare_multi_valued(m):
    m.set_freshness("runs", 30)
    m.ingest({"subject": "server-a", "attribute": "runs", "value": "nginx",
              "source": "standup", "learned_at": "2026-06-01", "multi_valued": True})
    assert m.current("server-a", "runs")["multi_valued"] is True
    assert m.freshness_windows()["attributes"] == {"runs": 30.0}


def test_a_database_from_before_freshness_windows_opens(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE attributes (attribute_norm TEXT PRIMARY KEY, "
                 "multi_valued INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO attributes VALUES ('runs', 1)")
    conn.commit()
    conn.close()
    mem = MemoryMesh(str(db))
    assert mem.store.is_multi_valued("runs")
    mem.set_freshness("runs", 7)
    assert mem.freshness_windows()["attributes"] == {"runs": 7.0}


def test_marking_an_attribute_multi_valued_settles_its_disputes(m):
    m.ingest({"subject": "server-a", "attribute": "runs", "value": "nginx",
              "source": "standup", "learned_at": "2026-06-01"})
    m.ingest({"subject": "server-a", "attribute": "runs", "value": "redis",
              "source": "standup", "learned_at": "2026-06-02"})
    assert m.current("server-a", "runs")["status"] == "disputed"
    late = m.ingest({"subject": "server-a", "attribute": "runs", "value": "cron",
                     "source": "standup", "learned_at": "2026-06-03", "multi_valued": True})
    assert "set_multi_valued" in late["note"]

    out = m.set_multi_valued("runs")
    assert len(out["settled"]) == 3 and len(out["closed_questions"]) == 1
    now = m.current("server-a", "runs")
    assert now["status"] == "current" and sorted(now["values"]) == ["cron", "nginx", "redis"]
    assert m.questions("open") == []


def rate_limit_dispute(m, *extra):
    for name in ("api-docs", "gateway-team", "sales", *extra):
        m.set_trust(name, 0.7)
    m.ingest({"subject": "gateway", "attribute": "rate_limit", "value": "1000",
              "source": "api-docs", "learned_at": "2026-03-01"})
    r = m.ingest({"subject": "gateway", "attribute": "rate_limit", "value": "500",
                  "source": "gateway-team", "learned_at": "2026-03-04"})
    assert r["action"] == "dispute"


def test_retracting_one_side_of_a_dispute_makes_the_other_current(m):
    rate_limit_dispute(m)
    r = m.retract("gateway", "rate_limit", "500", "gateway-team", "2026-03-06")
    assert r["action"] == "retract" and "current again" in r["reason"]
    now = m.current("gateway", "rate_limit")
    assert now["value"] == "1000" and now["status"] == "current" and now["question"] is None
    assert m.questions("open") == []
    [q] = m.questions("resolved")
    assert "retraction" in q["resolution"]
    # What was believed in between is kept: a dispute between both values.
    then = m.believed_at("gateway", "rate_limit", "2026-03-05")
    assert then["status"] == "disputed" and sorted(then["values"]) == ["1000", "500"]
    [b1] = [h["belief_id"] for h in now["history"] if h["value"] == "1000"]
    assert [v.status.value for v in m.store.versions(b1)] == ["current", "disputed", "current"]


def test_a_retraction_that_leaves_two_disputed_values_keeps_asking(m):
    rate_limit_dispute(m)
    m.ingest({"subject": "gateway", "attribute": "rate_limit", "value": "750",
              "source": "sales", "learned_at": "2026-03-05"})
    m.retract("gateway", "rate_limit", "500", "gateway-team", "2026-03-06")
    now = m.current("gateway", "rate_limit")
    assert now["status"] == "disputed" and sorted(now["values"]) == ["1000", "750"]
    [q] = m.questions("open")
    assert sorted(o["value"] for o in q["options"]) == ["1000", "750"]
    assert "'500'" not in q["question"]
    # Retracting a second side then settles it on the last one.
    m.retract("gateway", "rate_limit", "750", "sales", "2026-03-07")
    assert m.current("gateway", "rate_limit")["value"] == "1000"
    assert m.questions("open") == []


def test_retracting_a_value_another_source_still_backs_keeps_it(m):
    m.ingest({"subject": "laptop", "attribute": "shell", "value": "zsh", "source": "cmdb",
              "learned_at": "2026-06-01"})
    m.ingest({"subject": "laptop", "attribute": "shell", "value": "zsh", "source": "slack",
              "learned_at": "2026-06-02"})
    before = m.current("laptop", "shell")["confidence"]
    r = m.retract("laptop", "shell", "zsh", "slack", "2026-06-03")
    assert r["action"] == "retract" and "still backed by cmdb" in r["reason"]
    now = m.current("laptop", "shell")
    assert now["value"] == "zsh" and now["status"] == "current"
    assert now["confidence"] == pytest.approx(0.95) and now["confidence"] < before
    assert [s["source"] for s in now["beliefs"][0]["sources"]] == ["cmdb"]
    # The earlier version, with both sources, is still on record.
    then = m.believed_at("laptop", "shell", "2026-06-02")
    assert [s["source"] for s in then["beliefs"][0]["sources"]] == ["cmdb", "slack"]
    # Once its last source withdraws too, the value is gone.
    m.retract("laptop", "shell", "zsh", "cmdb", "2026-06-04")
    assert m.current("laptop", "shell")["value"] is None


def test_a_disputed_value_one_backer_retracts_stays_disputed(m):
    rate_limit_dispute(m, "docs-team")
    m.ingest({"subject": "gateway", "attribute": "rate_limit", "value": "1000",
              "source": "docs-team", "learned_at": "2026-03-05"})
    m.retract("gateway", "rate_limit", "1000", "docs-team", "2026-03-06")
    now = m.current("gateway", "rate_limit")
    assert now["status"] == "disputed" and sorted(now["values"]) == ["1000", "500"]
    assert len(m.questions("open")) == 1
