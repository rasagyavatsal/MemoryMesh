"""Tests for interactive terminal review on MemoryDB."""

from __future__ import annotations

from memorymesh import review
from memorymesh.db import MemoryDB


def test_review_lists_and_resolves_disputes_and_stale_facts():
    db = MemoryDB(":memory:")
    d1 = db.apply_op({"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "project": "shop", "source": "pm", "confidence": 0.8, "learned_at": "2026-08-01"})
    db.apply_op({"action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-15", "project": "shop", "source": "cto", "confidence": 0.8, "learned_at": "2026-08-02"})

    py = db.apply_op({"action": "add", "subject": "laptop", "attribute": "python_version", "value": "3.11", "source": "terminal", "confidence": 0.9, "learned_at": "2026-08-03"})
    db.apply_op({"action": "add", "subject": "tests", "attribute": "pass", "value": "true", "project": "shop", "source": "terminal", "confidence": 0.9, "depends_on": [py["memory_id"]], "learned_at": "2026-08-04"})
    db.apply_op({"action": "replace", "target_id": py["memory_id"], "value": "3.12", "source": "terminal", "confidence": 0.9, "learned_at": "2026-08-05"})

    lines: list[str] = []
    res = review.run(db, project="shop", list_only=True, say=lines.append)
    assert res["items"] == 3  # 1 open dispute + 1 stale + 1 unconfirmed > 90 days
    assert any("Open disputes" in line for line in lines)
    assert any("Stale facts" in line for line in lines)
    assert any("Facts unconfirmed" in line for line in lines)

    # Resolve dispute (option 2, wrong), confirm stale fact (y), skip old fact ("")
    answers = iter(["2", "w", "y", ""])
    out = review.run(db, project="shop", ask=lambda _: next(answers), say=lambda _: None)
    assert out["answered"] == 2 and out["skipped"] == 1
    assert db.current("shop", "launch_date", project="shop")["value"] == "2026-09-15"
    assert db.current("tests", "pass", project="shop")["status"] == "active"
