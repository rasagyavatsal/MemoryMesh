"""Load Maya's demo story into a dedicated memory."""

from __future__ import annotations

import json
from pathlib import Path

from .memory import MemoryMesh

DEMO_FILE = Path(__file__).resolve().parent / "data" / "maya_notes.json"


def is_demo(memory: MemoryMesh) -> bool:
    return memory.store.get_meta("demo") == "1"


def can_hold_demo(memory: MemoryMesh) -> bool:
    return is_demo(memory) or not (memory.store.subjects() or memory.log(1))


def load_demo(memory: MemoryMesh, use_claude: bool = False, path: Path | None = None) -> list[dict]:
    if not can_hold_demo(memory):
        raise ValueError("this memory already holds facts that are not the demo; load the demo into a database of its own")
    memory.store.set_meta("demo", "1")
    memory.store.commit()
    data = json.loads(Path(path or DEMO_FILE).read_text())
    for name, s in data["sources"].items():
        memory.set_trust(name, s["trust"], s.get("description", ""))
    results = []
    for note in data["notes"]:
        if use_claude:
            from .extract import extract_facts
            vocab = {"subjects": memory.store.subjects(), "attributes": sorted({r.attribute_norm for r in memory.store.rows_at(None)})}
            proj = next(iter({f.get("project", "") for f in note["facts"]}))
            facts = [{"project": proj, **f} for f in extract_facts(note["text"], note["date"][:10], vocab)]
        else:
            facts = note["facts"]
        for fact in facts:
            r = memory.ingest({**fact, "source": note["source"], "learned_at": note["date"], "quote": fact.get("quote") or note["text"]})
            results.append({"date": note["date"], "source": note["source"], "text": note["text"], "fact": fact, **r})
    return results


