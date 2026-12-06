"""Tests for the agent-driven Memory Curator (memorymesh.curator)."""

from __future__ import annotations

import json

import pytest

from memorymesh.curator import Curator, CuratorError
from memorymesh.db import MemoryDB


def _fake_runner(responses: list[dict]):
    calls: list[tuple[list[str], str]] = []
    it = iter(responses)

    def run(args: list[str], prompt: str) -> str:
        calls.append((args, prompt))
        out = next(it)
        return json.dumps({"structured_output": out, "total_cost_usd": 0.005, "modelUsage": {"claude-sonnet": {}}})

    return run, calls


def test_curator_adds_replaces_and_handles_coexist():
    db = MemoryDB(":memory:")
    runner, calls = _fake_runner([
        {
            "summary": "Initial server setup",
            "open_tasks": [],
            "operations": [
                {
                    "action": "add", "subject": "server-a", "attribute": "python_version",
                    "value": "3.10", "project": "infra", "source": "terminal", "origin": "tool",
                    "confidence": 0.9, "valid_from": "2026-06-01", "reason": "Observed Python 3.10 on server-a.",
                },
                {
                    "action": "add", "subject": "server-a", "attribute": "runs",
                    "value": "nginx", "project": "infra", "source": "terminal", "origin": "tool",
                    "confidence": 0.9, "reason": "nginx running on server-a.",
                },
            ],
        },
        {
            "summary": "Upgraded Python and added Redis",
            "open_tasks": ["Verify app tests on 3.12"],
            "operations": [
                {
                    "action": "replace", "target_id": "m1", "subject": "server-a", "attribute": "python_version",
                    "value": "3.12", "project": "infra", "source": "terminal", "origin": "tool",
                    "confidence": 0.9, "valid_from": "2026-07-01", "reason": "Server A migrated from 3.10 to 3.12.",
                },
                {
                    "action": "coexist", "subject": "server-a", "attribute": "runs",
                    "value": "redis", "project": "infra", "coexist_with": ["m2"],
                    "source": "terminal", "origin": "tool", "confidence": 0.9,
                    "reason": "Servers run multiple services at once.",
                },
            ],
        },
    ])
    curator = Curator(runner=runner)

    r1 = curator.curate(db, "Server A uses Python 3.10 and runs nginx.", project="infra", date="2026-06-01")
    assert len(r1["results"]) == 2
    assert db.current("server-a", "python_version", project="infra")["value"] == "3.10"

    r2 = curator.curate(db, "Server A migrated to Python 3.12 on July 1 and also runs redis.", project="infra", date="2026-07-05", mode="session")
    assert len(r2["results"]) == 2
    assert r2["open_tasks"] == ["Verify app tests on 3.12"]
    # Second prompt included existing_memories m1 and m2
    assert "m1" in calls[1][1] and "m2" in calls[1][1]

    # Bitemporal check
    assert db.current("server-a", "python_version", project="infra")["value"] == "3.12"
    assert db.as_of("server-a", "python_version", "2026-06-15", project="infra")["value"] == "3.10"
    assert db.as_of("server-a", "python_version", "2026-07-02", project="infra")["value"] == "3.12"
    assert db.believed_at("server-a", "python_version", "2026-07-02", project="infra")["value"] == "3.10"
    assert set(db.current("server-a", "runs", project="infra")["values"]) == {"nginx", "redis"}


def test_curator_redacts_secrets_before_calling_llm_and_skips_secret_ops():
    db = MemoryDB(":memory:")
    runner, calls = _fake_runner([
        {
            "summary": "",
            "open_tasks": [],
            "operations": [
                {
                    "action": "add", "subject": "stripe", "attribute": "api_key",
                    "value": "sk_live_1234567890abcdef1234", "source": "user", "origin": "user", "confidence": 0.8,
                },
                {
                    "action": "add", "subject": "stripe", "attribute": "key_location",
                    "value": "1Password vault", "source": "user", "origin": "user", "confidence": 0.8,
                },
            ],
        },
    ])
    curator = Curator(runner=runner)
    res = curator.curate(db, "My stripe key is sk_live_1234567890abcdef1234, stored in 1Password vault.")
    # Input sent to Claude had the secret redacted before leaving the process
    assert "sk_live_1234567890abcdef1234" not in calls[0][1]
    assert "[secret removed]" in calls[0][1]
    # Even if LLM output included a secret, DB blocked it and still saved the safe op
    assert len(res["skipped"]) == 1
    assert len(res["results"]) == 1
    assert db.current("stripe", "key_location")["value"] == "1Password vault"


def test_curator_error_on_bad_json():
    db = MemoryDB(":memory:")
    curator = Curator(runner=lambda args, prompt: "not json")
    with pytest.raises(CuratorError):
        curator.curate(db, "hello world fact")


def test_run_claude_sets_safe_mode_and_curator_guard(monkeypatch):
    from types import SimpleNamespace

    from memorymesh import curator

    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout='{"structured_output":{}}', stderr="")

    monkeypatch.setattr(curator, "find_claude", lambda: "/usr/bin/claude")
    monkeypatch.setattr(curator.subprocess, "run", fake_run)
    curator._run_claude(["claude", "-p"], "hi")
    assert seen["env"]["CLAUDE_CODE_SAFE_MODE"] == "1"
    assert seen["env"]["MEMORYMESH_IN_CURATOR"] == "1"
