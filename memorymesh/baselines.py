"""Two simpler memories to compare MemoryMesh against.

Both use the same subject/attribute/value normalisation as MemoryMesh, so the
evaluation measures *conflict handling*, not string matching.

* ``AppendOnlyMemory`` - what most vector-store agent memories do: store every
  claim, retrieve every match. It never loses information, but hands the agent
  all conflicting values at once with no way to tell which is right.
* ``LatestWriteWinsMemory`` - a key-value overwrite: the last write to
  (subject, attribute) is the answer. Simple and often right, but it has no
  history, no context, no notion of trust, and believes whoever spoke last.

They implement the same query methods as MemoryMesh (current / as_of /
believed_at) and return the same answer shape, so the eval treats all three
identically.
"""

from __future__ import annotations

from typing import Optional

from .models import to_ts
from .normalize import normalize_attribute, normalize_subject, normalize_value


def _answer(values: list[str], norms: list[str]) -> dict:
    uniq = list(dict.fromkeys(norms))
    if not values:
        return {"status": "none", "value": None, "values": []}
    # Neither baseline can flag a dispute or staleness; they just report values.
    return {"status": "current", "value": values[-1] if len(uniq) == 1 else None,
            "values": list(dict.fromkeys(values))}


class AppendOnlyMemory:
    name = "append-only"

    def __init__(self):
        self.items: list[dict] = []

    def ingest(self, d: dict) -> None:
        if d.get("op", "assert") != "assert":
            return  # an append-only log has no retraction semantics
        a = normalize_attribute(d["attribute"])
        self.items.append({"s": normalize_subject(d["subject"]), "a": a, "value": str(d["value"]),
                           "v": normalize_value(str(d["value"]), a), "t": to_ts(d.get("learned_at"))})

    def _match(self, subject, attribute, until=None):
        s, a = normalize_subject(subject), normalize_attribute(attribute)
        return [i for i in self.items if i["s"] == s and i["a"] == a and (until is None or i["t"] <= until)]

    def current(self, subject, attribute, context=None) -> dict:
        m = self._match(subject, attribute)
        return _answer([i["value"] for i in m], [i["v"] for i in m])

    def as_of(self, subject, attribute, when, context=None) -> dict:
        return self.current(subject, attribute)  # no valid time: returns everything

    def believed_at(self, subject, attribute, at, context=None, valid_at=None) -> dict:
        m = self._match(subject, attribute, to_ts(at))
        return _answer([i["value"] for i in m], [i["v"] for i in m])


class LatestWriteWinsMemory:
    name = "latest-write-wins"

    def __init__(self):
        self.kv: dict[tuple, dict] = {}
        self.log: list[tuple[str, tuple, Optional[dict]]] = []  # for believed_at replay

    def ingest(self, d: dict) -> None:
        a = normalize_attribute(d["attribute"])
        key = (normalize_subject(d["subject"]), a)
        t = to_ts(d.get("learned_at"))
        if d.get("op", "assert") == "retract":
            self.kv.pop(key, None)
            self.log.append((t, key, None))
            return
        rec = {"value": str(d["value"]), "v": normalize_value(str(d["value"]), a)}
        self.kv[key] = rec
        self.log.append((t, key, rec))

    def current(self, subject, attribute, context=None) -> dict:
        rec = self.kv.get((normalize_subject(subject), normalize_attribute(attribute)))
        return _answer([rec["value"]], [rec["v"]]) if rec else _answer([], [])

    def as_of(self, subject, attribute, when, context=None) -> dict:
        return self.current(subject, attribute)  # no history kept

    def believed_at(self, subject, attribute, at, context=None, valid_at=None) -> dict:
        # LWW could keep a write log; we give it that advantage for replay queries.
        key = (normalize_subject(subject), normalize_attribute(attribute))
        rec = None
        for t, k, r in self.log:
            if t <= to_ts(at) and k == key:
                rec = r
        return _answer([rec["value"]], [rec["v"]]) if rec else _answer([], [])
