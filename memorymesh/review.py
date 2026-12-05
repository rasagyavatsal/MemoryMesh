"""Interactive terminal review for open disputes, stale facts, and old unconfirmed facts."""

from __future__ import annotations

from collections.abc import Callable

from . import paths
from .db import MemoryDB

REVIEW_AFTER_DAYS = 90
SECTIONS = (
    ("questions", "Open disputes, oldest first"),
    ("stale", "Stale facts"),
    ("unconfirmed", "Facts unconfirmed for {days:g}+ days"),
)


class Quit(Exception):
    pass


def _tag(project: str) -> str:
    return f"[{project}] " if project else ""


def _items(found: dict) -> list[tuple[str, str, dict]]:
    out = []
    for sec, _ in SECTIONS:
        for item in found[sec]:
            key = f"q:{item['id']}" if sec == "questions" else f"{sec}:{item['memory_id']}"
            out.append((sec, key, item))
    return out


def describe(section: str, item: dict) -> list[str]:
    if section == "questions":
        return [
            f"#{item['id']} {_tag(item['project'])}{item['question']} (open since {item['created_at'][:10]})",
            *(
                f"  {n}) {o['value']} (from {', '.join(s['source'] for s in o['sources'])})"
                for n, o in enumerate(item["options"], 1)
            ),
        ]
    srcs = ", ".join(s["source"] for s in item.get("sources") or [])
    ctx = f" ({item['context']})" if item.get("context") else ""
    lines = [
        f"{_tag(item['project'])}{item['subject']}.{item['attribute']}{ctx} = {item['value']}",
        f"  from {srcs or 'unknown'}, recorded {item['recorded_at'][:10]}",
    ]
    if section == "stale" and item.get("reason"):
        lines.append(f"  {item['reason']}")
    return lines


def run(
    db: MemoryDB,
    project: str | None = None,
    unconfirmed_days: float = REVIEW_AFTER_DAYS,
    *,
    list_only: bool = False,
    ask: Callable[[str], str] | None = None,
    say: Callable[[str], None] = print,
) -> dict[str, int]:
    ask_fn = ask or input

    def asker(prompt_text: str, choices: set[str] | None = None) -> str:
        while True:
            try:
                ans = ask_fn(prompt_text).strip()
            except (EOFError, KeyboardInterrupt):
                raise Quit from None
            if ans.lower() in ("q", "quit"):
                raise Quit
            if choices is None or ans.lower() in choices:
                return ans.lower() if choices is not None else ans

    found = db.review_items(project, unconfirmed_days)
    where = f"project '{project}' and global facts" if project else ("global facts" if project == "" else "every project")
    all_items = _items(found)
    if not all_items:
        say(f"Nothing to review in {where}.")
        return {"answered": 0, "skipped": 0, "items": 0}

    if list_only:
        for sec, title in SECTIONS:
            if group := found[sec]:
                say(f"{title.format(days=found['unconfirmed_days'])} ({len(group)}):")
                for item in group:
                    for line in describe(sec, item):
                        say("  " + line)
                say("")
        say(f"{len(all_items)} to review in {where}. Run `memorymesh review` to go through them.")
        return {"answered": 0, "skipped": 0, "items": len(all_items)}

    say(f"{len(all_items)} to review in {where}. Answer each, Enter to skip, q to stop.")
    seen, answered, skipped = set(), 0, 0
    try:
        while pending := [x for x in _items(found) if x[1] not in seen]:
            section, key, item = pending[0]
            seen.add(key)
            say("\n" + "\n".join(describe(section, item)))
            try:
                done = _handle(section, db, item, asker, say)
            except ValueError as e:
                say(f"Not changed: {e}")
                done = False
            if done:
                answered += 1
                found = db.review_items(project, unconfirmed_days)
            else:
                skipped += 1
    except Quit:
        pass
    say(f"\nAnswered {answered}, skipped {skipped}.")
    return {"answered": answered, "skipped": skipped, "items": len(seen)}


def _handle(section: str, db: MemoryDB, item: dict, ask, say) -> bool:
    if section == "questions":
        n = len(item["options"])
        a = ask(f"Which is right? 1-{n}, Enter to skip: ", {str(i) for i in range(1, n + 1)} | {""})
        if not a:
            return False
        mode = ask("Were the others [w]rong, or true before and since [c]hanged? ", {"w", "c"})
        res = db.resolve_question(item["id"], item["options"][int(a) - 1]["memory_id"], "correct" if mode == "w" else "changed")
        say(res["reason"])
        return True

    a = ask("Is it still true? [y]es, [c]hanged, [n]o (retract), Enter to skip: ", {"y", "c", "n", ""})
    if not a:
        return False
    if a == "y":
        from_file = item.get("from_file") or ""
        op = {
            "action": "reinforce", "target_id": item["memory_id"], "value": item["value"],
            "source": "user", "origin": "user", "confidence": 0.85,
            "reason": "Re-confirmed by user during review.",
            **({"from_file": from_file} if from_file and paths.fingerprint(from_file) else {}),
        }
        say(db.apply_op(op)["reason"])
        return True
    if a == "c":
        val = ask("What is it now? ")
        if not val:
            return False
        op = {
            "action": "replace", "target_id": item["memory_id"], "value": val,
            "source": "user", "origin": "user", "confidence": 0.85,
            "reason": "Updated by user during review.",
        }
        say(db.apply_op(op)["reason"])
        return True
    res = db.apply_op({
        "action": "retract", "target_id": item["memory_id"],
        "source": "user", "origin": "user", "confidence": 0.85,
        "reason": "Retracted by user during review.",
    })
    say(res["reason"])
    return True
