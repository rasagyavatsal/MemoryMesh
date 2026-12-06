"""The note MemoryMesh shows under Claude's answer.

Most important first, it lists where the answer disagrees with memory, what a change in the answer
affects, facts memory found for the question that the answer left out, and what memory saved from the
previous exchange. The answer itself is never changed, and nothing in memory changes until the user says.
"""

from __future__ import annotations

import re
from typing import Any

from . import conflicts
from .conflicts import label, mentions_attribute, names
from .db import LIVE_STATUSES, MemoryDB

MAX_POINTS = 4  # disagreements, knock-on effects and left-out facts together; the saved line is extra
MAX_SAVED = 3
SAVED_ACTIONS = {"add", "replace", "modify", "correct", "coexist", "dispute", "historical"}
_CHANGE = re.compile(
    r"\b(?:upgrad|downgrad|chang|switch|migrat|bump|replac|updat|uninstall|remov|renam|mov(?:e|es|ed|ing)\b|set\b)",
    re.I,
)


def _key(d: dict[str, Any]) -> tuple[str, str, str]:
    return (d["project"], d["subject"], d["attribute"])


def affected(memory: MemoryDB, sc: conflicts.Scan, touched: set[tuple[str, str, str]]) -> list[str]:
    """Facts that depend on one the answer changes (or states differently), unless the answer already covers them."""
    keys = set(touched) | {k for k in sc.slots if any(_CHANGE.search(s) for s in sc.about(k))}
    out, seen = [], set()
    for key in sorted(keys):
        ids = [r.memory_id for r in sc.slots.get(key, []) if r.status in LIVE_STATUSES]
        for d in memory._dependents_summary(ids, skip=keys):
            if _key(d) in seen or names(sc.answer, d["subject"]):
                continue
            seen.add(_key(d))
            out.append(
                f"Changing {label(key[1], key[2], '')} affects {label(d['subject'], d['attribute'], d['context'])} = {d['value']}, "
                "which depends on it; re-check it afterwards."
            )
    return out


def missed(sc: conflicts.Scan, recalled: list[dict[str, Any]], skip: set[tuple[str, str, str]]) -> list[str]:
    """Facts memory found for the question that the answer talks around but leaves out."""
    lower = sc.answer.lower()
    out = []
    for h in recalled:
        vals = [str(v) for v in h.get("values") or [] if str(v).strip()]
        if _key(h) in skip or h.get("status") != "active" or not vals or any(v.lower() in lower for v in vals):
            continue
        ctx = h.get("context") or ""
        named = names(sc.answer, h["subject"]) or (ctx and names(sc.answer, ctx)) or (h["project"] and h["subject"] == h["project"])
        if named and mentions_attribute(sc.answer, h["attribute"]):
            out.append(f"Memory also has {label(h['subject'], h['attribute'], ctx)} = {' / '.join(vals)}, which the answer leaves out.")
    return out


def saved_lines(results: list[dict[str, Any]]) -> list[str]:
    """Short 'subject.attribute = value' lines for what the curator stored from a turn."""
    out = []
    for res in results:
        m = res.get("memory")
        if res.get("action") in SAVED_ACTIONS and m:
            line = f"{label(m['subject'], m['attribute'], m['context'])} = {m['value']}"
            out.append(line + (" (disputed; you'll be asked)" if res["action"] == "dispute" else ""))
    return out


def build(
    memory: MemoryDB,
    answer: str,
    project: str = "",
    recalled: list[dict[str, Any]] | None = None,
    saved: list[str] | None = None,
) -> dict[str, Any]:
    sc = conflicts.scan(memory, answer, project)
    found = conflicts.find_conflicts(memory, answer, project, seen=sc) if sc.slots else []
    touched = {_key(c) for c in found}
    points = [f"Disagrees: {conflicts.describe(c)}" for c in found]
    points += affected(memory, sc, touched) if sc.slots else []
    points += missed(sc, recalled or [], touched) if sc.answer.strip() else []
    return {"conflicts": found, "points": points[:MAX_POINTS], "saved": list(dict.fromkeys(saved or []))}


def render(note: dict[str, Any]) -> str:
    """The text shown to the user under the answer, or '' when there is nothing worth saying."""
    lines = [f"- {p}" for p in note["points"]]
    if saved := note["saved"]:
        more = f" and {len(saved) - MAX_SAVED} more" if len(saved) > MAX_SAVED else ""
        lines.append(f"- Saved from your last exchange: {'; '.join(saved[:MAX_SAVED])}{more}.")
    if not lines:
        return ""
    if note["conflicts"]:
        lines.append("Which is correct? Reply and Claude will update memory to match; nothing changes until you say.")
    return "\n".join(["MemoryMesh:", *lines])
