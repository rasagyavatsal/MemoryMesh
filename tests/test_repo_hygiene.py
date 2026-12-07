"""Mechanically enforced repository invariants: commits, README hygiene, workflows, and type parity."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import get_args

import pytest

from memorymesh import curator, db, mcp_server
from scripts.check_commit_msg import validate_message

ROOT = Path(__file__).resolve().parent.parent
_FENCE = re.compile(r"```.*?```", re.DOTALL)
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$", re.M)
_TREE_CHARS = re.compile(r"[├└│]──")
_LIST_LINE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")


def _strip_fences(text: str) -> str:
    return _FENCE.sub("", text)


def _max_consecutive_list_items(text: str) -> int:
    best = cur = 0
    for line in _strip_fences(text).splitlines():
        if _LIST_LINE.match(line):
            cur += 1
            best = max(best, cur)
        elif line.strip():
            cur = 0
    return best


def test_conventional_commit_validator_and_hook():
    for ok in (
        "feat: add timeline diff command",
        "fix(db): preserve project on replace",
        "refactor!: drop legacy rule modules",
        "chore(ci): add ruff and pytest workflow\n\nBody details here.",
        "revert: restore comments",
    ):
        assert validate_message(ok) == []

    for bad in (
        "",
        "Update README",
        "FEAT: uppercase type",
        "feat:missing space",
        "fix:",
        "feat: valid subject\nmissing blank line before body",
        "fix: " + "a" * 100,
    ):
        assert validate_message(bad)

    assert validate_message("Merge pull request #57 from foo/bar", allow_merge=True) == []
    hook = ROOT / ".githooks" / "commit-msg"
    assert hook.is_file() and os.access(hook, os.X_OK)


@pytest.mark.parametrize("rel", ("README.md", "exploratory/README.md"))
def test_readmes_stay_plain_prose(rel: str):
    path = ROOT / rel
    if not path.exists():
        pytest.skip(f"{rel} not present")
    prose = _strip_fences(path.read_text(encoding="utf-8"))
    assert not _TABLE_SEP.search(prose), f"{rel} must not contain Markdown tables"
    assert not _TREE_CHARS.search(prose), f"{rel} must not contain ASCII file trees"
    assert _max_consecutive_list_items(prose) <= 3, f"{rel} must not contain long lists"
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", prose):
        if target.startswith(("http://", "https://", "#")):
            continue
        assert (path.parent / target.split("#", 1)[0]).exists(), f"broken link {target!r} in {rel}"


def test_readme_python_example_executes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", readme, re.DOTALL)
    if not blocks:
        return
    replies = iter([
        {
            "summary": "",
            "open_tasks": [],
            "operations": [{
                "action": "add", "subject": "server-a", "attribute": "python_version",
                "value": "3.12", "project": "infra", "source": "user",
                "valid_from": "2026-07-01",
            }],
        }
    ])
    fake_runner = lambda args, prompt: json.dumps({
        "structured_output": next(replies), "total_cost_usd": 0.0, "modelUsage": {"mock": {}},
    })

    def _open_mem(_path=":memory:"):
        return db.MemoryDB(":memory:")

    def _make_curator():
        return curator.Curator(runner=fake_runner)

    ns: dict = {}
    code = blocks[0].replace('MemoryDB("memory.db")', "_open_mem()").replace("Curator()", "_make_curator()")
    code = code.replace("sync_all(db, curator)", "None")
    exec(code, {"_open_mem": _open_mem, "_make_curator": _make_curator}, ns)
    assert ns["db"].current("server-a", "python_version", project="infra")["value"] == "3.12"


def test_e2e_workflow_is_manual_dispatch_only():
    text = (ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    on_block = re.search(r"^on:\s*\n((?:[ \t]+.*\n|\n)*)", text, re.M)
    assert on_block is not None
    triggers = re.findall(r"^  ([a-z_]+):", on_block.group(1), re.M)
    assert triggers == ["workflow_dispatch"], f"e2e.yml must stay manual-only, got {triggers}"


def test_graph_op_types_and_constants_stay_in_sync():
    curator_actions = get_args(curator.GraphOp.model_fields["action"].annotation)
    mcp_actions = get_args(mcp_server.ActionName)
    assert db.VALID_ACTIONS == curator_actions == mcp_actions

    curator_origins = get_args(curator.GraphOp.model_fields["origin"].annotation)
    mcp_origins = get_args(mcp_server.OriginName)
    assert tuple(db.ORIGIN_CONFIDENCE) == get_args(db.OriginName) == curator_origins == mcp_origins
    assert f"{db.TRUST_MARGIN:.2f}" in curator.SYSTEM_PROMPT


def test_no_stale_eval_reports_with_removed_flags():
    for md in (ROOT / "eval").glob("*.md"):
        text = md.read_text(encoding="utf-8")
        assert "--judge" not in text and "--full" not in text, f"stale eval report: {md.name}"


def test_explore_skill_matches_run_sh():
    """The explore skill is only a playbook; run.sh enforces the rules, so the two must name the same commands."""
    run_sh = (ROOT / "exploratory" / "run.sh").read_text(encoding="utf-8")
    offered = re.search(r'^EXPLORE_COMMANDS="([^"]+)"', run_sh, re.M)
    assert offered, "exploratory/run.sh must define EXPLORE_COMMANDS"
    commands = set(offered.group(1).split())
    assert re.search(r"^\s+start\) explore_start\b", run_sh, re.M), "run.sh has no case for start"
    for cmd in commands - {"start"}:
        assert re.search(rf"^\s+{cmd}\) explore_{cmd}\b", run_sh, re.M), f"run.sh has no case for {cmd}"

    remote = (ROOT / "exploratory" / "remote.sh").read_text(encoding="utf-8")
    forwarded = re.search(r"^  ([a-z|]+)\)\n", remote, re.M)
    assert forwarded and set(forwarded.group(1).split("|")) == commands - {"start"}, \
        "remote.sh must forward exactly the run commands to the run's own run.sh"

    skill = (ROOT / ".claude" / "skills" / "explore" / "SKILL.md").read_text(encoding="utf-8")
    assert re.match(r"---\nname: explore\ndescription: .+\n---\n", skill), "explore skill needs name and description"
    named = set(re.findall(r"remote\.sh ([a-z]+) (?:RUN|\[RUN\]|\d)", skill))
    assert named <= commands, f"the skill names run commands run.sh lacks: {named - commands}"
    assert commands <= named, f"the skill never shows these run commands: {commands - named}"
    assert (ROOT / "exploratory" / "box.py").stat().st_mode & 0o111, "exploratory/box.py must be executable"
