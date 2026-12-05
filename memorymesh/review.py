"""Interactive terminal review for MemoryMesh housekeeping."""

from __future__ import annotations

from collections.abc import Callable

from . import paths
from .memory import REVIEW_AFTER_DAYS, MemoryMesh
from .models import now_ts

SOURCE = "user"
SECTIONS = (
    ("subject_aliases", "Subjects that may be two names for one thing"),
    ("aliases", "Attributes that may be two names for one thing"),
    ("multi_valued", "Attributes that may hold several values at once"),
    ("questions", "Open questions, oldest first"),
    ("stale", "Stale facts"),
    ("unconfirmed", "Facts nobody has confirmed in {days:g} days"),
    ("trust", "Sources whose trust has drifted"),
)


class Quit(Exception):
    pass


items = lambda found: [(sec, i["key"] if "key" in i else (f"question:{i['id']}" if sec == "questions" else f"{sec}:{i['belief_id']}"), i) for sec, _ in SECTIONS for i in found[sec]]
_tag = lambda p: f"[{p}] " if p else ""


def describe(section: str, item: dict) -> list[str]:
    if section == "subject_aliases":
        return [f"'{item['alias']}' may be another name for '{item['canonical']}':", *(f"  {_tag(s['project'])}{s['subject']}: " + "; ".join(f"{a} = {', '.join(v)}" for a, v in s["attributes"].items()) for s in item["subjects"])]
    if section == "aliases":
        return [f"'{item['alias']}' may be another name for '{item['canonical']}':", *(f"  {_tag(s['project'])}{s['subject']}: " + "; ".join(f"{n} = {', '.join(s[k])}" for n, k in ((item["alias"], "alias_values"), (item["canonical"], "canonical_values")) if s[k]) for s in item["subjects"])]
    if section == "multi_valued":
        return [f"'{item['attribute']}' reads as a list, so its disputed values may all hold at once:", *(f"  {_tag(q['project'])}{q['subject']}: {', '.join(q['values'])} (question #{q['id']})" for q in item["questions"])]
    if section == "questions":
        return [f"#{item['id']} {_tag(item['project'])}{item['question']} (open since {item['created_at'][:10]})", *(f"  {n}) {o['value']}, from {', '.join(s['source'] for s in o['sources'])}" for n, o in enumerate(item["options"], 1))]
    if section == "trust":
        return [f"{item['name']}: {item['drifted']}"]
    srcs = ", ".join(s["source"] + (f" ({s['origin']})" if s["origin"] else "") for s in item["sources"])
    lines = [f"{_tag(item['project'])}{item['subject']}.{item['attribute']}{' (' + item['context'] + ')' if item['context'] else ''} = {item['value']}", f"  from {srcs}, last confirmed {item['last_confirmed'][:10]}"]
    return lines + (["  " + item["reason"].removeprefix("Stale: ").removesuffix(" Needs re-confirmation.")] if section == "stale" else [])


