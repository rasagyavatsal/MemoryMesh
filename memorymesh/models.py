"""Core data types and naive ISO-8601 timestamp helpers for MemoryMesh."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from datetime import date, datetime
from enum import Enum
from typing import Any


class Status(str, Enum):
    CURRENT, HISTORICAL, DISPUTED, REJECTED, STALE = "current", "historical", "disputed", "rejected", "stale"


LIVE_STATUSES = (Status.CURRENT, Status.DISPUTED, Status.STALE)


class Action(str, Enum):
    ADD, REINFORCE, REPLACE, MODIFY = "add", "reinforce", "replace", "modify"
    COEXIST, HISTORICAL, REJECT, DISPUTE = "coexist", "historical", "reject", "dispute"
    RETRACT, RESOLVE, RENAME, PURGE = "retract", "resolve", "rename", "purge"


ORIGINS = {"tool": "read from tool output", "user": "stated by the user", "inferred": "inferred by the agent"}


class LinkKind(str, Enum):
    SUPERSEDES, REFINES, CONTRADICTS, COEXISTS, DEPENDS_ON = "supersedes", "refines", "contradicts", "coexists", "depends_on"


def to_ts(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        t = str(value).strip().replace("Z", "")
        dt = datetime.fromisoformat(t + "T00:00:00" if len(t) == 10 else t)
    return dt.replace(tzinfo=None, microsecond=0).isoformat()


def is_day_only(value: Any) -> bool:
    return not isinstance(value, datetime) and (isinstance(value, date) or (isinstance(value, str) and len(value.strip()) == 10))


def now_ts() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def days_between(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 86400


@dataclass
class SlotRef:
    subject: str
    attribute: str
    context: str = ""
    project: str | None = None


@dataclass
class Observation:
    subject: str
    attribute: str
    value: str | None
    source: str
    learned_at: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    context: str = ""
    project: str = ""
    certainty: float = 1.0
    op: str = "assert"
    quote: str = ""
    kind: str = ""
    derived_from: str = ""
    multi_valued: bool = False
    from_file: str = ""
    origin: str = ""
    depends_on: list[SlotRef] = field(default_factory=list)
    subject_norm: str = ""
    attribute_norm: str = ""
    value_norm: str = ""
    trust: float = 0.5
    valid_from_explicit: bool = False
    valid_from_day_only: bool = False
    file_sha256: str = ""
    freshness_days: float | None = None
    observation_id: int | None = None

    @property
    def confidence(self) -> float:
        return round(self.trust * self.certainty, 4)

    @classmethod
    def from_dict(cls, d: dict) -> Observation:
        deps = [SlotRef(**x) if isinstance(x, dict) else x for x in d.get("depends_on") or []]
        strs = {k: d.get(k) or "" for k in ("context", "project", "quote", "kind", "derived_from", "from_file", "origin")}
        return cls(
            subject=d["subject"], attribute=d["attribute"],
            value=None if d.get("value") is None else str(d["value"]),
            source=d.get("source", "unknown"), learned_at=d.get("learned_at"),
            valid_from=d.get("valid_from"), valid_to=d.get("valid_to"),
            certainty=float(d.get("certainty", 1.0)), op=d.get("op", "assert"),
            multi_valued=bool(d.get("multi_valued")), depends_on=deps, **strs)


@dataclass
class Belief:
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
    valid_from: str | None
    valid_to: str | None
    recorded_at: str
    retired_at: str | None
    status: Status
    confidence: float
    sources: list[dict]
    reason: str
    action: str
    observation_id: int | None

    @property
    def project(self) -> str:
        return self.subject_norm.rpartition("/")[0]

    @property
    def last_confirmed(self) -> str:
        return max((s["learned_at"] for s in self.sources if s.get("learned_at")), default=self.recorded_at)

    @classmethod
    def from_row(cls, row) -> Belief:
        d = dict(row)
        d["status"], d["sources"] = Status(d["status"]), json.loads(d["sources"])
        return cls(**d)

    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "value_norm"}
        d["project"], d["status"] = self.project, self.status.value
        return d
