"""Optional Claude Code CLI runner and structured free-text fact extraction."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

Runner = Callable[[list[str], str], str]


class AgentModelError(RuntimeError):
    pass


class ExtractionError(RuntimeError):
    pass


@dataclass
class Answer:
    output: dict
    cost_usd: float = 0.0
    model: str = ""


def _run_claude(args: list[str], prompt: str, timeout: float = 900) -> str:
    if shutil.which(args[0]) is None:
        raise AgentModelError("this needs Claude Code's 'claude' command on PATH, signed in")
    try:
        done = subprocess.run(args, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired as e:
        raise AgentModelError(f"claude did not answer within {timeout:.0f} seconds") from e
    if done.returncode != 0 and not done.stdout.strip():
        raise AgentModelError(f"claude exited with {done.returncode}: {done.stderr.strip()[:300]}")
    return done.stdout


def ask(system: str, prompt: str, schema: dict, model: str | None = None,
        effort: str | None = None, runner: Runner | None = None) -> Answer:
    args = ["claude", "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
            "--system-prompt", system, "--tools", "", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config"]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    raw = (runner or _run_claude)(args, prompt)
    try:
        reply = json.loads(raw)
    except json.JSONDecodeError as e:
        raise AgentModelError(f"claude returned something other than JSON: {raw[:200]!r}") from e
    if reply.get("is_error"):
        raise AgentModelError(f"claude reported an error: {str(reply.get('result'))[:300]}")
    if not isinstance(output := reply.get("structured_output"), dict):
        raise AgentModelError(f"claude gave no structured answer (stop_reason={reply.get('stop_reason')})")
    return Answer(output, float(reply.get("total_cost_usd") or 0.0), ", ".join((reply.get("modelUsage") or {}).keys()))


class ExtractedDependency(BaseModel):
    subject: str
    attribute: str


class ExtractedFact(BaseModel):
    subject: str
    attribute: str
    value: str | None
    context: str
    valid_from: str | None
    valid_to: str | None
    certainty: float
    op: Literal["assert", "retract"]
    kind: Literal["change", "correction", "unknown"]
    derived_from: str | None
    multi_valued: bool
    quote: str
    depends_on: list[ExtractedDependency]


class Extraction(BaseModel):
    facts: list[ExtractedFact]


SYSTEM_PROMPT = (
    "Extract atomic facts from engineering notes for a long-term memory system. Output one entry per fact: "
    "subject (short lowercase slug, reusing known vocabulary), attribute (snake_case, reusing known names), "
    "value (as stated without the attribute name; null only for broad retractions), context (scope or ''), "
    "valid_from/valid_to (ISO dates resolved against note date when stated, else null), certainty (1.0 plain, lower hedged), "
    "op ('retract' or 'assert'), kind ('change', 'correction', or 'unknown'; do not guess), derived_from (origin if copied, else null), "
    "multi_valued (true for set-like attributes), quote (shortest supporting span), depends_on (prerequisite facts). Skip opinions."
)


def extract_facts(text: str, note_date: str | None = None, vocabulary: dict | None = None,
                  runner: Runner | None = None) -> list[dict]:
    vocab = vocabulary or {}
    user = (f"Note date: {note_date or 'unknown'}\n"
            f"Known subjects: {', '.join(vocab.get('subjects', [])) or '(none yet)'}\n"
            f"Known attributes: {', '.join(vocab.get('attributes', [])) or '(none yet)'}\n\n<note>\n{text}\n</note>")
    try:
        parsed = Extraction.model_validate(ask(SYSTEM_PROMPT, user, Extraction.model_json_schema(), runner=runner).output)
    except (AgentModelError, ValidationError) as e:
        raise ExtractionError(str(e)) from e
    return [{**f.model_dump(), "depends_on": [dict(x) for x in f.model_dump()["depends_on"]]} for f in parsed.facts]
