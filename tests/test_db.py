"""Tests for the agent-first bitemporal memory graph store (memorymesh.db)."""

from __future__ import annotations

import pytest

from memorymesh.db import MemoryDB
from memorymesh.sensitive import SecretRefused


def test_bitemporal_replace_and_late_news():
    db = MemoryDB(":memory:")
    r1 = db.apply_op({
        "action": "add", "subject": "shop-db", "attribute": "primary_region",
        "value": "eu-west-1", "project": "client-shop", "source": "contract",
        "confidence": 0.9, "learned_at": "2026-06-01", "valid_from": "2026-06-01",
    })
    assert r1["action"] == "add"
    m1 = r1["memory_id"]

    r2 = db.apply_op({
        "action": "replace", "target_id": m1, "value": "eu-central-1",
        "source": "elena-email", "confidence": 0.85,
        "learned_at": "2026-08-10", "valid_from": "2026-08-01",
        "reason": "Migrated region on 1 August",
    })
    assert r2["action"] == "replace"

    assert db.current("shop-db", "primary_region", project="client-shop")["value"] == "eu-central-1"
    assert db.as_of("shop-db", "primary_region", "2026-07-15", project="client-shop")["value"] == "eu-west-1"
    assert db.as_of("shop-db", "primary_region", "2026-08-05", project="client-shop")["value"] == "eu-central-1"
    assert db.believed_at("shop-db", "primary_region", "2026-08-05", project="client-shop")["value"] == "eu-west-1"
    assert db.believed_at("shop-db", "primary_region", "2026-08-10", project="client-shop")["value"] == "eu-central-1"


def test_scheduled_future_change():
    db = MemoryDB(":memory:")
    r1 = db.apply_op({
        "action": "add", "subject": "api", "attribute": "domain", "value": "old.example.com",
        "source": "docs", "confidence": 0.9, "learned_at": "2026-06-01", "valid_from": "2026-06-01",
    })
    db.apply_op({
        "action": "replace", "target_id": r1["memory_id"], "value": "new.example.com",
        "source": "docs", "confidence": 0.9, "learned_at": "2026-06-05", "valid_from": "2099-07-01",
    })
    ans = db.current("api", "domain")
    assert ans["value"] == "old.example.com"
    assert len(ans["scheduled"]) == 1
    assert ans["scheduled"][0]["value"] == "new.example.com"
    assert db.believed_at("api", "domain", "2026-06-05")["value"] == "old.example.com"
    assert db.as_of("api", "domain", "2099-07-05")["value"] == "new.example.com"


def test_coexist_and_multi_values():
    db = MemoryDB(":memory:")
    r1 = db.apply_op({
        "action": "add", "subject": "server-a", "attribute": "runs", "value": "nginx",
        "source": "terminal", "confidence": 0.9, "learned_at": "2026-06-01",
    })
    r2 = db.apply_op({
        "action": "coexist", "subject": "server-a", "attribute": "runs", "value": "redis",
        "coexist_with": [r1["memory_id"]], "source": "terminal", "confidence": 0.9, "learned_at": "2026-06-02",
    })
    assert r2["action"] == "coexist"
    ans = db.current("server-a", "runs")
    assert ans["status"] == "active"
    assert set(ans["values"]) == {"nginx", "redis"}


def test_dependency_cascade_and_relink_across_upgrades():
    db = MemoryDB(":memory:")
    py = db.apply_op({
        "action": "add", "subject": "laptop", "attribute": "python_version", "value": "3.11",
        "source": "terminal", "confidence": 0.95, "learned_at": "2026-06-01",
    })
    tests = db.apply_op({
        "action": "add", "subject": "tests", "attribute": "pass_on_laptop", "value": "true",
        "project": "recipes-app", "source": "terminal", "confidence": 0.95,
        "depends_on": [py["memory_id"]], "learned_at": "2026-06-02",
    })
    py2 = db.apply_op({
        "action": "replace", "target_id": py["memory_id"], "value": "3.12",
        "source": "terminal", "confidence": 0.95, "learned_at": "2026-07-01",
    })
    assert tests["memory_id"] in py2["stale"]
    assert db.current("tests", "pass_on_laptop", project="recipes-app")["status"] == "stale"

    db.apply_op({
        "action": "reinforce", "target_id": tests["memory_id"], "value": "true",
        "source": "terminal", "confidence": 0.95, "learned_at": "2026-07-02",
    })
    assert db.current("tests", "pass_on_laptop", project="recipes-app")["status"] == "active"

    py3 = db.apply_op({
        "action": "replace", "target_id": py2["memory_id"], "value": "3.13",
        "source": "terminal", "confidence": 0.95, "learned_at": "2026-08-01",
    })
    assert tests["memory_id"] in py3["stale"]


