"""The note MemoryMesh asks Claude to add under its answer.

It covers where the answer disagrees with memory, what a change in the answer affects, and what memory
saved from the previous exchange. The Stop hook hands
it to Claude, which tells the user in a sentence or two of chat. The answer itself is never changed,
and nothing in memory changes until the user says.
"""

from __future__ import annotations

from typing import Any

from . import conflicts
from .conflicts import CHANGE, label, mentions_attribute, names, short
from .db import LIVE_STATUSES, MemoryDB

MAX_POINTS = 3  # disagreements and knock-on effects together
MAX_SAVED = 3
SAVED_ACTIONS = {"add", "replace", "modify", "correct", "coexist", "dispute", "historical"}


def _key(d: dict[str, Any]) -> tuple[str, str, str]:
    return (d["project"], d["subject"], d["attribute"])


def changed(sc: conflicts.Scan) -> set[tuple[str, str, str]]:
    """Facts the answer proposes or reports changing ("upgrade server-a to Python 3.13").

    The sentence must name the subject and every meaningful word of the attribute, so a passing
    "the plugin updates" doesn't count as changing some fact about the project.
    """
    return {
        k for k in sc.slots
        if any(CHANGE.search(s) and names(s, k[1]) and mentions_attribute(s, k[2], every=True) for s in sc.sentences)
    }


def affected(memory: MemoryDB, sc: conflicts.Scan, keys: set[tuple[str, str, str]]) -> list[str]:
    """Facts that depend on one the answer changes (or states differently), unless the answer already covers them."""
    out, seen = [], set()
    for key in sorted(keys):
        ids = [r.memory_id for r in sc.slots.get(key, []) if r.status in LIVE_STATUSES]
        for d in memory._dependents_summary(ids, skip=keys):
            if _key(d) in seen or names(sc.answer, d["subject"]):
                continue
            seen.add(_key(d))
            out.append(
                f"Changing {label(key[1], key[2], '')} may affect {label(d['subject'], d['attribute'], d['context'])} "
                f"(now {short(d['value'], 40)}), which depends on it."
            )
    return out


def saved_lines(results: list[dict[str, Any]]) -> list[str]:
    """Short names, with a short value, for what the curator stored from a turn."""
    out = []
    for res in results:
        m = res.get("memory")
        if res.get("action") in SAVED_ACTIONS and m:
            line = f"{label(m['subject'], m['attribute'], m['context'])} ({short(m['value'], 40)})"
            out.append(line + (", disputed, so the user will be asked" if res["action"] == "dispute" else ""))
    return out


def build(memory: MemoryDB, answer: str, project: str = "", saved: list[str] | None = None) -> dict[str, Any]:
    sc = conflicts.scan(memory, answer, project)
    found = conflicts.find_conflicts(memory, answer, project, seen=sc) if sc.slots else []
    touched = {_key(c) for c in found} | changed(sc)
    points = [conflicts.describe(c) for c in found]
    points += affected(memory, sc, touched) if touched else []
    return {"conflicts": found, "points": points[:MAX_POINTS], "saved": list(dict.fromkeys(saved or []))}


def render(note: dict[str, Any]) -> str:
    """What the Stop hook hands Claude, or '' when there is nothing to tell the user.

    Facts saved from the previous exchange make a note on their own, so the user hears about every save.
    """
    points, saved = note["points"], note["saved"]
    if not points and not saved:
        return ""
    more = f" and {len(saved) - MAX_SAVED} more" if len(saved) > MAX_SAVED else ""
    saved_text = f"{'; '.join(saved[:MAX_SAVED])}{more}"
    if points:
        lines = ["MemoryMesh checked your answer against the user's memory:", *[f"- {p}" for p in points]]
        if saved:
            lines.append(f"It also saved from the previous exchange: {saved_text}.")
    else:
        lines = [f"MemoryMesh saved to the user's memory from the previous exchange: {saved_text}."]
    ask = (
        " Where your answer and memory disagree, ask which is right. Don't change memory until the user replies; then "
        "update it with update_memory (or resolve_dispute for an open dispute)."
        if note["conflicts"] else ""
    )
    lines.append(
        'Tell the user this under your answer in one or two short, plain sentences starting with "MemoryMesh:". '
        "Use plain names, not internal keys, and don't repeat or redo your answer." + ask
    )
    return "\n".join(lines)
