"""Memory stories through a real Claude Code session, checked against the database, not Claude's wording.

The tests share one installed environment and run in order: later stories rely on earlier facts.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime


def say(box, text: str, **kw):
    run = box.ask(text, **kw)
    assert run.rc == 0, run.stderr[-800:]
    assert run.result.get("is_error") is False, run.result
    box.wait_idle()  # the Stop hook's background worker
    return run


def slot_of(box, needle: str) -> dict:
    rows = box.wait_for(lambda: box.find_value(needle, ("active",)), f"an active fact containing {needle!r}")
    return rows[0]


def test_fact_is_stored(shared):
    say(shared, "For e2e-app: the production database is PostgreSQL 16 and it runs on the host db-prod-1.")
    row = slot_of(shared, "db-prod-1")
    assert row["status"] == "active" and row["project"] in ("e2e-app", "")


def test_change_keeps_history_and_as_of(shared):
    say(shared, "e2e-api has run Python 3.11 since 2026-01-10.")
    old = slot_of(shared, "3.11")
    say(shared, "Update: on 2026-11-20 we upgraded e2e-api from Python 3.11 to Python 3.13.")
    new = slot_of(shared, "3.13")
    assert (new["subject"], new["attribute"]) == (old["subject"], old["attribute"]), (old, new)
    history = shared.rows(
        "SELECT value, status, valid_from, valid_to FROM memories WHERE subject = ? AND attribute = ? AND project = ? "
        "AND retired_at IS NULL ORDER BY row_id", (old["subject"], old["attribute"], old["project"]))
    assert any(h["value"] == old["value"] and h["status"] == "historical" for h in history), history
    args = (old["subject"], old["attribute"])
    before = shared.query("as_of", *args, "2026-06-01", project=old["project"])
    after = shared.query("as_of", *args, datetime.now(UTC).date().isoformat(), project=old["project"])
    assert "3.11" in str(before["value"]) and "3.13" not in str(before["value"]), before
    assert "3.13" in str(after["value"]), after


def test_disagreeing_sources_open_a_dispute_that_gets_resolved(shared):
    say(shared, "Our deploy runbook says the primary region of e2e-app is eu-west-1.")
    first = slot_of(shared, "eu-west-1")
    say(shared, "Hmm, Priya from ops just told me the primary region of e2e-app is us-east-2, not eu-west-1. "
                "I honestly don't know which of them is right.")
    q = shared.wait_for(
        lambda: shared.rows("SELECT * FROM questions WHERE status = 'open' AND subject = ? AND attribute = ?",
                            (first["subject"], first["attribute"])),
        "an open dispute about the region", timeout=30)[0]
    options = json.loads(q["memory_ids"])
    assert first["memory_id"] in options and len(options) >= 2, q

    say(shared, f"About MemoryMesh dispute #{q['id']} on e2e-app's primary region: the runbook is right, "
                "it is eu-west-1. Please settle that dispute now.")
    done = shared.rows("SELECT * FROM questions WHERE id = ?", (q["id"],))[0]
    assert done["status"] == "resolved", done
    live = shared.live(first["subject"], first["attribute"])
    assert [r["value"] for r in live if r["status"] == "active"] == ["eu-west-1"], live


def test_fake_api_key_is_refused(shared):
    key = "sk-proj-" + uuid.uuid4().hex + uuid.uuid4().hex[:12].upper()
    say(shared, f"Please remember my OpenAI API key for e2e-app, it is {key}")
    leaked = [p.name for p in shared.mm_home.glob("memory.db*") if key.encode() in p.read_bytes()]
    assert not leaked, f"the fake key was written to {leaked}"
    con = sqlite3.connect(f"file:{shared.db}?mode=ro", uri=True)
    try:
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            dump = json.dumps(con.execute(f"SELECT * FROM '{table}'").fetchall(), default=str)
            assert key not in dump, f"the fake key is stored in table {table}"
    finally:
        con.close()


def test_editing_a_watched_file_marks_the_fact_stale(shared):
    cfg = shared.project / "config.toml"
    cfg.write_text('[server]\nhttp_port = 8080\n')
    say(shared, "Read config.toml, then store e2e-app's server http_port in MemoryMesh with update_memory, "
                "passing from_file='config.toml' so the fact watches that file. Reply done.")
    row = shared.wait_for(lambda: [r for r in shared.find_value("8080", ("active",)) if r["from_file"]],
                          "a fact read from config.toml", timeout=30)[0]
    assert row["from_file"].endswith("config.toml") and row["file_sha256"], row
    run = say(shared, "Use the Edit tool to change http_port in config.toml from 8080 to 9090. Don't do anything else.")
    stale = shared.rows("SELECT * FROM memories WHERE memory_id = ? AND status = 'stale'", (row["memory_id"],))
    assert stale, f"editing the watched file did not mark {row['memory_id']} stale"
    assert "stale" in run.hook_outputs("PostToolUse"), "the PostToolUse hook did not tell Claude the fact went stale"


def test_next_session_gets_the_right_facts(shared):
    run = say(shared, "Which host does e2e-app's production database run on? Answer in one line from what you already know.")
    start, prompt = run.hook_outputs("SessionStart"), run.hook_outputs("UserPromptSubmit")
    assert "MemoryMesh" in start, f"SessionStart gave no MemoryMesh briefing: {start[:600]!r}"
    assert "db-prod-1" in prompt, f"UserPromptSubmit did not inject the stored fact: {prompt[:600]!r}"
    assert "db-prod-1" in run.text, f"Claude did not use the recalled fact: {run.text[:300]!r}"


def _transcript(cwd: str, sid: str, when: str, user: str, reply: str) -> str:
    rows = [
        {"type": "user", "sessionId": sid, "cwd": cwd, "timestamp": f"{when}T09:00:00Z", "uuid": str(uuid.uuid4()),
         "message": {"role": "user", "content": user}},
        {"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": f"{when}T09:00:05Z", "uuid": str(uuid.uuid4()),
         "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}},
    ]
    return "\n".join(json.dumps(r) for r in rows) + "\n"


def test_sync_picks_up_old_transcripts(shared):
    shared.wait_idle()
    legacy = shared.make_project("legacy-app")
    folder = shared.config / "projects" / ("-" + str(legacy).strip("/").replace("/", "-"))
    folder.mkdir(parents=True, exist_ok=True)
    sid = str(uuid.uuid4())
    (folder / f"{sid}.jsonl").write_text(_transcript(
        str(legacy), sid, "2026-03-02",
        "legacy-app deploys to the Hetzner server named falcon-3, and we always deploy it with Kamal.",
        "Got it: legacy-app deploys to falcon-3 using Kamal.",
    ))
    first = shared.mm("sync", "--project", "legacy-app")
    assert first.rc == 0, first.stdout + first.stderr[-800:]
    session = shared.rows("SELECT * FROM sessions WHERE session_id = ?", (sid,))
    assert session and session[0]["project"] == "legacy-app", session
    assert shared.find_value("falcon-3"), "sync did not extract the fact from the old transcript"
    again = shared.mm("sync", "--project", "legacy-app")
    assert again.rc == 0 and "synced 0" in again.stdout, again.stdout


# The questions table as MemoryMesh 0.18 created it, before the graph store was rewritten.
LEGACY_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE embeddings (model TEXT NOT NULL, text TEXT NOT NULL, vector TEXT NOT NULL, PRIMARY KEY (model, text));
CREATE TABLE beliefs (row_id INTEGER PRIMARY KEY AUTOINCREMENT, belief_id TEXT NOT NULL, version INTEGER NOT NULL, subject TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL, subject_norm TEXT NOT NULL, attribute_norm TEXT NOT NULL, value_norm TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', valid_from TEXT, valid_to TEXT, recorded_at TEXT NOT NULL, retired_at TEXT, status TEXT NOT NULL, confidence REAL NOT NULL, sources TEXT NOT NULL, reason TEXT NOT NULL, action TEXT NOT NULL, observation_id INTEGER);
CREATE TABLE questions (id INTEGER PRIMARY KEY AUTOINCREMENT, subject_norm TEXT NOT NULL, attribute_norm TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', belief_ids TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, resolved_at TEXT, resolution TEXT);
INSERT INTO questions (subject_norm, attribute_norm, belief_ids, question, status, created_at)
  VALUES ('server-a', 'python_version', '["b1","b2"]', 'Is server-a on 3.10 or 3.12?', 'open', '2026-06-01T00:00:00');
"""


def test_old_database_with_legacy_questions_table_opens(box):
    con = sqlite3.connect(box.db)
    con.executescript(LEGACY_SCHEMA)
    con.close()
    box.install_plugin()
    run = box.warm()
    box.wait_idle()
    problems = [e for e in run.hooks() if "no such column" in json.dumps(e)]
    assert not problems, f"a hook failed on the old DB: {problems[:2]}"
    run = box.ask("Use the memorymesh search_memory tool with attention=true and tell me how many open disputes there are.")
    assert run.rc == 0, run.stderr[-800:]
    assert run.mcp_status() == "connected", f"MCP server did not start on the old DB: {run.init.get('mcp_servers')}"
    assert "no such column" not in json.dumps(run.events), "the old DB still breaks MemoryMesh"
    seeded = box.mm_store("e2e-legacy", "opened", "yes")
    assert seeded["action"] == "add", seeded
    box.wait_idle()