def test_file_fingerprint_staleness(tmp_path):
    cfg = tmp_path / ".python-version"
    cfg.write_text("3.12.0\n")
    db = MemoryDB(":memory:")
    r = db.apply_op({
        "action": "add", "subject": "app", "attribute": "python_version", "value": "3.12.0",
        "project": "demo", "source": "file", "origin": "file", "from_file": str(cfg),
        "learned_at": "2026-06-01",
    })
    assert db.check_files("demo") == []

    cfg.write_text("3.13.0\n")
    flagged = db.check_files("demo")
    assert len(flagged) == 1
    assert flagged[0]["memory_id"] == r["memory_id"]
    assert db.current("app", "python_version", project="demo")["status"] == "stale"


def test_weak_source_guardrail_and_dispute_resolution():
    db = MemoryDB(":memory:")
    r1 = db.apply_op({
        "action": "add", "subject": "shop-db", "attribute": "region", "value": "eu-west-1",
        "source": "cmdb", "confidence": 0.95, "learned_at": "2026-06-01",
    })
    r2 = db.apply_op({
        "action": "correct", "target_id": r1["memory_id"], "value": "us-east-1",
        "source": "wiki-draft", "confidence": 0.3, "learned_at": "2026-06-02",
    })
    assert r2["action"] == "reject"
    assert db.current("shop-db", "region")["value"] == "eu-west-1"

    d1 = db.apply_op({
        "action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01",
        "source": "pm", "confidence": 0.75, "learned_at": "2026-07-01",
    })
    d2 = db.apply_op({
        "action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-15",
        "source": "cto", "confidence": 0.75, "learned_at": "2026-07-02",
    })
    assert d2["question_id"] is not None
    assert db.current("shop", "launch_date")["status"] == "disputed"

    weak = db.apply_op({
        "action": "replace", "target_id": d1["memory_id"], "value": "2026-10-01",
        "source": "rumor", "confidence": 0.3, "learned_at": "2026-07-03",
    })
    assert weak["action"] == "reject"
    assert len(db.questions("open")) == 1

    db.resolve_question(d2["question_id"], d2["memory_id"], mode="correct")
    assert db.current("shop", "launch_date")["value"] == "2026-09-15"
    assert db.questions("open") == []


def test_retraction_restores_history_and_settles_dispute():
    db = MemoryDB(":memory:")
    a = db.apply_op({"action": "add", "subject": "api", "attribute": "port", "value": "8000", "source": "dev", "confidence": 0.8, "learned_at": "2026-06-01"})
    b = db.apply_op({"action": "replace", "target_id": a["memory_id"], "value": "9000", "source": "dev", "confidence": 0.8, "learned_at": "2026-06-02"})
    db.apply_op({"action": "retract", "target_id": b["memory_id"], "source": "dev", "confidence": 0.8, "learned_at": "2026-06-03"})
    assert db.current("api", "port")["value"] == "8000"


def test_secret_refused_and_purge(tmp_path):
    db = MemoryDB(str(tmp_path / "m.db"))
    with pytest.raises(SecretRefused):
        db.apply_op({
            "action": "add", "subject": "stripe", "attribute": "key",
            "value": "sk_live_1234567890abcdef1234", "source": "user", "learned_at": "2026-06-01",
        })
    db.apply_op({
        "action": "add", "subject": "db", "attribute": "note",
        "value": "my-old-secret-note", "quote": "it was my-old-secret-note",
        "source": "user", "learned_at": "2026-06-01",
    })
    res = db.purge("db", "note")
    assert res["compacted"] is True
    assert db.search("my-old-secret-note") == []
    assert all("my-old-secret-note" not in r.value for r in db.all_rows())
    db.close()


def test_sessions_search_and_snapshot():
    db = MemoryDB(":memory:")
    db.upsert_session("sess-1", project="app", title="Setup DB", started_at="2026-06-01T10:00:00", byte_offset=420, summary="Configured Postgres on port 5432", open_tasks=["Add migrations"], facts_delta=1)
    assert db.get_session("sess-1")["byte_offset"] == 420
    assert db.list_sessions("app")[0]["open_tasks"] == ["Add migrations"]

    db.apply_op({"action": "add", "subject": "postgres", "attribute": "port", "value": "5432", "project": "app", "source": "user", "session_id": "sess-1", "learned_at": "2026-06-01T10:05:00"})
    hits = db.search("postgres port", project="app")
    assert len(hits) == 1
    assert hits[0]["value"] == "5432"

    snap = db.snapshot()
    assert snap["counts"]["active"] == 1
    assert any(n["id"] == "m1" for n in snap["nodes"])