def load_snh_demo(db) -> list[dict]:
    """Load the SNH '26 (03SNH-AI-03) conflict-aware bitemporal demo into a MemoryDB."""
    db.set_meta("demo", "1")
    db.upsert_session(
        "sess-infra-june", project="infra", title="Initial Server A setup",
        started_at="2026-06-01T09:00:00", ended_at="2026-06-03T11:30:00",
        byte_offset=4200, summary="Provisioned Server A on Python 3.10 with nginx and verified payments-app tests pass.",
        open_tasks=["Plan Python 3.12 migration"], facts_delta=3,
    )
    db.upsert_session(
        "sess-infra-july", project="infra", title="Python 3.12 migration & Redis",
        started_at="2026-07-01T14:00:00", ended_at="2026-07-03T16:15:00",
        byte_offset=6800, summary="Migrated Server A to Python 3.12.4, added Redis alongside nginx, and noted tests need re-running.",
        open_tasks=["Re-run payments-app test suite on Python 3.12.4"], facts_delta=3,
    )
    db.upsert_session(
        "sess-shop-aug", project="client-shop", title="Shop DB migration & launch date",
        started_at="2026-08-10T10:00:00", ended_at="2026-08-12T17:00:00",
        byte_offset=5100, summary="Recorded Elena's late notice that shop-db moved to eu-central-1 on Aug 1; PM and CTO disagree on launch date.",
        open_tasks=["Confirm final launch date with PM & CTO"], facts_delta=5,
    )

    out = []
    # 1. Hackathon centerpiece: Server A Python 3.10 -> 3.12 -> 3.12.4 + dependency cascade
    m_py310 = db.apply_op({
        "action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.10",
        "project": "infra", "source": "terminal", "origin": "tool", "confidence": 0.95,
        "learned_at": "2026-06-01T09:10:00", "valid_from": "2026-06-01T09:10:00",
        "quote": "Server A uses Python 3.10.", "reason": "Observed Python 3.10 on Server A.",
    }, session_id="sess-infra-june")
    out.append(m_py310)

    m_nginx = db.apply_op({
        "action": "add", "subject": "server-a", "attribute": "runs", "value": "nginx",
        "project": "infra", "source": "terminal", "origin": "tool", "confidence": 0.95,
        "learned_at": "2026-06-02T10:00:00", "valid_from": "2026-06-02T10:00:00",
        "quote": "nginx active on server-a", "reason": "Observed nginx service on Server A.",
    }, session_id="sess-infra-june")
    out.append(m_nginx)

    m_tests = db.apply_op({
        "action": "add", "subject": "payments-app", "attribute": "tests_pass", "value": "true",
        "project": "infra", "source": "terminal", "origin": "tool", "confidence": 0.9,
        "depends_on": [m_py310["memory_id"]],
        "learned_at": "2026-06-03T11:00:00", "valid_from": "2026-06-03T11:00:00",
        "quote": "pytest passed on Server A (Python 3.10)", "reason": "Tests passed on Server A's Python 3.10 runtime.",
    }, session_id="sess-infra-june")
    out.append(m_tests)

    # 2. Global user preference
    out.append(db.apply_op({
        "action": "add", "subject": "user", "attribute": "package_manager", "value": "uv",
        "project": "", "source": "user", "origin": "user", "confidence": 0.85,
        "learned_at": "2026-06-04T09:00:00", "valid_from": "2026-06-04T09:00:00",
        "quote": "I always prefer uv for Python projects", "reason": "Global user preference.",
    }, session_id="sess-infra-june"))

    # 3. Context separation (staging vs prod)
    m_stg = db.apply_op({
        "action": "add", "subject": "storefront", "attribute": "deploy_branch", "value": "develop",
        "context": "staging", "project": "client-shop", "source": "docs", "origin": "docs", "confidence": 0.85,
        "learned_at": "2026-06-05T10:00:00", "valid_from": "2026-06-05T10:00:00",
        "reason": "Staging deploys from develop.",
    }, session_id="sess-shop-aug")
    out.append(m_stg)
    out.append(db.apply_op({
        "action": "coexist", "subject": "storefront", "attribute": "deploy_branch", "value": "main",
        "context": "prod", "project": "client-shop", "coexist_with": [m_stg["memory_id"]],
        "source": "docs", "origin": "docs", "confidence": 0.85,
        "learned_at": "2026-06-05T10:05:00", "valid_from": "2026-06-05T10:05:00",
        "reason": "Production uses a separate deploy branch from staging.",
    }, session_id="sess-shop-aug"))

    # 4. Shop DB initial region (later superseded by late news!)
    m_reg = db.apply_op({
        "action": "add", "subject": "shop-db", "attribute": "primary_region", "value": "eu-west-1",
        "project": "client-shop", "source": "contract", "origin": "docs", "confidence": 0.9,
        "learned_at": "2026-06-06T12:00:00", "valid_from": "2026-06-06T12:00:00",
        "quote": "Primary shop DB is hosted in eu-west-1.", "reason": "Initial region per client contract.",
    }, session_id="sess-shop-aug")
    out.append(m_reg)

    # 5. Server A migrates Python 3.10 -> 3.12 (cascades stale to payments-app.tests_pass!)
    m_py312 = db.apply_op({
        "action": "replace", "target_id": m_py310["memory_id"], "subject": "server-a", "attribute": "python_version",
        "value": "3.12", "project": "infra", "source": "terminal", "origin": "tool", "confidence": 0.95,
        "learned_at": "2026-07-01T14:15:00", "valid_from": "2026-07-01T14:15:00",
        "quote": "Server A migrated to Python 3.12.", "reason": "Server A upgraded from 3.10 to 3.12; 3.10 kept as historical.",
    }, session_id="sess-infra-july")
    out.append(m_py312)

    # 6. Coexisting multi-valued service: redis alongside nginx
    out.append(db.apply_op({
        "action": "coexist", "subject": "server-a", "attribute": "runs", "value": "redis",
        "project": "infra", "coexist_with": [m_nginx["memory_id"]],
        "source": "terminal", "origin": "tool", "confidence": 0.95,
        "learned_at": "2026-07-02T11:00:00", "valid_from": "2026-07-02T11:00:00",
        "quote": "redis-server also running on server-a", "reason": "Servers run multiple services simultaneously.",
    }, session_id="sess-infra-july"))

    # 7. Refinement: 3.12 -> 3.12.4
    out.append(db.apply_op({
        "action": "modify", "target_id": m_py312["memory_id"], "subject": "server-a", "attribute": "python_version",
        "value": "3.12.4", "project": "infra", "source": "terminal", "origin": "tool", "confidence": 0.95,
        "learned_at": "2026-07-03T15:00:00", "valid_from": "2026-07-01T14:15:00",
        "quote": "python --version -> Python 3.12.4", "reason": "Exact patch version refines 3.12.",
    }, session_id="sess-infra-july"))

    # 8. Late news: DB moved on Aug 1, learned on Aug 10 (as_of vs believed_at differ on Aug 5!)
    m_reg2 = db.apply_op({
        "action": "replace", "target_id": m_reg["memory_id"], "subject": "shop-db", "attribute": "primary_region",
        "value": "eu-central-1", "project": "client-shop", "source": "elena-email", "origin": "user", "confidence": 0.85,
        "learned_at": "2026-08-10T10:15:00", "valid_from": "2026-08-01T00:00:00",
        "quote": "Elena confirmed shop-db moved to eu-central-1 (AWS Frankfurt) on 1 August.",
        "reason": "Late news: region changed on Aug 1, learned on Aug 10.",
    }, session_id="sess-shop-aug")
    out.append(m_reg2)

    # 9. Weak/untrusted source rejected (prompt-injection guardrail)
    out.append(db.apply_op({
        "action": "correct", "target_id": m_reg2["memory_id"], "subject": "shop-db", "attribute": "primary_region",
        "value": "us-east-1", "project": "client-shop", "source": "wiki-draft", "origin": "web", "confidence": 0.3,
        "learned_at": "2026-08-11T09:00:00",
        "quote": "Old wiki says shop-db is in us-east-1.",
        "reason": "Low-trust wiki contradicted confirmed region.",
    }, session_id="sess-shop-aug"))

    # 10. Open dispute between equally trusted sources (ready for 1-click UI resolution)
    m_launch = db.apply_op({
        "action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01",
        "project": "client-shop", "source": "pm", "origin": "user", "confidence": 0.8,
        "learned_at": "2026-08-12T10:00:00", "valid_from": "2026-08-12T10:00:00",
        "quote": "PM says storefront launches September 1.", "reason": "Launch date from PM.",
    }, session_id="sess-shop-aug")
    out.append(m_launch)
    out.append(db.apply_op({
        "action": "dispute", "target_id": m_launch["memory_id"], "subject": "shop", "attribute": "launch_date",
        "value": "2026-09-15", "project": "client-shop", "source": "cto", "origin": "user", "confidence": 0.8,
        "learned_at": "2026-08-12T16:00:00", "valid_from": "2026-08-12T16:00:00",
        "quote": "CTO says storefront launch is September 15.",
        "reason": "PM and CTO have equal trust and disagree on launch date.",
        "question": "When does client-shop launch? PM says 2026-09-01 vs CTO says 2026-09-15.",
    }, session_id="sess-shop-aug"))
    return out
