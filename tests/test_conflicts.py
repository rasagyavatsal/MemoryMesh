"""Tests for spotting where an answer disagrees with memory."""

from __future__ import annotations

import pytest

from memorymesh.conflicts import describe, find_conflicts
from memorymesh.db import MemoryDB


@pytest.fixture
def memory():
    m = MemoryDB(":memory:")
    py = m.apply_op({"action": "add", "subject": "laptop", "attribute": "python_version", "value": "3.10", "source": "terminal", "confidence": 0.9, "learned_at": "2026-06-01", "valid_from": "2026-06-01"})
    m.apply_op({"action": "replace", "target_id": py["memory_id"], "value": "3.12", "source": "terminal", "confidence": 0.9, "learned_at": "2026-07-01", "valid_from": "2026-07-01"})
    staging = m.apply_op({"action": "add", "subject": "shop-db", "attribute": "port", "value": "5433", "context": "staging", "project": "client-shop", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01"})
    m.apply_op({"action": "coexist", "subject": "shop-db", "attribute": "port", "value": "5432", "context": "prod", "project": "client-shop", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01", "coexist_with": [staging["memory_id"]]})
    m.apply_op({"action": "add", "subject": "client-shop", "attribute": "port", "value": "8080", "project": "client-shop", "source": "user", "confidence": 0.8, "learned_at": "2026-08-01"})
    m.apply_op({"action": "add", "subject": "api", "attribute": "port", "value": "3000", "project": "client-api", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01"})
    launch = m.apply_op({"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "project": "client-shop", "source": "pm", "confidence": 0.8, "learned_at": "2026-08-01"})
    m.apply_op({"action": "dispute", "target_id": launch["memory_id"], "value": "2026-09-08", "project": "client-shop", "source": "cto", "confidence": 0.8, "learned_at": "2026-08-02"})
    m.apply_op({"action": "add", "subject": "shop-db", "attribute": "primary_region", "value": "eu-central-1", "project": "client-shop", "source": "elena-email", "confidence": 0.85, "learned_at": "2026-08-10"})
    yield m
    m.close()


def render(notes):
    return "\n".join(describe(n) for n in notes)


def kinds(notes):
    return {(n["subject"], n["attribute"], n["kind"], n["said"]) for n in notes}


def test_flags_a_value_memory_does_not_hold(memory):
    notes = find_conflicts(memory, "The shop-db primary region is eu-west-2, so latency is fine.", "client-shop")
    assert kinds(notes) == {("shop-db", "primary_region", "conflict", "eu-west-2")}
    assert "memory says eu-central-1" in render(notes)
    assert "(from elena-email)" in render(notes)


def test_flags_an_old_value_with_when_it_stopped(memory):
    notes = find_conflicts(memory, "Your laptop runs Python 3.10.", "client-shop")
    assert kinds(notes) == {("laptop", "python_version", "old_value", "3.10")}
    text = render(notes)
    assert "old value until 2026-07-01" in text and "it is now 3.12 since 2026-07-01" in text


def test_agreeing_answers_and_unrelated_numbers_are_left_alone(memory):
    assert find_conflicts(memory, "Your laptop runs Python 3.12.", "client-shop") == []
    assert find_conflicts(memory, "Python 3.11 added better error messages.", "client-shop") == []
    assert find_conflicts(memory, "The laptop was upgraded from Python 3.10 to 3.12 in July.", "client-shop") == []
    assert find_conflicts(memory, "Your laptop has Python 3.12.4 installed.", "client-shop") == []
    assert find_conflicts(memory, "", "client-shop") == []


def test_context_decides_which_value_applies(memory):
    assert find_conflicts(memory, "In prod, shop-db listens on port 5432.", "client-shop") == []
    notes = find_conflicts(memory, "On staging, shop-db listens on port 5432.", "client-shop")
    assert kinds(notes) == {("shop-db", "port", "conflict", "5432")}
    assert notes[0]["memory"] == ["5433"] and notes[0]["context"] == "staging"


def test_facts_about_the_project_itself_need_no_name(memory):
    notes = find_conflicts(memory, "Start the dev server; it serves on port 9000.", "client-shop")
    assert kinds(notes) == {("client-shop", "port", "conflict", "9000")}


def test_other_projects_are_ignored(memory):
    assert find_conflicts(memory, "The api runs on port 4000.", "client-shop") == []
    assert kinds(find_conflicts(memory, "The api runs on port 4000.", "client-api")) == {("api", "port", "conflict", "4000")}


def test_picking_one_side_of_a_dispute_is_flagged_unless_the_answer_says_so(memory):
    notes = find_conflicts(memory, "The shop launch date is 2026-09-01.", "client-shop")
    assert kinds(notes) == {("shop", "launch_date", "disputed", "2026-09-01")}
    assert "open dispute between 2026-09-01 or 2026-09-08" in render(notes)
    assert find_conflicts(memory, "The shop launch date is 2026-09-01, though the CTO said 2026-09-08.", "client-shop") == []
    assert find_conflicts(memory, "The shop launch date is disputed; the PM says 2026-09-01.", "client-shop") == []