def test_opens_database_with_legacy_questions_table(tmp_path):
    import sqlite3

    path = tmp_path / "memory.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE questions (id INTEGER PRIMARY KEY AUTOINCREMENT, subject_norm TEXT NOT NULL, attribute_norm TEXT NOT NULL, "
        "context TEXT NOT NULL DEFAULT '', belief_ids TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL, "
        "created_at TEXT NOT NULL, resolved_at TEXT, resolution TEXT);"
        "INSERT INTO questions (subject_norm, attribute_norm, belief_ids, question, status, created_at) "
        "VALUES ('server-a', 'python_version', '[]', 'Which one?', 'open', '2026-06-01');"
    )
    con.close()

    m = MemoryDB(str(path))
    assert m.questions("open") == []
    m.apply_op({"action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.12"})
    assert m.current("server-a", "python_version")["value"] == "3.12"
    assert [r[0] for r in m.conn.execute("SELECT question FROM questions_legacy")] == ["Which one?"]
    m.close()
    MemoryDB(str(path)).close()


def test_related_memories_include_other_projects_named_in_the_text():
    m = MemoryDB()
    m.apply_op({"action": "add", "subject": "e2e-api", "attribute": "python_version", "value": "3.11", "project": "e2e-api"})
    m.apply_op({"action": "add", "subject": "billing", "attribute": "port", "value": "8080", "project": "shop"})
    seen = {r["subject"] for r in m.related_memories("e2e-app", "We upgraded e2e-api from Python 3.11 to 3.13.")}
    assert "e2e-api" in seen and "billing" not in seen
    assert m.related_memories("e2e-app", "nothing relevant here") == []
    m.close()


def test_replacing_a_fact_keeps_it_in_its_project():
    m = MemoryDB()
    old = m.apply_op({"action": "add", "subject": "e2e-api", "attribute": "python_version", "value": "3.11",
                      "project": "e2e-api", "valid_from": "2026-01-10"})
    m.apply_op({"action": "replace", "target_id": old["memory_id"], "subject": "e2e-api", "attribute": "python_version",
                "value": "3.13", "project": "", "valid_from": "2026-11-20"})
    assert m.as_of("e2e-api", "python_version", "2026-06-01", project="e2e-api")["value"] == "3.11"
    assert m.as_of("e2e-api", "python_version", "2026-11-25", project="e2e-api")["value"] == "3.13"
    m.close()


def test_historical_op_stays_in_its_targets_project():
    m = MemoryDB()
    new = m.apply_op({"action": "add", "subject": "svc", "attribute": "python_version", "value": "3.13",
                      "project": "proj", "valid_from": "2026-11-20"})
    past = m.apply_op({"action": "historical", "target_id": new["memory_id"], "subject": "svc", "attribute": "python_version",
                       "value": "3.11", "project": "", "valid_from": "2026-01-10", "valid_to": "2026-11-20"})
    assert m._active_row(past["memory_id"]).project == "proj"
    assert m.current("svc", "python_version")["value"] == "3.13"
    assert m.as_of("svc", "python_version", "2026-06-01", project="proj")["value"] == "3.11"
    m.close()


def test_historical_op_on_its_own_value_closes_the_target():
    m = MemoryDB()
    old = m.apply_op({"action": "add", "subject": "svc", "attribute": "python_version", "value": "3.11",
                      "project": "other", "valid_from": "2026-01-10"})
    res = m.apply_op({"action": "historical", "target_id": old["memory_id"], "subject": "svc", "attribute": "python_version",
                      "value": "3.11", "project": "", "valid_to": "2026-11-20"})
    assert res["memory_id"] == old["memory_id"]
    rows = m.conn.execute("SELECT project, status, valid_to FROM memories WHERE subject = 'svc' AND retired_at IS NULL").fetchall()
    assert [tuple(r) for r in rows] == [("other", "historical", "2026-11-20T00:00:00")]
    m.close()


def test_replace_refuses_a_target_from_another_slot():
    m = MemoryDB()
    port = m.apply_op({"action": "add", "subject": "api", "attribute": "port", "value": "80", "project": "proj"})
    with pytest.raises(ValueError, match="api.port"):
        m.apply_op({"action": "replace", "target_id": port["memory_id"], "subject": "worker", "attribute": "queue",
                    "value": "redis", "project": "proj"})
    assert m.current("api", "port", project="proj")["value"] == "80"
    assert m.conn.execute("SELECT COUNT(*) FROM memories WHERE subject = 'worker'").fetchone()[0] == 0
    m.close()


