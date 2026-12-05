"""Tests for the SNH '26 demo, offline dashboard exporter, and live HTTP API router."""

from __future__ import annotations

import json

from memorymesh.curator import Curator
from memorymesh.db import MemoryDB
from memorymesh.demo import load_snh_demo
from memorymesh.server import DashboardApp, write_dashboard


def test_snh_demo_covers_all_bitemporal_and_conflict_requirements():
    db = MemoryDB(":memory:")
    out = load_snh_demo(db)
    assert len(out) >= 12

    # 1. Server A Python 3.10 -> 3.12 -> 3.12.4
    assert db.current("server-a", "python_version", project="infra")["value"] == "3.12.4"
    assert db.as_of("server-a", "python_version", "2026-06-15", project="infra")["value"] == "3.10"

    # 2. Dependency staleness cascade
    assert db.current("payments-app", "tests_pass", project="infra")["status"] == "stale"

    # 3. Multi-valued coexistence (nginx + redis)
    assert set(db.current("server-a", "runs", project="infra")["values"]) == {"nginx", "redis"}

    # 4. Context separation (staging vs prod)
    assert db.current("storefront", "deploy_branch", context="staging", project="client-shop")["value"] == "develop"
    assert db.current("storefront", "deploy_branch", context="prod", project="client-shop")["value"] == "main"

    # 5. Late news bitemporal split on Aug 5
    assert db.as_of("shop-db", "primary_region", "2026-08-05", project="client-shop")["value"] == "eu-central-1"
    assert db.believed_at("shop-db", "primary_region", "2026-08-05", project="client-shop")["value"] == "eu-west-1"

    # 6. Weak wiki-draft rejected & open PM/CTO dispute present
    assert db.current("shop-db", "primary_region", project="client-shop")["value"] == "eu-central-1"
    assert len(db.questions("open", project="client-shop")) == 1
    assert len(db.list_sessions()) == 3


def test_offline_dashboard_export_bundles_cytoscape_and_data(tmp_path):
    db = MemoryDB(":memory:")
    load_snh_demo(db)
    out = write_dashboard(db, tmp_path / "demo.html", "SNH '26 demo")
    html = out.read_text(encoding="utf-8")
    assert "__CYTOSCAPE__" not in html and "__MEMORYMESH_DATA__" not in html
    assert "cytoscape" in html.lower()
    assert "server-a" in html and "eu-central-1" in html and "sess-infra-july" in html
    assert (out.stat().st_mode & 0o777) == 0o600


def test_live_dashboard_app_routes(tmp_path):
    claude_dir = tmp_path / ".claude"
    sess = claude_dir / "projects" / "infra" / "s99.jsonl"
    sess.parent.mkdir(parents=True)
    sess.write_text(json.dumps({"type": "user", "cwd": "/Users/demo/code/infra", "timestamp": "2026-08-20T10:00:00Z", "message": {"content": "Redis uses port 6379."}}) + "\n")

    responses = iter([
        {"summary": "Added Redis port.", "open_tasks": [], "operations": [{"action": "add", "subject": "redis", "attribute": "port", "value": "6379", "project": "infra", "source": "user", "origin": "user", "confidence": 0.85}]},
        {"summary": "Synced session s99.", "open_tasks": [], "operations": [{"action": "add", "subject": "redis", "attribute": "maxmemory", "value": "2gb", "project": "infra", "source": "user", "origin": "user", "confidence": 0.85}]},
    ])
    curator = Curator(runner=lambda args, prompt: json.dumps({"structured_output": next(responses), "total_cost_usd": 0.001, "modelUsage": {"haiku": {}}}))
    db = MemoryDB(":memory:")
    app = DashboardApp(db, db_label="test", curator=curator, claude_dir=claude_dir)

    # Load demo via POST /api/demo
    code, _, raw = app.handle("POST", "/api/demo")
    assert code == 200 and json.loads(raw)["loaded"] >= 12

    # Render live HTML
    code, ctype, raw = app.handle("GET", "/")
    assert code == 200 and "text/html" in ctype and b'"live":true' in raw

    # State & bitemporal time-travel query
    code, _, raw = app.handle("GET", "/api/state")
    assert code == 200 and len(json.loads(raw)["sessions"]) == 3

    code, _, raw = app.handle("GET", "/api/query?subject=shop-db&attribute=primary_region&mode=believed_at&date=2026-08-05&project=client-shop")
    assert code == 200 and json.loads(raw)["value"] == "eu-west-1"

    code, _, raw = app.handle("GET", "/api/query?subject=shop-db&attribute=primary_region&mode=as_of&date=2026-08-05&project=client-shop")
    assert code == 200 and json.loads(raw)["value"] == "eu-central-1"

    # Curate free-text note via POST /api/ingest
    code, _, raw = app.handle("POST", "/api/ingest", json.dumps({"note": "Redis listens on 6379", "project": "infra"}).encode())
    assert code == 200 and len(json.loads(raw)["results"]) == 1
    assert db.current("redis", "port", project="infra")["value"] == "6379"

    # Direct structured op & secret refusal
    code, _, _ = app.handle("POST", "/api/ingest", json.dumps({"op": {"action": "add", "subject": "k", "attribute": "secret", "value": "sk_live_1234567890abcdef1234"}}).encode())
    assert code == 400

    # Resolve open dispute via POST /api/resolve
    q = db.questions("open", project="client-shop")[0]
    chosen = q["options"][1]["memory_id"]
    code, _, raw = app.handle("POST", "/api/resolve", json.dumps({"question_id": q["id"], "chosen_id": chosen, "mode": "correct"}).encode())
    assert code == 200 and json.loads(raw)["action"] == "resolve"
    assert db.questions("open", project="client-shop") == []

    # Trigger live ~/.claude/ sync via POST /api/sync
    code, _, raw = app.handle("POST", "/api/sync")
    assert code == 200 and json.loads(raw)["synced"] == 1
    assert db.current("redis", "maxmemory", project="infra")["value"] == "2gb"
