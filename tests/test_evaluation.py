"""Tests for the evaluation harness comparing MemoryMesh against Store->Retrieve baselines."""

from __future__ import annotations

import json

from memorymesh.curator import Curator
from memorymesh.evaluation import (
    AgentMemoryAdapter,
    AppendOnlyBaseline,
    LatestWriteWinsBaseline,
    format_table,
    run_eval,
)


def test_eval_baselines_and_agent_adapter(tmp_path):
    scenarios = {
        "sources": {"terminal": 0.95, "wiki": 0.3},
        "scenarios": [
            {
                "id": "S1", "category": "temporal", "name": "Server A migrates Python 3.10 to 3.12",
                "observations": [
                    {"subject": "server-a", "attribute": "python_version", "value": "3.10", "source": "terminal", "learned_at": "2026-06-01", "valid_from": "2026-06-01"},
                    {"subject": "server-a", "attribute": "python_version", "value": "3.12", "source": "terminal", "learned_at": "2026-07-01", "valid_from": "2026-07-01"},
                ],
                "queries": [
                    {"type": "current", "subject": "server-a", "attribute": "python_version", "expect": {"value": "3.12", "status": "current"}},
                    {"type": "as_of", "subject": "server-a", "attribute": "python_version", "when": "2026-06-15", "expect": {"value": "3.10"}},
                ],
            }
        ],
    }
    p = tmp_path / "sc.json"
    p.write_text(json.dumps(scenarios), encoding="utf-8")

    replies = iter([
        {"summary": "", "open_tasks": [], "operations": [{"action": "add", "subject": "server-a", "attribute": "python_version", "value": "3.10", "source": "terminal", "origin": "tool", "confidence": 0.95, "valid_from": "2026-06-01"}]},
        {"summary": "", "open_tasks": [], "operations": [{"action": "replace", "target_id": "m1", "subject": "server-a", "attribute": "python_version", "value": "3.12", "source": "terminal", "origin": "tool", "confidence": 0.95, "valid_from": "2026-07-01"}]},
    ])
    curator = Curator(runner=lambda args, prompt: json.dumps({"structured_output": next(replies), "total_cost_usd": 0.001, "modelUsage": {"sonnet": {}}}))

    res = run_eval(p, systems={
        "MemoryMesh (Curator)": lambda srcs: AgentMemoryAdapter(srcs, curator),
        "Latest-write-wins": lambda _: LatestWriteWinsBaseline(),
        "Append-only": lambda _: AppendOnlyBaseline(),
    })
    assert res["totals"]["MemoryMesh (Curator)"]["accuracy"] == 1.0
    assert res["totals"]["Latest-write-wins"]["accuracy"] == 0.5
    assert res["totals"]["Append-only"]["accuracy"] == 0.0
    assert "MemoryMesh (Curator)" in format_table(res)
