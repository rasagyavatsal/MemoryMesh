"""Core data types for MemoryMesh.

Vocabulary used throughout the code:

* **Observation** - one incoming claim ("Server A runs Python 3.12", said by
  the deploy log on 14 Jul). Observations are immutable input; every one is
  logged so the system's decisions can always be traced back to what it was told.
* **Belief** - what the memory currently holds about one claim. A belief has a
  stable ``belief_id`` and one or more *versions* (rows). Beliefs are never
  edited in place: a change retires the current row and writes a new version.
* **Slot** - (subject, attribute, context). Conflicts are only possible
  between beliefs in the same slot. Dependencies point at slots.
* **Project** - one memory spans all of a person's projects. A fact about a
  project is stored under the subject name ``project/subject``
  (``normalize.scoped``), so its slot includes the project: "api" in two
  projects is two slots and never conflicts. Facts about the person (their
  preferences, their machine) have no project and are global.

Two timelines per belief (this is what "bitemporal" means):

* valid time    ``valid_from`` / ``valid_to``    - when the fact was true in the world
* transaction   ``recorded_at`` / ``retired_at`` - when the memory held this version

With both, we can answer "what was true on date D?" (valid time) separately
from "what did the agent believe at time T?" (transaction time).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Optional


class Status(str, Enum):
    CURRENT = "current"        # best known value right now
    HISTORICAL = "historical"  # was true for a past period, superseded by a change
    DISPUTED = "disputed"      # conflicts with an equally trusted claim; a question is open
    REJECTED = "rejected"      # judged wrong (outweighed, corrected, or retracted)
    STALE = "stale"            # something it depends on, or its file, changed; needs re-confirmation


# Statuses that answer "what is the value now?" - a disputed or stale belief is
# still returned, but flagged, so the agent can hedge or ask instead of guessing.
LIVE_STATUSES = (Status.CURRENT, Status.DISPUTED, Status.STALE)


class Action(str, Enum):
    ADD = "add"                # first claim in this slot
    REINFORCE = "reinforce"    # same value again: add a source, raise confidence
    REPLACE = "replace"        # value changed (old -> historical) or was corrected (old -> rejected)
    MODIFY = "modify"          # more specific value for the same fact (3.12 -> 3.12.4)
    COEXIST = "coexist"        # same subject/attribute but a different context (staging vs prod)
    HISTORICAL = "historical"  # new info about an earlier period; stored as history
    REJECT = "reject"          # contradicts a much more trusted belief about the same time
    DISPUTE = "dispute"        # contradicts an equally trusted belief: ask, don't guess
    RETRACT = "retract"        # a source withdrew a claim
    RESOLVE = "resolve"        # a dispute was settled (by a person or by more evidence)
    RENAME = "rename"          # an alias moved the belief to its canonical subject or attribute
    PURGE = "purge"            # a person had a value removed from memory, history included


# How a claim was obtained, as the agent reports it, in words for results and the
# viewer. A claim without one (stored before origins existed, or not reported) has "".
ORIGINS = {
    "tool": "read from tool output",   # a command's output or a file
    "user": "stated by the user",
    "inferred": "inferred by the agent",
}


class LinkKind(str, Enum):
    SUPERSEDES = "supersedes"      # newer value replaced an older one
    REFINES = "refines"            # more specific value of the same fact
    CONTRADICTS = "contradicts"    # incompatible claims about the same time
    COEXISTS = "coexists"          # same attribute, different context
    DEPENDS_ON = "depends_on"      # dependency (drawn for the graph; stored in its own table)


# ---------------------------------------------------------------------------
# Time helpers. All timestamps are stored as naive ISO-8601 strings
# ("2026-07-14T00:00:00"), so SQLite can compare them lexicographically.
# ---------------------------------------------------------------------------

def to_ts(value: Any) -> Optional[str]:
    """Normalise a date/datetime/ISO string to 'YYYY-MM-DDTHH:MM:SS' (or None)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip().replace("Z", "")
        if len(text) == 10:  # date only
            text += "T00:00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt.replace(microsecond=0).isoformat()


def is_day_only(value: Any) -> bool:
    """True for a bare date ('2026-12-02' or a ``date``), which names a whole day, not a moment."""
    if isinstance(value, datetime):
        return False
    if isinstance(value, date):
        return True
    return isinstance(value, str) and len(value.strip()) == 10


