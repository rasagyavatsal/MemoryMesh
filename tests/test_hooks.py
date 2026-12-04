"""The hooks that make the memory work without the user asking: facts on each message, storing at the end of a turn."""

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


def test_quiet_when_nothing_matches_or_for_slash_commands(db, tmp_path):
    path, repo = db
    assert ask(path, repo, "rename the submit button") == ""
    assert ask(path, repo, "/remember the shop database is on port 5433") == ""
    assert ask(str(tmp_path / "missing.db"), repo, "staging database") == ""
    assert not (tmp_path / "missing.db").exists()


def transcript(tmp_path, prompt, tools=()):
    lines = [{"type": "user", "message": {"role": "user", "content": "an earlier message, long enough to count"}},
             {"type": "assistant", "message": {"content": [
                 {"type": "tool_use", "name": "mcp__memorymesh__remember", "input": {}}]}},
             {"type": "user", "message": {"role": "user", "content": prompt}}]
    for name in tools:
        lines.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": {}}]}})
        lines.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}})
    lines.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done."}]}})
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines))
    return str(path)


def stop(path, active=False):
    return hook.stop(json.dumps({"transcript_path": path, "stop_hook_active": active}))


def test_a_turn_that_stored_nothing_is_asked_once_to_store_facts(tmp_path):
    t = transcript(tmp_path, "Our staging Postgres listens on port 5433; write the psql command", ["Bash"])
    out = json.loads(stop(t))
    assert out["decision"] == "block" and "remember" in out["reason"]
    assert stop(t, active=True) == ""  # it never asks twice in a row


def test_no_ask_when_claude_stored_something_or_the_message_is_short(tmp_path):
    stored = transcript(tmp_path, "Our staging Postgres listens on port 5433; write the psql command",
                        ["mcp__memorymesh__remember"])
    assert stop(stored) == ""
    assert stop(transcript(tmp_path, "yes, go ahead")) == ""
    assert stop(transcript(tmp_path, "<command-name>/remember</command-name> the shop db is on 5433 now")) == ""
    assert stop(json.dumps({})) == "" and hook.stop("") == ""
    assert stop(str(tmp_path / "missing.jsonl")) == ""
