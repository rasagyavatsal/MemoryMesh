"""Tests for the note Claude is asked to add under an answer: disagreements, knock-on effects, and saved facts."""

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
    yield m
    m.close()


def test_a_planned_change_lists_what_depends_on_it(memory):
    note = notes.build(memory, "Upgrade server-a to Python 3.13 with pyenv, then restart the service.", "payments")
    assert note["points"] == [
        "Changing server-a's python version may affect payments-app's tests pass (now true), which depends on it.",
    ]
    text = notes.render(note)
    assert text.startswith("MemoryMesh checked your answer against the user's memory:\n- Changing server-a's")
    assert '"MemoryMesh:"' in text and "ask which is right" not in text


def test_a_wrong_claim_is_a_disagreement_and_asks_which_is_right(memory):
    note = notes.build(memory, "server-a runs Python 3.11, so pin numpy below 2.", "payments")
    assert note["points"] == [
        "The answer says server-a's python version is 3.11; memory says 3.12 since 2026-07-01 (from terminal).",
        "Changing server-a's python version may affect payments-app's tests pass (now true), which depends on it.",
    ]
    text = notes.render(note)
    assert "ask which is right" in text and "Don't change memory until the user replies" in text


def test_knock_on_effects_need_a_change_that_names_the_fact(memory):
    assert notes.build(memory, "server-a runs Python 3.12.", "payments")["points"] == []
    covered = notes.build(memory, "Upgrade Python on server-a, then rerun the payments-app tests.", "payments")
    assert covered["points"] == []
    m = MemoryDB(":memory:")
    integ = m.apply_op({"action": "add", "subject": "memorymesh", "attribute": "claude_code_integration", "value": "plugin with hooks", "project": "memorymesh", "source": "user", "confidence": 0.9})
    m.apply_op({"action": "add", "subject": "user", "attribute": "global_claude_md", "value": "empty", "source": "user", "confidence": 0.9, "depends_on": [integ["memory_id"]]})
    answer = "Claude will show MemoryMesh once your installed copy of the plugin updates from the marketplace."
    assert notes.build(m, answer, "memorymesh")["points"] == []
    m.close()


def test_long_values_are_cut_short(memory):
    long = "a long stored note that goes on and on about the deploy pipeline " * 5
    memory.apply_op({"action": "add", "subject": "payments-app", "attribute": "deploy_notes", "value": long, "project": "payments", "source": "pm", "confidence": 0.9, "depends_on": [r.memory_id for r in memory._rows_at(None) if r.attribute == "python_version"]})
    points = notes.build(memory, "Upgrade server-a to Python 3.13.", "payments")["points"]
    long_point = next(p for p in points if "deploy notes" in p)
    assert len(long_point) < 160 and long_point.endswith("…), which depends on it.")


def test_saved_facts_make_a_note_alone_and_ride_along_with_other_points(memory):
    results = [
        {"action": "add", "memory": {"subject": "my-app", "attribute": "port", "context": "", "value": "8080"}},
        {"action": "reinforce", "memory": {"subject": "my-app", "attribute": "framework", "context": "", "value": "fastapi"}},
        {"action": "dispute", "memory": {"subject": "shop", "attribute": "launch_date", "context": "", "value": "2026-09-08"}},
    ]
    saved = notes.saved_lines(results)
    assert saved == ["my-app's port (8080)", "shop's launch date (2026-09-08), disputed, so the user will be asked"]
    assert notes.render(notes.build(memory, "Done.", "payments")) == ""
    alone = notes.render(notes.build(memory, "Done.", "payments", saved=saved))
    assert alone.startswith("MemoryMesh saved to the user's memory from the previous exchange: my-app's port (8080); shop's")
    assert '"MemoryMesh:"' in alone and "checked your answer" not in alone and "ask which is right" not in alone
    text = notes.render(notes.build(memory, "Upgrade server-a to Python 3.13.", "payments", saved=saved))
    assert "It also saved from the previous exchange: my-app's port (8080); shop's launch date" in text