def now_ts() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def days_between(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 86400


@dataclass
class SlotRef:
    """A pointer to a slot, used for dependencies ("this fact depends on X.Y")."""
    subject: str
    attribute: str
    context: str = ""
    project: Optional[str] = None  # None: the dependent's project if the slot is there, else global


@dataclass
class Observation:
    """One incoming claim, before the conflict engine has looked at it."""
    subject: str
    attribute: str
    value: Optional[str]
    source: str
    learned_at: Optional[str] = None        # when the memory was told (transaction time)
    valid_from: Optional[str] = None        # when it became true, if the source said so
    valid_to: Optional[str] = None          # when it stopped being true, if known
    context: str = ""                       # e.g. "staging"; "" means global
    project: str = ""                       # project the fact belongs to; "" for facts about the person
    certainty: float = 1.0                  # the source's own hedging ("I think..." -> 0.6)
    op: str = "assert"                      # "assert" or "retract"
    quote: str = ""                         # original text, for provenance
    kind: str = ""                          # "change", "correction" or "" when the source doesn't say
    derived_from: str = ""                  # where the source copied the claim from, if known
    multi_valued: bool = False              # the attribute holds several values at once
    from_file: str = ""                     # the file the value was read from, if any
    origin: str = ""                        # how it was obtained: a key of ORIGINS, or ""
    depends_on: list[SlotRef] = field(default_factory=list)

    # Filled in by the memory before the engine sees the observation:
    subject_norm: str = ""
    attribute_norm: str = ""
    value_norm: str = ""
    trust: float = 0.5                      # trust of `source` at ingest time
    valid_from_explicit: bool = False       # did the source state a date, or did we assume one?
    valid_from_day_only: bool = False       # did it give only a day, with no time of day?
    file_sha256: str = ""                   # hash of ``from_file`` when it was read
    freshness_days: Optional[float] = None  # the attribute's own freshness window, if it has one
    observation_id: Optional[int] = None

    @property
    def confidence(self) -> float:
        """How much weight this single claim carries."""
        return round(self.trust * self.certainty, 4)

    @classmethod
    def from_dict(cls, d: dict) -> "Observation":
        deps = [SlotRef(**x) if isinstance(x, dict) else x for x in d.get("depends_on", []) or []]
        return cls(
            subject=d["subject"],
            attribute=d["attribute"],
            value=None if d.get("value") is None else str(d["value"]),
            source=d.get("source", "unknown"),
            learned_at=d.get("learned_at"),
            valid_from=d.get("valid_from"),
            valid_to=d.get("valid_to"),
            context=d.get("context", "") or "",
            project=d.get("project", "") or "",
            certainty=float(d.get("certainty", 1.0)),
            op=d.get("op", "assert"),
            quote=d.get("quote", ""),
            kind=d.get("kind") or "",
            derived_from=d.get("derived_from") or "",
            multi_valued=bool(d.get("multi_valued")),
            from_file=d.get("from_file") or "",
            origin=d.get("origin") or "",
            depends_on=deps,
        )


@dataclass
class Belief:
    """One version (row) of a belief, as stored in SQLite."""
    row_id: int
    belief_id: str
    version: int
    subject: str
    attribute: str
    value: str
    subject_norm: str
    attribute_norm: str
    value_norm: str
    context: str
    valid_from: Optional[str]
    valid_to: Optional[str]
    recorded_at: str
    retired_at: Optional[str]
    status: Status
    confidence: float
    sources: list[dict]
    reason: str
    action: str
    observation_id: Optional[int]

    @property
    def project(self) -> str:
        return self.subject_norm.rpartition("/")[0]

    @property
    def last_confirmed(self) -> str:
        """Latest time any source asserted this belief (used for freshness)."""
        times = [s["learned_at"] for s in self.sources if s.get("learned_at")]
        return max(times) if times else self.recorded_at

    @classmethod
    def from_row(cls, row) -> "Belief":
        return cls(
            row_id=row["row_id"], belief_id=row["belief_id"], version=row["version"],
            subject=row["subject"], attribute=row["attribute"], value=row["value"],
            subject_norm=row["subject_norm"], attribute_norm=row["attribute_norm"],
            value_norm=row["value_norm"], context=row["context"],
            valid_from=row["valid_from"], valid_to=row["valid_to"],
            recorded_at=row["recorded_at"], retired_at=row["retired_at"],
            status=Status(row["status"]), confidence=row["confidence"],
            sources=json.loads(row["sources"]), reason=row["reason"],
            action=row["action"], observation_id=row["observation_id"],
        )

    def to_dict(self) -> dict:
        return {
            "row_id": self.row_id, "belief_id": self.belief_id, "version": self.version,
            "subject": self.subject, "attribute": self.attribute, "value": self.value,
            "project": self.project, "subject_norm": self.subject_norm, "attribute_norm": self.attribute_norm,
            "context": self.context, "valid_from": self.valid_from, "valid_to": self.valid_to,
            "recorded_at": self.recorded_at, "retired_at": self.retired_at,
            "status": self.status.value, "confidence": self.confidence,
            "sources": self.sources, "reason": self.reason, "action": self.action,
            "observation_id": self.observation_id,
        }
