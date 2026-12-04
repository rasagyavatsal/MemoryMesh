"""The prompt hook makes the memory work without the user asking: the facts a message mentions, and a reminder to store new ones."""

import json

import pytest

from memorymesh import MemoryMesh, hook


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "memory.db")
    m = MemoryMesh(path)
    m.set_trust("pm", 0.8)
    m.set_trust("cto", 0.8)
    facts = [
        ("shop-db", "port", "5433", "staging", "client-shop", "pm"),
        ("shop-db", "database_name", "shop_staging", "staging", "client-shop", "pm"),
        ("shop-db", "user", "maya", "staging", "client-shop", "pm"),
        ("api", "port", "3000", "", "client-api", "pm"),
        ("laptop", "python_version", "3.12", "", "", "pm"),
        ("shop", "launch_date", "2026-09-01", "", "client-shop", "pm"),
        ("shop", "launch_date", "2026-09-08", "", "client-shop", "cto"),
    ]
    for subject, attribute, value, context, project, source in facts:
        m.ingest({"subject": subject, "attribute": attribute, "value": value, "context": context or None,
                  "project": project, "source": source, "learned_at": "2026-08-01"})
    m.store.conn.close()
    repo = tmp_path / "client-shop"
    (repo / ".git").mkdir(parents=True)
    return path, str(repo)


def ask(db, cwd, prompt):
    return hook.prompt(json.dumps({"cwd": cwd, "prompt": prompt}), db=db)


def test_a_message_brings_the_facts_it_mentions(db):
    path, repo = db
    text = ask(path, repo, "Write me the psql command to connect to the staging database")
    assert "shop-db.database_name (staging) = shop_staging" in text
    assert "shop-db.port (staging) = 5433" in text and "shop-db.user (staging) = maya" in text


def test_global_facts_show_in_every_project_and_other_projects_never_do(db):
    path, repo = db
    text = ask(path, repo, "Which python version is on my laptop, and what port does the api use?")
    assert "laptop.python_version = 3.12" in text
    assert "3000" not in text  # client-api's port belongs to another project


def test_disputed_facts_are_flagged(db):
    path, repo = db
    text = ask(path, repo, "When is the shop launch?")
    line = next(x for x in text.splitlines() if "shop.launch_date" in x)
    assert "2026-09-01" in line and "2026-09-08" in line and "disputed" in line


def test_every_message_gets_the_reminder_and_slash_commands_get_nothing(db, tmp_path):
    path, repo = db
    assert ask(path, repo, "rename the submit button") == hook.REMINDER
    assert ask(path, repo, "staging database").endswith(hook.REMINDER)
    assert ask(path, repo, "/remember the shop database is on port 5433") == ""
    assert ask(path, repo, "   ") == ""


def test_with_no_memory_yet_only_the_reminder_is_shown(db, tmp_path):
    _, repo = db
    assert ask(str(tmp_path / "missing.db"), repo, "staging database") == hook.REMINDER
    assert not (tmp_path / "missing.db").exists()
