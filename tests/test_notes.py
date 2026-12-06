"""Tests for the note shown under an answer: disagreements, knock-on effects, left-out facts, and saved facts."""

from __future__ import annotations

import pytest

from memorymesh import notes
from memorymesh.db import MemoryDB


@pytest.fixture
def memory():
    m = MemoryDB(":memory:")
    py = m.apply_op({"action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.12", "project": "payments", "source": "terminal", "confidence": 0.9, "learned_at": "2026-07-01", "valid_from": "2026-07-01"})
    m.apply_op({"action": "add", "subject": "payments-app", "attribute": "tests_pass", "value": "true", "project": "payments", "source": "ci", "confidence": 0.9, "learned_at": "2026-07-02", "depends_on": [py["memory_id"]]})
    m.apply_op({"action": "add", "subject": "shop-db", "attribute": "port", "value": "5433", "context": "staging", "project": "payments", "source": "pm", "confidence": 0.85, "learned_at": "2026-07-03"})
    m.apply_op({"action": "add", "subject": "shop-db", "attribute": "database_name", "value": "shop_staging", "context": "staging", "project": "payments", "source": "pm", "confidence": 0.85, "learned_at": "2026-07-03"})
    yield m
    m.close()


def recall(memory, prompt):
    return memory.search(prompt, project="payments", limit=6)


def test_a_planned_change_lists_what_depends_on_it(memory):
    note = notes.build(memory, "Upgrade server-a to Python 3.13 with pyenv, then restart the service.", "payments")
    assert note["points"] == [
        "Changing server-a.python_version affects payments-app.tests_pass = true, which depends on it; re-check it afterwards.",
    ]
    assert "Which is correct?" not in notes.render(note)


def test_a_wrong_claim_is_a_disagreement_and_also_lists_what_depends_on_it(memory):
    note = notes.build(memory, "server-a runs Python 3.11, so pin numpy below 2.", "payments")
    assert note["points"] == [
        "Disagrees: The answer says server-a.python_version is 3.11; memory says 3.12 since 2026-07-01 (from terminal).",
        "Changing server-a.python_version affects payments-app.tests_pass = true, which depends on it; re-check it afterwards.",
    ]
    text = notes.render(note)
    assert text.startswith("MemoryMesh:\n- Disagrees:") and text.endswith("nothing changes until you say.")


def test_a_fact_being_changed_is_not_also_called_left_out(memory):
    hits = recall(memory, "How do I move server-a to Python 3.13?")
    note = notes.build(memory, "Upgrade server-a to Python 3.13 with pyenv.", "payments", recalled=hits)
    assert [p for p in note["points"] if "leaves out" in p] == []


def test_knock_on_effects_need_a_change_and_are_skipped_when_covered(memory):
    assert notes.build(memory, "server-a runs Python 3.12.", "payments")["points"] == []
    covered = notes.build(memory, "Upgrade Python on server-a, then rerun the payments-app tests.", "payments")
    assert covered["points"] == []


def test_left_out_facts_from_the_question_are_listed(memory):
    hits = recall(memory, "Write the psql command for the staging database")
    note = notes.build(memory, "Run psql -h staging.internal -p 5433 against the staging database.", "payments", recalled=hits)
    assert note["points"] == ["Memory also has shop-db.database_name (staging) = shop_staging, which the answer leaves out."]
    assert "Which is correct?" not in notes.render(note)

    used = notes.build(memory, "Run psql -h staging.internal -p 5433 -d shop_staging on the staging database.", "payments", recalled=hits)
    assert used["points"] == []
    unrelated = notes.build(memory, "Sure, here is a haiku about autumn.", "payments", recalled=hits)
    assert unrelated["points"] == []


def test_saved_facts_get_one_line_and_an_empty_note_renders_nothing(memory):
    results = [
        {"action": "add", "memory": {"subject": "my-app", "attribute": "port", "context": "", "value": "8080"}},
        {"action": "reinforce", "memory": {"subject": "my-app", "attribute": "framework", "context": "", "value": "fastapi"}},
        {"action": "dispute", "memory": {"subject": "shop", "attribute": "launch_date", "context": "", "value": "2026-09-08"}},
    ]
    saved = notes.saved_lines(results)
    assert saved == ["my-app.port = 8080", "shop.launch_date = 2026-09-08 (disputed; you'll be asked)"]
    text = notes.render(notes.build(memory, "Done.", "payments", saved=saved))
    assert text == "MemoryMesh:\n- Saved from your last exchange: my-app.port = 8080; shop.launch_date = 2026-09-08 (disputed; you'll be asked)."
    assert notes.render(notes.build(memory, "Done.", "payments")) == ""
