"""Tests for Claude Code hooks: SessionStart, UserPromptSubmit, Stop (after-answer), and PostToolUse."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from memorymesh import hook
from memorymesh.curator import Curator
from memorymesh.db import MemoryDB


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "memory.db")
    m = MemoryDB(path)
    m.apply_ops([
        {"action": "add", "subject": "shop-db", "attribute": "port", "value": "5433", "context": "staging", "project": "client-shop", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01"},
        {"action": "add", "subject": "shop-db", "attribute": "database_name", "value": "shop_staging", "context": "staging", "project": "client-shop", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01"},
        {"action": "add", "subject": "api", "attribute": "port", "value": "3000", "project": "client-api", "source": "pm", "confidence": 0.85, "learned_at": "2026-08-01"},
        {"action": "add", "subject": "laptop", "attribute": "python_version", "value": "3.12", "source": "terminal", "confidence": 0.9, "learned_at": "2026-08-01"},
    ])
    d1 = m.apply_op({"action": "add", "subject": "shop", "attribute": "launch_date", "value": "2026-09-01", "project": "client-shop", "source": "pm", "confidence": 0.8, "learned_at": "2026-08-01"})
    m.apply_op({"action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-08", "project": "client-shop", "source": "cto", "confidence": 0.8, "learned_at": "2026-08-02"})
    m.upsert_session("sess-prev", project="client-shop", title="Stripe setup", summary="Wired Stripe webhooks for staging.", open_tasks=["Test prod webhook"], facts_delta=2)
    m.close()
    repo = tmp_path / "client-shop"
    (repo / ".git").mkdir(parents=True)
    return path, str(repo)


def test_prompt_hook_recalls_project_and_global_facts_and_flags_disputes(db):
    path, repo = db
    text = hook.prompt(json.dumps({"cwd": repo, "prompt": "Write the psql command for the staging database"}), db=path)
    assert "shop-db.database_name (staging) = shop_staging" in text
    assert "shop-db.port (staging) = 5433" in text

    text2 = hook.prompt(json.dumps({"cwd": repo, "prompt": "Which python version is on my laptop, and what port does api use?"}), db=path)
    assert "laptop.python_version = 3.12" in text2
    assert "3000" not in text2

    text3 = hook.prompt(json.dumps({"cwd": repo, "prompt": "When is the shop launch?"}), db=path)
    assert "2026-09-01" in text3 and "2026-09-08" in text3 and "disputed" in text3

    assert hook.prompt(json.dumps({"cwd": repo, "prompt": "/remember something"}), db=path) == ""
    assert hook.prompt(json.dumps({"cwd": repo, "prompt": "   "}), db=path) == ""


def test_session_start_includes_profile_continuity_questions_and_stale(db):
    path, repo = db
    text = hook.session_start(json.dumps({"cwd": repo, "source": "startup"}), db=path, auto_sync=False)
    assert "project 'client-shop'" in text
    assert "shop-db.port" in text
    assert "Stripe setup" in text and "Test prod webhook" in text
    assert "launch_date" in text
    assert "3000" not in text


def test_stop_hook_after_answer_updates_memory_and_respects_loop_guard(tmp_path):
    db_path = str(tmp_path / "memory.db")
    repo = tmp_path / "my-app"
    (repo / ".git").mkdir(parents=True)
    transcript = tmp_path / "sess-live.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "cwd": str(repo), "timestamp": "2026-08-10T10:00:00Z", "message": {"content": "We switched my-app to FastAPI on port 8080."}}) + "\n"
        + json.dumps({"type": "assistant", "cwd": str(repo), "timestamp": "2026-08-10T10:00:05Z", "message": {"content": "Got it, my-app uses FastAPI on port 8080."}}) + "\n",
        encoding="utf-8",
    )

    called = []

    def runner(args, prompt):
        called.append(prompt)
        return json.dumps({
            "structured_output": {
                "summary": "Switched my-app to FastAPI on port 8080.",
                "open_tasks": [],
                "operations": [
                    {"action": "add", "subject": "my-app", "attribute": "port", "value": "8080", "project": "my-app", "source": "user", "origin": "user", "confidence": 0.85},
                ],
            },
            "total_cost_usd": 0.001,
            "modelUsage": {"haiku": {}},
        })

    curator = Curator(runner=runner)
    hook.after_answer(
        json.dumps({"cwd": str(repo), "session_id": "sess-live", "transcript_path": str(transcript), "stop_hook_active": True}),
        db=db_path, background=False, curator=curator,
    )
    assert called == []

    hook.after_answer(
        json.dumps({"cwd": str(repo), "session_id": "sess-live", "transcript_path": str(transcript), "stop_hook_active": False}),
        db=db_path, background=False, curator=curator,
    )
    assert len(called) == 1
    m = MemoryDB(db_path)
    assert m.current("my-app", "port", project="my-app")["value"] == "8080"
    assert m.get_session("sess-live")["byte_offset"] > 0
    m.close()

    transcript_chat = tmp_path / "sess-chat.jsonl"
    transcript_chat.write_text(
        json.dumps({"type": "user", "cwd": str(repo), "timestamp": "2026-08-10T11:00:00Z", "message": {"content": "ok thanks"}}) + "\n",
        encoding="utf-8",
    )
    hook.after_answer(
        json.dumps({"cwd": str(repo), "session_id": "sess-chat", "transcript_path": str(transcript_chat), "last_assistant_message": "Sure!"}),
        db=db_path, background=False, curator=curator,
    )
    assert len(called) == 1


def test_stop_hook_appends_a_note_when_the_answer_disagrees_with_memory(db):
    path, repo = db
    prompts = []

    def runner(args, prompt):
        prompts.append(prompt)
        return json.dumps({"structured_output": {"operations": []}})

    def stop(answer, sid="sess-note", **extra):
        event = {"cwd": repo, "session_id": sid, "last_assistant_message": answer, **extra}
        return hook.after_answer(json.dumps(event), db=path, background=False, curator=Curator(runner=runner))

    out = json.loads(stop("Use port 5432 to reach shop-db on staging."))
    assert out == {"systemMessage": out["systemMessage"]}
    assert "Disagrees: The answer says shop-db.port (staging) is 5432; memory says 5433" in out["systemMessage"]
    assert "Which is correct?" in out["systemMessage"]
    assert "answer_conflicts_with_memory" in prompts[-1] and "Do not record the assistant's values" in prompts[-1]

    m = MemoryDB(path)
    assert m.current("shop-db", "port", context="staging", project="client-shop")["value"] == "5433"
    m.close()

    reply = hook.prompt(json.dumps({"cwd": repo, "session_id": "sess-note", "prompt": "5432 is right, it moved"}), db=path)
    assert reply.startswith("MemoryMesh showed the user this note under your last answer:")
    assert "memory says 5433" in reply and "update_memory" in reply
    again = hook.prompt(json.dumps({"cwd": repo, "session_id": "sess-note", "prompt": "thanks"}), db=path)
    assert "showed the user" not in again
    stop("Use port 5432 to reach shop-db on staging.", sid="sess-other")
    other = hook.prompt(json.dumps({"cwd": repo, "session_id": "sess-note", "prompt": "ok"}), db=path)
    assert "showed the user" not in other

    assert stop("Use port 5433 to reach shop-db on staging.") == ""
    assert stop("Use port 5432 to reach shop-db on staging.", stop_hook_active=True) == ""


def test_stop_hook_notes_facts_from_the_question_that_the_answer_leaves_out(db):
    path, repo = db
    hook.prompt(json.dumps({"cwd": repo, "session_id": "sess-miss", "prompt": "Write the psql command for the staging database"}), db=path)
    event = {"cwd": repo, "session_id": "sess-miss", "last_assistant_message": "Run psql -p 5433 against the staging database."}
    out = json.loads(hook.after_answer(json.dumps(event), db=path, background=False, curator=Curator(runner=lambda a, p: "{}")))
    assert out["systemMessage"] == (
        "MemoryMesh:\n- Memory also has shop-db.database_name (staging) = shop_staging, which the answer leaves out."
    )
    assert hook.after_answer(json.dumps(event), db=path, background=False, curator=Curator(runner=lambda a, p: "{}")) == ""


def test_stop_hook_shows_what_was_saved_from_the_last_exchange(tmp_path):
    db_path = str(tmp_path / "memory.db")
    MemoryDB(db_path).close()
    repo = tmp_path / "my-app"
    (repo / ".git").mkdir(parents=True)

    def runner(args, prompt):
        ops = [{"action": "add", "subject": "my-app", "attribute": "port", "value": "8080", "project": "my-app"}] if "8080" in prompt.split("<input>")[-1] else []
        return json.dumps({"structured_output": {"operations": ops}})

    def stop(answer):
        event = {"cwd": str(repo), "session_id": "sess-saved", "last_assistant_message": answer}
        return hook.after_answer(json.dumps(event), db=db_path, background=False, curator=Curator(runner=runner))

    assert stop("Got it, my-app now serves on port 8080.") == ""
    out = json.loads(stop("Here is the nginx config for it, proxying to the app server."))
    assert out["systemMessage"] == "MemoryMesh:\n- Saved from your last exchange: my-app.port = 8080."
    reply = hook.prompt(json.dumps({"cwd": str(repo), "session_id": "sess-saved", "prompt": "the port is wrong"}), db=db_path)
    assert "Saved from your last exchange: my-app.port = 8080" in reply and "something saved is wrong" in reply
    assert stop("Anything else?") == ""


def test_stop_worker_keeps_the_checkpoint_when_the_curator_fails(tmp_path):
    db_path = str(tmp_path / "memory.db")
    repo = tmp_path / "my-app"
    (repo / ".git").mkdir(parents=True)
    transcript = tmp_path / "sess-fail.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "cwd": str(repo), "timestamp": "2026-08-10T10:00:00Z", "message": {"content": "my-app now runs on port 9090."}}) + "\n",
        encoding="utf-8",
    )
    event = json.dumps({"cwd": str(repo), "session_id": "sess-fail", "transcript_path": str(transcript)})

    def logged_out(args, prompt):
        return json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})

    hook.after_answer(event, db=db_path, background=False, curator=Curator(runner=logged_out))
    m = MemoryDB(db_path)
    assert m.get_session("sess-fail") is None
    m.close()

    def working(args, prompt):
        assert "port 9090" in prompt
        return json.dumps({"structured_output": {"operations": [
            {"action": "add", "subject": "my-app", "attribute": "port", "value": "9090", "project": "my-app"},
        ]}})

    hook.after_answer(event, db=db_path, background=False, curator=Curator(runner=working))
    m = MemoryDB(db_path)
    assert m.current("my-app", "port", project="my-app")["value"] == "9090"
    assert m.get_session("sess-fail")["byte_offset"] > 0
    m.close()


def test_post_tool_use_catches_bash_versions_and_watched_file_edits(db, tmp_path):
    path, repo = db
    ev = {"cwd": repo, "tool_name": "Bash", "tool_input": {"command": "node -v"}, "tool_response": {"stdout": "v22.1.0\n", "stderr": ""}}
    out = hook.tool_output(json.dumps(ev), db=path)
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "node_version = 22.1.0" in ctx

    ev_known = {"cwd": repo, "tool_name": "Bash", "tool_input": {"command": "python --version"}, "tool_response": {"stdout": "Python 3.12\n", "stderr": ""}}
    assert hook.tool_output(json.dumps(ev_known), db=path) == ""

    cfg = Path(repo) / ".python-version"
    cfg.write_text("3.12\n")
    m = MemoryDB(path)
    m.apply_op({"action": "add", "subject": "shop", "attribute": "python_version", "value": "3.12", "project": "client-shop", "source": "file", "origin": "file", "from_file": str(cfg), "learned_at": "2026-08-05"})
    m.close()

    cfg.write_text("3.13\n")
    ev_edit = {"cwd": repo, "tool_name": "Edit", "tool_input": {"file_path": str(cfg)}, "tool_response": {}}
    out_edit = hook.tool_output(json.dumps(ev_edit), db=path)
    assert "shop.python_version" in out_edit and "stale" in out_edit


def test_hooks_short_circuit_inside_curator_and_cap_locked_bg_sync(db, tmp_path, monkeypatch):
    from memorymesh import cli, sync

    path, repo = db
    monkeypatch.setenv("MEMORYMESH_IN_CURATOR", "1")
    assert hook.session_start(json.dumps({"cwd": repo}), db=path) == ""
    assert hook.prompt(json.dumps({"cwd": repo, "prompt": "staging database port"}), db=path) == ""
    assert hook.tool_output(json.dumps({"cwd": repo, "tool_name": "Bash", "tool_input": {"command": "node -v"}, "tool_response": "v22.0.0"}), db=path) == ""
    assert hook.main("prompt") == 0
    monkeypatch.delenv("MEMORYMESH_IN_CURATOR")

    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / "mm-home"))
    monkeypatch.setattr(hook, "find_claude", lambda: "/usr/bin/claude")
    spawned = []
    monkeypatch.setattr(hook.subprocess, "Popen", lambda cmd, **kw: spawned.append(cmd))

    with sync.sync_lock() as acquired:
        assert acquired
        assert hook._maybe_spawn_bg_sync(path, "client-shop") is False
        assert cli.main(["sync", "--db", path, "--quiet"]) == 0
    assert spawned == []

    assert hook._maybe_spawn_bg_sync(path, "client-shop") is True
    assert "--limit" in spawned[0] and str(hook.BG_SYNC_LIMIT) in spawned[0]
    assert hook._maybe_spawn_bg_sync(path, "client-shop") is False
