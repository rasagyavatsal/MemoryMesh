"""Spot where Claude's answer disagrees with MemoryMesh, so the Stop hook can append a note for the user.

The check is local and only looks for clear cases: a sentence that names a remembered subject and attribute
and states a value of the same shape (a version, port, region, date) that memory does not hold, or a value
memory keeps only as history. It never edits the answer or the memory; the user decides which is correct.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from .db import LIVE_STATUSES, Memory, MemoryDB

MAX_NOTES = 3
NEAR = 60  # most characters allowed between the attribute's mention and the value the sentence gives it
_GENERIC = set("version name value id type current default primary main number count date url path status level mode".split())
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_HEDGED = re.compile(r"\bdisput|\bconflict|\bunclear\b|\bnot sure\b|\bunsure\b|\beither\b", re.I)


def _words(text: str, sep: str) -> re.Pattern:
    parts = [re.escape(p) for p in text.split(sep) if p]
    return re.compile(r"(?<![a-z0-9])" + r"[\s_-]?".join(parts) + r"s?(?![a-z0-9])", re.I)


def _attribute(attr: str) -> list[re.Pattern]:
    tokens = [t for t in attr.split("_") if t]
    return [_words(t, "_") for t in ([t for t in tokens if t not in _GENERIC] or tokens)]


def _shape(value: str) -> re.Pattern | None:
    """A pattern for values that look like this one: '3.12' -> any d.d, 'eu-west-1' -> any w-w-d. Plain words have no shape."""
    v = value.strip()
    if not v or len(v) > 40 or re.search(r"\s", v) or not re.search(r"\d|[^\w]|_", v):
        return None
    body = "".join(
        r"\d+" if p[0].isdigit() else r"[A-Za-z]+" if p[0].isalpha() else re.escape(p)
        for p in re.findall(r"\d+|[A-Za-z]+|.", v)
    )
    return re.compile(rf"(?<![\w.-]){body}(?!\w|[.-]\w)")


def _norm(value: str) -> str:
    v = value.strip().lower()
    return v[1:] if re.fullmatch(r"v\d.*", v) else v


def _gap(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(0, max(a[0], b[0]) - min(a[1], b[1]))


def _best(rows: list[Memory]) -> Memory:
    return max(rows, key=lambda r: (r.status == "active", r.confidence, r.recorded_at))


def _label(subject: str, attribute: str, context: str) -> str:
    return f"{subject}.{attribute}{' (' + context + ')' if context else ''}"


def _since(r: Memory) -> str:
    src = r.sources[-1].get("source") if r.sources else ""
    return (f" since {r.valid_from[:10]}" if r.valid_from else "") + (f" (from {src})" if src else "")


def _check(sentence: str, subject: str, attribute: str, implicit: bool, live: list[Memory], old: list[Memory]) -> dict[str, Any] | None:
    subj_spans = [m.span() for m in _words(subject, "-").finditer(sentence)]
    if not subj_spans and not implicit:
        return None
    attr_spans = [m.span() for p in _attribute(attribute) for m in p.finditer(sentence)]
    if not attr_spans:
        return None
    named = {r.context for r in live if r.context and _words(r.context, "-").search(sentence)}
    allowed = [r for r in live if not named or r.context in named or not r.context]
    shapes = {s.pattern: s for r in live if (s := _shape(r.value))}
    found = [m for s in shapes.values() for m in s.finditer(sentence)]
    found += [m for r in old for m in re.finditer(rf"(?<![\w.-]){re.escape(r.value)}(?!\w|[.-]\w)", sentence, re.I)]
    found = [
        m for m in found
        if min(_gap(m.span(), a) for a in attr_spans) <= NEAR and not any(_gap(m.span(), s) == 0 for s in subj_spans)
    ]
    if not found:
        return None
    said = {_norm(m.group()) for m in found}
    hold = {_norm(r.value) for r in allowed}
    if said & hold:
        disputed = [r for r in allowed if r.status == "disputed"]
        picked = [r.value for r in disputed if _norm(r.value) in said]
        if picked and {r.value for r in disputed} - set(picked):
            return {"kind": "disputed", "said": picked[0], "memory": sorted({r.value for r in disputed}), "context": disputed[0].context}
        return None
    nearest = min(found, key=lambda m: min(_gap(m.span(), a) for a in attr_spans)).group()
    best = _best(allowed or live)
    old_hit = next((r for r in old if _norm(r.value) == _norm(nearest)), None)
    return {
        "kind": "old_value" if old_hit else "conflict",
        "said": nearest,
        "memory": sorted({r.value for r in allowed or live}),
        "context": best.context,
        "since": _since(best),
        "until": (old_hit.valid_to or "")[:10] if old_hit else "",
    }


def _maybe(lower: str, text: str, sep: str) -> bool:
    """Cheap substring test before any regex: every part of a slug appears somewhere in the answer."""
    return all(p in lower for p in text.split(sep) if p)


def find_conflicts(memory: MemoryDB, answer: str, project: str = "") -> list[dict[str, Any]]:
    """Return up to MAX_NOTES places where `answer` states a value memory disagrees with."""
    if not answer or not answer.strip():
        return []
    lower = answer.lower()
    slots: dict[tuple[str, str, str], list[Memory]] = defaultdict(list)
    subjects: set[str] = set()
    for r in memory._rows_at(None):
        if not _maybe(lower, r.subject, "-"):
            if not (r.project and r.subject == r.project == project):
                continue
        else:
            subjects.add(r.subject)
        if r.project in (project, "") and r.status in (*LIVE_STATUSES, "historical"):
            if any(t in lower for t in [t for t in r.attribute.split("_") if t not in _GENERIC] or r.attribute.split("_")):
                slots[(r.project, r.subject, r.attribute)].append(r)
    if not slots:
        return []
    sentences = [s for s in _SENTENCE.split(answer) if s.strip()]
    # A sentence that names no remembered subject may still be about the project itself ("it serves on port 9000").
    others = [_words(subj, "-") for subj in subjects if subj != project]
    names_one = [any(p.search(s) for p in others) for s in sentences]
    notes: list[dict[str, Any]] = []
    for (proj, subj, attr), rows in slots.items():
        live = [r for r in rows if r.status in LIVE_STATUSES]
        if not live:
            continue
        held = {_norm(r.value) for r in live}
        old = [r for r in rows if r.status == "historical" and _norm(r.value) not in held and len(r.value.strip()) >= 2]
        for s, named in zip(sentences, names_one, strict=True):
            if hit := _check(s, subj, attr, bool(proj) and subj == proj and not named, live, old):
                answered_both = all(re.search(re.escape(v), answer, re.I) for v in hit["memory"])
                if hit["kind"] == "disputed" and (answered_both or _HEDGED.search(answer)):
                    break  # the answer already tells the user memory is unsure
                notes.append({"project": proj, "subject": subj, "attribute": attr, **hit})
                break
        if len(notes) >= MAX_NOTES:
            break
    return notes


def describe(note: dict[str, Any]) -> str:
    what = _label(note["subject"], note["attribute"], note.get("context") or "")
    mem = " or ".join(note["memory"])
    if note["kind"] == "disputed":
        return f"The answer says {what} is {note['said']}, but memory has an open dispute between {mem}."
    if note["kind"] == "old_value":
        until = f" until {note['until']}" if note.get("until") else ""
        return f"The answer says {what} is {note['said']}, but memory has that as the old value{until}; it is now {mem}{note.get('since', '')}."
    return f"The answer says {what} is {note['said']}; memory says {mem}{note.get('since', '')}."


def render(notes: list[dict[str, Any]]) -> str:
    """The note shown to the user under Claude's answer."""
    lines = ["MemoryMesh: this answer disagrees with memory."]
    lines += [f"- {describe(n)}" for n in notes]
    lines.append("Which is correct? Reply and Claude will update memory to match; nothing changes until you say.")
    return "\n".join(lines)
