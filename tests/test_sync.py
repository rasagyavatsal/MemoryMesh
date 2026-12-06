"""Tests for incremental ~/.claude session auto-extraction (memorymesh.sync)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from memorymesh.curator import Curator
from memorymesh.db import MemoryDB
from memorymesh.sync import discover_transcripts, read_transcript_delta, sync_all, sync_transcript


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _runner_from_script(script: list[dict]):
    calls: list[str] = []
    it = iter(script)

    def run(args: list[str], prompt: str) -> str:
        calls.append(prompt)
        return json.dumps({"structured_output": next(it), "total_cost_usd": 0.001, "modelUsage": {"haiku": {}}})

    return run, calls


def test_sync_all_orders_oldest_first_and_checkpoints_bytes(tmp_path):
    claude_dir = tmp_path / ".claude"
    proj_cwd = "/Users/demo/code/shop-api"

    # Older session (June)
    s1 = claude_dir / "projects" / "shop" / "sess-june.jsonl"
    _write_jsonl(s1, [
        {"type": "user", "cwd": proj_cwd, "timestamp": "2026-06-01T10:00:00Z", "message": {"content": "The shop API runs on port 8000."}},
        {"type": "assistant", "cwd": proj_cwd, "timestamp": "2026-06-01T10:01:00Z", "message": {"content": "Got it, port 8000."}},
    ])
    # Newer session (July)
    s2 = claude_dir / "projects" / "shop" / "sess-july.jsonl"
    _write_jsonl(s2, [
        {"type": "custom-title", "customTitle": "Port migration"},
        {"type": "user", "cwd": proj_cwd, "timestamp": "2026-07-01T10:00:00Z", "message": {"content": "We moved shop API to port 9000."}},
        {"type": "assistant", "cwd": proj_cwd, "timestamp": "2026-07-01T10:01:00Z", "message": {"content": "Updated to 9000."}},
    ])
    # Claude memory markdown file
    md = claude_dir / "projects" / "shop" / "memory" / "notes.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("Deploy branch is main.\n", encoding="utf-8")

    # Temporary-folder session should be skipped automatically
    tmp_sess = claude_dir / "projects" / "scratch" / "sess-tmp.jsonl"
    _write_jsonl(tmp_sess, [
        {"type": "user", "cwd": "/tmp/scratch-test", "timestamp": "2026-07-02T10:00:00Z", "message": {"content": "Throwaway test"}},
    ])

    found = discover_transcripts(claude_dir=claude_dir)
    assert [f["session_id"] for f in found] == ["sess-june", "sess-july"]

    runner, calls = _runner_from_script([
        {
            "summary": "Configured shop API on port 8000.",
            "open_tasks": [],
            "operations": [{"action": "add", "subject": "api", "attribute": "port", "value": "8000", "project": "shop-api", "source": "user", "origin": "user", "confidence": 0.85, "valid_from": "2026-06-01"}],
        },
        {
            "summary": "Migrated shop API to port 9000.",
            "open_tasks": ["Update nginx proxy"],
            "operations": [{"action": "replace", "target_id": "m1", "subject": "api", "attribute": "port", "value": "9000", "project": "shop-api", "source": "user", "origin": "user", "confidence": 0.85, "valid_from": "2026-07-01"}],
        },
        {
            "summary": "Recorded deploy branch from Claude memory.",
            "open_tasks": [],
            "operations": [{"action": "add", "subject": "repo", "attribute": "deploy_branch", "value": "main", "project": "shop-api", "source": "claude-memory", "origin": "file", "confidence": 0.85}],
        },
    ])
    db = MemoryDB(":memory:")
    curator = Curator(runner=runner)

    res = sync_all(db, curator, claude_dir=claude_dir)
    assert res["synced"] == 3
    assert res["facts"] == 3
    assert len(calls) == 3

    # Chronological bitemporal result works cleanly
    assert db.current("api", "port", project="shop-api")["value"] == "9000"
    assert db.as_of("api", "port", "2026-06-15", project="shop-api")["value"] == "8000"
    assert db.current("repo", "deploy_branch", project="shop-api")["value"] == "main"

    # Re-running sync does ZERO LLM calls because byte_offsets match
    res2 = sync_all(db, curator, claude_dir=claude_dir)
    assert res2["synced"] == 0
    assert res2["skipped"] == 3
    assert len(calls) == 3

    # Appending one new turn to sess-july only reads the new bytes!
    with s2.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "cwd": proj_cwd, "timestamp": "2026-07-02T12:00:00Z", "message": {"content": "Also we use Postgres 16."}}) + "\n")
    os.utime(s2, (s2.stat().st_atime + 10, s2.stat().st_mtime + 10))

    runner2, calls2 = _runner_from_script([
        {
            "summary": "Added Postgres 16.",
            "open_tasks": [],
            "operations": [{"action": "add", "subject": "db", "attribute": "engine", "value": "Postgres 16", "project": "shop-api", "source": "user", "origin": "user", "confidence": 0.85}],
        },
    ])
    res3 = sync_transcript(db, Curator(runner=runner2), s2, project="shop-api")
    assert res3["status"] == "synced"
    assert res3["facts"] == 1
    assert "moved shop API to port 9000" not in calls2[0]
    assert "Postgres 16" in calls2[0]
    assert db.current("db", "engine", project="shop-api")["value"] == "Postgres 16"


def test_read_transcript_delta_redacts_secrets_and_filters_noise(tmp_path):
    p = tmp_path / "s.jsonl"
    _write_jsonl(p, [
        {"type": "user", "timestamp": "2026-06-01T10:00:00Z", "isMeta": True, "message": {"content": "ignore meta"}},
        {"type": "user", "timestamp": "2026-06-01T10:01:00Z", "message": {"content": "<system-reminder>noise</system-reminder>My key is sk_live_1234567890abcdef1234"}},
        {"type": "user", "timestamp": "2026-06-01T10:02:00Z", "message": {"content": "/memorymesh all"}},
    ])
    delta = read_transcript_delta(p)
    assert len(delta["turns"]) == 1
    assert "sk_live_" not in delta["turns"][0]["text"]
    assert "[secret removed]" in delta["turns"][0]["text"]
    assert "noise" not in delta["turns"][0]["text"]
