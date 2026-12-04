"""Optional: turn free text into structured observations with Claude.

The core of MemoryMesh never needs a model: observations can be supplied as
structured JSON, and in normal use the agent writing to memory is itself the
model that reads the text. This module is for reading notes without an agent
in the loop, which only the demo's ``--claude`` option does.

Design decisions
----------------
* **No API key.** The note goes to the model of the Claude Code the user is
  signed in to, through ``agent_model.ask``.
* **Extraction only, no judging.** Claude turns text into candidate facts;
  the deterministic conflict engine decides what they do to memory. The model
  never sees or edits stored beliefs, so its mistakes cannot silently
  overwrite good data, and decisions stay reproducible and explainable.
* **Structured output.** The answer is checked against the ``Extraction``
  schema, so there is no parsing of model prose.
* **Shared vocabulary.** Existing subject/attribute names are passed in, so
  the model reuses ``server-a`` / ``python_version`` instead of inventing a
  new spelling that would dodge conflict detection.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ValidationError

from .agent_model import AgentModelError, Runner, ask


class ExtractedDependency(BaseModel):
    subject: str
    attribute: str


class ExtractedFact(BaseModel):
    subject: str
    attribute: str
    value: Optional[str]
    context: str
    valid_from: Optional[str]
    valid_to: Optional[str]
    certainty: float
    op: Literal["assert", "retract"]
    kind: Literal["change", "correction", "unknown"]
    derived_from: Optional[str]
    multi_valued: bool
    quote: str
    depends_on: list[ExtractedDependency]


class Extraction(BaseModel):
    facts: list[ExtractedFact]


class ExtractionError(RuntimeError):
    pass


SYSTEM_PROMPT = """You extract atomic facts from engineering notes for a long-term memory system.

For each fact, output one entry:
- subject: the thing described, as a short lowercase slug (e.g. "server-a", "payments-db").
  Reuse a name from the known vocabulary whenever the text refers to the same thing.
- attribute: a snake_case property name (e.g. "python_version", "on_call", "deploy_freeze_day").
  Reuse known attribute names when they fit.
- value: the value as stated, without the attribute name (e.g. "3.12", not "Python 3.12").
  Use null only for a retraction that withdraws every value.
- context: an environment or scope if the fact only holds there ("staging", "prod"); "" if global.
- valid_from / valid_to: ISO dates (YYYY-MM-DD) only when the text says when the fact started
  or stopped being true. Resolve relative dates against the note's date. Otherwise null.
- certainty: 1.0 for plain statements; lower for hedged ones ("I think" ~0.6, "maybe" ~0.4).
- op: "retract" when the text withdraws or corrects an earlier claim ("ignore what I said about X",
  "that was wrong"); otherwise "assert".
- kind: "change" when the text says the value changed ("we upgraded to", "is now", "moved to"),
  "correction" when it says an earlier value was wrong ("actually", "that was a typo", "has always
  been"), "unknown" when it says neither. Do not guess; "unknown" makes the memory ask.
- derived_from: where the note says the claim comes from when it is passing it on ("per the 2025
  org chart", "from the vendor's status page"), as a short name or URL; otherwise null.
- multi_valued: true when the attribute naturally holds several values at once (services a
  server runs, members of a team, tags); false for attributes with one value at a time.
- quote: the shortest span of the text that supports the fact.
- depends_on: other facts this one is only true because of (e.g. "billing-worker is compatible"
  depends on server-a's python_version). Empty list if none.

Extract only facts about the state of systems, people and processes. Skip opinions and chatter.
"""


def extract_facts(text: str, note_date: Optional[str] = None,
                  vocabulary: Optional[dict] = None, runner: Optional[Runner] = None) -> list[dict]:
    """Return a list of observation dicts (without source/learned_at) extracted from ``text``."""
    vocab = vocabulary or {}
    user = (
        f"Note date: {note_date or 'unknown'}\n"
        f"Known subjects: {', '.join(vocab.get('subjects', [])) or '(none yet)'}\n"
        f"Known attributes: {', '.join(vocab.get('attributes', [])) or '(none yet)'}\n\n"
        f"<note>\n{text}\n</note>"
    )
    try:
        answer = ask(SYSTEM_PROMPT, user, Extraction.model_json_schema(), runner=runner)
        parsed = Extraction.model_validate(answer.output)
    except AgentModelError as e:
        raise ExtractionError(str(e)) from e
    except ValidationError as e:
        raise ExtractionError(f"Claude's answer did not match the schema: {e}") from e
    out = []
    for f in parsed.facts:
        d = f.model_dump()
        d["depends_on"] = [dict(x) for x in d["depends_on"]]
        out.append(d)
    return out
