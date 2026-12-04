"""Ask the model of the agent the user already runs, with no API key.

MemoryMesh never holds a key of its own. The two optional steps that need a
language model, reading free-text notes (``extract.py``) and the eval's model
judge (``judge.py``), go through the ``claude`` command the user is signed in
to, the same model their Claude Code sessions use.

Each call runs ``claude -p`` with no tools, no MCP servers and no settings, so
the user's hooks (MemoryMesh's own included) don't fire and nothing is written
to their memory, and from a temporary folder so no project's CLAUDE.md is read.
The prompt goes in on stdin and the answer comes back as JSON checked against
a schema.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, Optional

Runner = Callable[[list[str], str], str]


class AgentModelError(RuntimeError):
    pass


@dataclass
class Answer:
    output: dict
    cost_usd: float = 0.0
    model: str = ""


def _run(args: list[str], prompt: str, timeout: float = 900) -> str:
    if shutil.which(args[0]) is None:
        raise AgentModelError("this needs Claude Code's 'claude' command on PATH, signed in")
    try:
        done = subprocess.run(args, input=prompt, capture_output=True, text=True,
                              timeout=timeout, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired as e:
        raise AgentModelError(f"claude did not answer within {timeout:.0f} seconds") from e
    if done.returncode != 0 and not done.stdout.strip():
        raise AgentModelError(f"claude exited with {done.returncode}: {done.stderr.strip()[:300]}")
    return done.stdout


def ask(system: str, prompt: str, schema: dict, model: Optional[str] = None,
        effort: Optional[str] = None, runner: Optional[Runner] = None) -> Answer:
    """One question to the signed-in Claude Code model; returns JSON matching ``schema``."""
    args = ["claude", "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
            "--system-prompt", system, "--tools", "", "--no-session-persistence",
            "--setting-sources", "", "--strict-mcp-config"]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    raw = (runner or _run)(args, prompt)
    try:
        reply = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AgentModelError(f"claude returned something other than JSON: {raw[:200]!r}") from e
    if reply.get("is_error"):
        raise AgentModelError(f"claude reported an error: {str(reply.get('result'))[:300]}")
    output = reply.get("structured_output")
    if not isinstance(output, dict):
        raise AgentModelError(f"claude gave no structured answer (stop_reason={reply.get('stop_reason')})")
    used = list((reply.get("modelUsage") or {}).keys())
    return Answer(output, float(reply.get("total_cost_usd") or 0.0), ", ".join(used))
