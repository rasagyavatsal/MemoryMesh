"""Tests for the memorymesh CLI subcommands."""

from __future__ import annotations

import json

from memorymesh import cli
from memorymesh.db import MemoryDB


def test_cli_ui_export_html_and_hidden_plumbing(tmp_path, capsys):
    help_text = cli.build_parser().format_help()
    for cmd in ("install", "ui", "sync", "review", "purge"):
        assert cmd in help_text
    assert "\n    mcp" not in help_text and "\n    hook" not in help_text
    assert cli.build_parser().parse_args(["mcp"]).command == "mcp"
    assert cli.build_parser().parse_args(["mcp", "--client", "desktop"]).client == "desktop"
    assert cli.build_parser().parse_args(["hook", "prompt"]).command == "hook"

    demo_out = tmp_path / "demo.html"
    assert cli.main(["ui", "--demo", "--export", str(demo_out), "--no-open"]) == 0
    assert demo_out.exists() and "server-a" in demo_out.read_text(encoding="utf-8")

    db_path = str(tmp_path / "mem.db")
    db = MemoryDB(db_path)
    db.apply_op({"action": "add", "subject": "api", "attribute": "port", "value": "8000", "source": "user"})
    db.close()

    ui_out = tmp_path / "mem.html"
    assert cli.main(["ui", "--db", db_path, "--export", str(ui_out), "--no-open"]) == 0
    assert ui_out.exists() and "8000" in ui_out.read_text(encoding="utf-8")


def test_cli_purge_and_review(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "mem.db")
    db = MemoryDB(db_path)
    db.apply_op({"action": "add", "subject": "wifi", "attribute": "note", "value": "old-passphrase-123", "source": "user"})
    d1 = db.apply_op({"action": "add", "subject": "shop", "attribute": "launch", "value": "2026-09-01", "source": "pm", "confidence": 0.8})
    db.apply_op({"action": "dispute", "target_id": d1["memory_id"], "value": "2026-09-15", "source": "cto", "confidence": 0.8})
    db.close()

    assert cli.main(["review", "--db", db_path, "--all", "--list"]) == 0
    out = capsys.readouterr().out
    assert "Open disputes" in out and "2026-09-01" in out

    assert cli.main(["purge", "wifi", "note", "--db", db_path, "--yes"]) == 0
    assert "Purged 1 memory" in capsys.readouterr().out


def test_cli_sync_with_mock_curator(tmp_path, monkeypatch, capsys):
    claude_dir = tmp_path / ".claude"
    sess = claude_dir / "projects" / "app" / "s1.jsonl"
    sess.parent.mkdir(parents=True)
    sess.write_text(json.dumps({"type": "user", "cwd": "/Users/demo/code/app", "timestamp": "2026-08-01T10:00:00Z", "message": {"content": "API runs on 8080"}}) + "\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))

    from memorymesh import curator
    monkeypatch.setattr(
        curator, "_run_claude",
        lambda args, prompt, timeout=180: json.dumps({
            "structured_output": {"summary": "API runs on 8080.", "open_tasks": [], "operations": [{"action": "add", "subject": "api", "attribute": "port", "value": "8080", "project": "app", "source": "user", "origin": "user", "confidence": 0.85}]},
            "total_cost_usd": 0.001, "modelUsage": {"haiku": {}},
        }),
    )
    db_path = str(tmp_path / "sync.db")
    assert cli.main(["sync", "--db", db_path]) == 0
    assert "synced 1" in capsys.readouterr().out
    db = MemoryDB(db_path)
    assert db.current("api", "port", project="app")["value"] == "8080"
    db.close()