def run(memory: MemoryMesh, project: str | None = None, unconfirmed_days: float = REVIEW_AFTER_DAYS,
        list_only: bool = False, ask: Callable[[str], str] | None = None, say: Callable[[str], None] = print) -> dict:
    ask_fn = ask or input

    def asker(prompt: str, choices: set[str] | None = None) -> str:
        while True:
            try:
                ans = ask_fn(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                raise Quit from None
            if ans.lower() in ("q", "quit"):
                raise Quit
            if choices is None or ans.lower() in choices:
                return ans.lower() if choices is not None else ans

    found = memory.review(project, unconfirmed_days)
    where = f"project '{project}' and global facts" if project else ("global facts" if project == "" else "every project")
    if not items(found):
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
        n = len(items(found))
        say(f"{n} to review in {where}. Run memorymesh review to go through them.")
        return {"answered": 0, "skipped": 0, "items": n}
    say(f"{len(items(found))} to review in {where}. Answer each, Enter to skip, q to stop.")
    seen, answered, skipped = set(), 0, 0
    try:
        while pending := [x for x in items(found) if x[1] not in seen]:
            section, key, item = pending[0]
            seen.add(key)
            say("\n" + "\n".join(describe(section, item)))
            try:
                done = _handle(section, memory, item, asker, say)
            except ValueError as e:
                say(f"Not changed: {e}")
                done = False
            if done:
                answered += 1
                found = memory.review(project, unconfirmed_days)
            else:
                skipped += 1
    except Quit:
        pass
    say(f"\nAnswered {answered}, skipped {skipped}.")
    return {"answered": answered, "skipped": skipped, "items": len(seen)}


def _handle(section: str, memory: MemoryMesh, item: dict, ask, say) -> bool:
    now = lambda: max(now_ts(), memory.store.get_meta("clock") or "")
    set_mv = lambda a: say(f"'{a}' holds several values now; {len(memory.set_multi_valued(a)['closed_questions'])} question(s) closed.")
    if section in ("subject_aliases", "aliases"):
        a = ask(f"Is '{item['alias']}' another name for '{item['canonical']}'? [y]es, [r]ather the other way round, [n]o, Enter to skip: ", {"y", "r", "n", ""})
        if a == "n":
            memory.decline_review(item["key"])
            say("Noted; won't suggest again.")
            return True
        if a not in ("y", "r"):
            return False
        alias, canon = (item["alias"], item["canonical"]) if a == "y" else (item["canonical"], item["alias"])
        out = memory.add_alias("subject" if section == "subject_aliases" else "attribute", alias, canon)
        say(f"'{alias}' is now an alias of '{canon}'; {len(out['moved'])} fact(s) moved." + (" Merged values disagree; question comes up next." if out["disputed"] else ""))
        return True
    if section == "multi_valued":
        if (a := ask(f"Can '{item['attribute']}' hold several values at once? [y]es, [n]o, Enter to skip: ", {"y", "n", ""})) not in ("y", "n"):
            return False
        memory.decline_review(item["key"]) if a == "n" else set_mv(item["attribute"])
        return True
    if section == "questions":
        n = len(item["options"])
        if not (a := ask(f"Which is right? 1-{n}, [a]ll hold at once, Enter to skip: ", {str(i) for i in range(1, n + 1)} | {"a", ""})):
            return False
        if a == "a":
            set_mv(item["attribute_norm"])
            return True
        m = ask("Were the others [w]rong, or true before it and since [c]hanged? ", {"w", "c"})
        say(memory.resolve_question(item["id"], item["options"][int(a) - 1]["belief_id"], "correct" if m == "w" else "changed", now())["reason"])
        return True
    if section == "trust":
        if (a := ask(f"[k]eep {item['trust']:.2f}, [r]eset to {item['anchor']:.2f}, [l]eave it learning, Enter to skip: ", {"k", "r", "l", ""})) not in ("k", "r", "l"):
            return False
        if a == "l":
            memory.decline_review(item["key"])
        else:
            val = item["trust"] if a == "k" else item["anchor"]
            memory.set_trust(item["name"], val)
            say(f"{item['name']} is trusted at {val:.2f} now.")
        return True
    if not (a := ask("Is it still true? [y]es, [c]hanged, [n]o (retract), Enter to skip: ", {"y", "c", "n", ""})):
        return False
    fact = {"subject": item["subject"], "attribute": item["attribute"], "context": item["context"], "project": item["project"], "source": SOURCE, "origin": "user"}
    if a == "y":
        readable = [f for f in item["files"] if paths.fingerprint(f) is not None]
        out = memory.ingest({**fact, "value": item["value"], "learned_at": now(), **({"from_file": readable[-1]} if readable else {})})
    elif a == "c":
        if not (val := ask("What is it now? ")):
            return False
        if memory.store.is_multi_valued(item["attribute"]):
            memory.ingest({**fact, "value": item["value"], "op": "retract", "learned_at": now()})
        out = memory.ingest({**fact, "value": val, "kind": "change", "learned_at": now()})
    else:
        out = memory.ingest({**fact, "value": item["value"], "op": "retract", "learned_at": now()})
    say(out["reason"])
    return True