def test_replace_without_a_context_takes_the_targets_context():
    m = MemoryDB()
    old = m.apply_op({"action": "add", "subject": "api", "attribute": "python_version", "value": "3.11",
                      "context": "prod", "project": "proj"})
    new = m.apply_op({"action": "replace", "target_id": old["memory_id"], "subject": "api",
                      "attribute": "python_version", "value": "3.13"})
    assert m._active_row(new["memory_id"]).context == "prod"
    m.close()


def _upgraded(m):
    old = m.apply_op({"action": "add", "subject": "svc", "attribute": "py", "value": "3.11",
                      "project": "proj", "valid_from": "2026-01-10"})
    m.apply_op({"action": "replace", "target_id": old["memory_id"], "subject": "svc", "attribute": "py",
                "value": "3.13", "valid_from": "2026-11-20"})
    return old["memory_id"]


def _live(m):
    return [r["value"] for r in m.conn.execute(
        "SELECT value FROM memories WHERE subject = 'svc' AND status = 'active' AND retired_at IS NULL")]


def test_replace_of_a_historical_value_is_refused():
    m = MemoryDB()
    old = _upgraded(m)
    with pytest.raises(ValueError, match="already historical"):
        m.apply_op({"action": "replace", "target_id": old, "subject": "svc", "attribute": "py", "value": "3.14"})
    assert _live(m) == ["3.13"]
    m.close()


def test_replace_inside_a_historical_period_adds_a_step_to_history():
    m = MemoryDB()
    old = _upgraded(m)
    m.apply_op({"action": "replace", "target_id": old, "subject": "svc", "attribute": "py",
                "value": "3.12", "valid_from": "2026-06-01"})
    assert _live(m) == ["3.13"]
    assert [m.as_of("svc", "py", d, project="proj")["value"] for d in ("2026-03-01", "2026-08-01", "2026-12-01")] == [
        "3.11", "3.12", "3.13"]
    m.close()


def test_correcting_or_modifying_a_historical_value_keeps_it_history():
    m = MemoryDB()
    old = _upgraded(m)
    m.apply_op({"action": "correct", "target_id": old, "subject": "svc", "attribute": "py", "value": "3.10",
                "source": "official docs", "confidence": 0.95})
    assert _live(m) == ["3.13"]
    assert m.as_of("svc", "py", "2026-03-01", project="proj")["value"] == "3.10"
    past = m.conn.execute("SELECT memory_id FROM memories WHERE value = '3.10' AND retired_at IS NULL").fetchone()[0]
    m.apply_op({"action": "modify", "target_id": past, "value": "3.10.4"})
    assert _live(m) == ["3.13"]
    m.close()


def test_modify_with_a_start_date_redates_the_fact_and_its_predecessor():
    m = MemoryDB()
    old = m.apply_op({"action": "add", "subject": "e2e-api", "attribute": "python_version", "value": "3.11",
                      "project": "e2e-app", "valid_from": "2026-01-10", "learned_at": "2026-12-06T08:00:00"})
    new = m.apply_op({"action": "replace", "target_id": old["memory_id"], "subject": "e2e-api",
                      "attribute": "python_version", "value": "3.13", "learned_at": "2026-12-06T08:35:54"})
    assert m.as_of("e2e-api", "python_version", "2026-12-06", project="e2e-app")["value"] == "3.11"
    m.apply_op({"action": "modify", "target_id": new["memory_id"], "subject": "e2e-api", "attribute": "python_version",
                "value": "3.13", "valid_from": "2026-11-20", "learned_at": "2026-12-06T08:36:09"})
    assert m.as_of("e2e-api", "python_version", "2026-11-19", project="e2e-app")["value"] == "3.11"
    assert m.as_of("e2e-api", "python_version", "2026-11-20", project="e2e-app")["value"] == "3.13"
    assert m.as_of("e2e-api", "python_version", "2026-12-06", project="e2e-app")["value"] == "3.13"
    m.close()


def test_memorydb_context_manager_closes_connection():
    import sqlite3

    with MemoryDB(":memory:") as db:
        db.apply_op({"action": "add", "subject": "box", "attribute": "os", "value": "linux"})
        assert db.current("box", "os")["value"] == "linux"
    with pytest.raises(sqlite3.ProgrammingError):
        db.current("box", "os")
