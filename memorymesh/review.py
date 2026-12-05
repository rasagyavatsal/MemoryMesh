"""Going through the memory's pending housekeeping with a person, in the terminal.

``MemoryMesh.review`` gathers what waits for a person: subjects and
attributes that look like two names for one thing, attributes that look like they hold several
values, open questions, stale facts and facts nobody has confirmed in a long
time, and sources whose learned trust has drifted far from where it was set or
started. ``run`` asks about them one at a time and answers each with the same
operations the agent uses (``add_alias``, ``set_multi_valued``,
``resolve_question``, storing a fact again or retracting it, ``set_trust``),
always as the person's own answer. Nothing changes without one: Enter skips an item and
``q`` stops. With ``list_only`` it only prints.

After every answer the list is gathered again, so an item an earlier answer
settled isn't asked, and a question an answer opened (an alias that brings two
different values together) comes up in the same sitting.
"""

from __future__ import annotations

from collections.abc import Callable

from . import files
from .memory import REVIEW_AFTER_DAYS, MemoryMesh
from .models import now_ts

SOURCE = "user"  # who the answers come from, as the agent names the user
SECTIONS = (("subject_aliases", "Subjects that may be two names for one thing"),
            ("aliases", "Attributes that may be two names for one thing"),
            ("multi_valued", "Attributes that may hold several values at once"),
            ("questions", "Open questions, oldest first"),
            ("stale", "Stale facts"),
            ("unconfirmed", "Facts nobody has confirmed in {days:g} days"),
            ("trust", "Sources whose trust has drifted"))


class Quit(Exception):
    pass


def items(found: dict) -> list[tuple[str, str, dict]]:
    """The review as one list of (section, key, item), in the order they are asked."""
    keys = {"subject_aliases": lambda i: i["key"], "aliases": lambda i: i["key"],
            "multi_valued": lambda i: i["key"],
            "questions": lambda i: f"question:{i['id']}",
            "stale": lambda i: f"stale:{i['belief_id']}",
            "unconfirmed": lambda i: f"unconfirmed:{i['belief_id']}",
            "trust": lambda i: i["key"]}
    return [(section, keys[section](i), i) for section, _ in SECTIONS for i in found[section]]


def _tag(project: str) -> str:
    return f"[{project}] " if project else ""


def _fact(f: dict) -> str:
    ctx = f" ({f['context']})" if f["context"] else ""
    return f"{_tag(f['project'])}{f['subject']}.{f['attribute']}{ctx} = {f['value']}"


def _sources(f: dict) -> str:
    return ", ".join(s["source"] + (f" ({s['origin']})" if s["origin"] else "") for s in f["sources"])


def describe(section: str, item: dict) -> list[str]:
    """An item as a few lines of plain text: what it is and why it is raised."""
    if section == "subject_aliases":
        lines = [f"'{item['alias']}' may be another name for '{item['canonical']}':"]
        for s in item["subjects"]:
            facts = "; ".join(f"{a} = {', '.join(v)}" for a, v in s["attributes"].items())
            lines.append(f"  {_tag(s['project'])}{s['subject']}: {facts}")
        return lines
    if section == "aliases":
        lines = [f"'{item['alias']}' may be another name for '{item['canonical']}':"]
        for s in item["subjects"]:
            facts = "; ".join(f"{name} = {', '.join(s[values])}"
                              for name, values in ((item["alias"], "alias_values"),
                                                   (item["canonical"], "canonical_values"))
                              if s[values])
            lines.append(f"  {_tag(s['project'])}{s['subject']}: {facts}")
        return lines
    if section == "multi_valued":
        lines = [f"'{item['attribute']}' reads as a list, so its disputed values may all hold at once:"]
        for q in item["questions"]:
            lines.append(f"  {_tag(q['project'])}{q['subject']}: {', '.join(q['values'])} "
                         f"(question #{q['id']})")
        return lines
    if section == "questions":
        lines = [f"#{item['id']} {_tag(item['project'])}{item['question']} "
                 f"(open since {item['created_at'][:10]})"]
        for n, o in enumerate(item["options"], 1):
            lines.append(f"  {n}) {o['value']}, from {', '.join(s['source'] for s in o['sources'])}")
        return lines
    if section == "trust":
        return [f"{item['name']}: {item['drifted']}"]
    when = item["last_confirmed"][:10]
    lines = [_fact(item), f"  from {_sources(item)}, last confirmed {when}"]
    if section == "stale":
        lines.append("  " + item["reason"].removeprefix("Stale: ").removesuffix(" Needs re-confirmation."))
    return lines


def print_list(found: dict, say: Callable[[str], None] = print) -> int:
    """Print the review without asking anything. Returns how many items it holds."""
    listed = items(found)
    for section, title in SECTIONS:
        group = found[section]
        if not group:
            continue
        say(f"{title.format(days=found['unconfirmed_days'])} ({len(group)}):")
        for item in group:
            for line in describe(section, item):
                say("  " + line)
        say("")
    return len(listed)


def run(memory: MemoryMesh, project: str | None = None,
        unconfirmed_days: float = REVIEW_AFTER_DAYS, list_only: bool = False,
        ask: Callable[[str], str] | None = None, say: Callable[[str], None] = print) -> dict:
    """Go through the review with a person, or only print it. Returns what was done.

    ``ask`` reads one answer (default: ``input``) and ``say`` writes a line, so a
    test can stand in for the person.
    """
    asker = _Asker(ask or input)
    found = memory.review(project, unconfirmed_days)
    where = (f"project '{project}' and global facts" if project
             else "global facts" if project == "" else "every project")
    if not items(found):
        say(f"Nothing to review in {where}.")
        return {"answered": 0, "skipped": 0, "items": 0}
    if list_only:
        n = print_list(found, say)
        say(f"{n} to review in {where}. Run memorymesh review to go through them.")
        return {"answered": 0, "skipped": 0, "items": n}

    say(f"{len(items(found))} to review in {where}. Answer each one, press Enter to skip it, "
        f"or q to stop. Nothing changes without your answer.")
    seen: set[str] = set()
    answered = skipped = 0
    try:
        while True:
            pending = [x for x in items(found) if x[1] not in seen]
            if not pending:
                break
            section, key, item = pending[0]
            seen.add(key)
            say("")
            for line in describe(section, item):
                say(line)
            try:
                done = ASK[section](memory, item, asker, say)
            except ValueError as e:  # the memory turned the answer down; nothing was written
                say(f"Not changed: {e}")
                done = False
            if done:
                answered += 1
                found = memory.review(project, unconfirmed_days)
            else:
                skipped += 1
    except Quit:
        pass
    say("")
    say(f"Answered {answered}, skipped {skipped}.")
    return {"answered": answered, "skipped": skipped, "items": len(seen)}


class _Asker:
    """Reads one answer; q, end of input or Ctrl-C stop the review."""

    def __init__(self, ask: Callable[[str], str]):
        self.ask = ask

    def __call__(self, prompt: str, choices: set[str] | None = None) -> str:
        while True:
            try:
                answer = self.ask(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                raise Quit from None
            if answer.lower() in ("q", "quit"):
                raise Quit
            if choices is None or answer.lower() in choices:
                return answer.lower() if choices is not None else answer


def _now(memory: MemoryMesh) -> str:
    return max(now_ts(), memory.store.get_meta("clock") or "")


def _alias(memory: MemoryMesh, item: dict, ask: _Asker, say, kind: str = "attribute") -> bool:
    a = ask(f"Is '{item['alias']}' another name for '{item['canonical']}'? "
            f"[y]es, [r]ather the other way round, [n]o, Enter to skip: ", {"y", "r", "n", ""})
    if a == "n":
        memory.decline_review(item["key"])
        say("Noted; it won't be suggested again.")
        return True
    if a not in ("y", "r"):
        return False
    alias, canonical = ((item["alias"], item["canonical"]) if a == "y"
                        else (item["canonical"], item["alias"]))
    out = memory.add_alias(kind, alias, canonical)
    say(f"'{alias}' is now an alias of '{canonical}'; {len(out['moved'])} fact(s) moved.")
    if out["disputed"]:
        say("Some of the merged values disagree, so a question is open about them; it comes up next.")
    return True


def _multi_valued(memory: MemoryMesh, item: dict, ask: _Asker, say) -> bool:
    a = ask(f"Can '{item['attribute']}' hold several values at once, for every subject? "
            f"[y]es, [n]o, Enter to skip: ", {"y", "n", ""})
    if a == "n":
        memory.decline_review(item["key"])
        say("Noted; the questions stay open and come up below.")
        return True
    if a != "y":
        return False
    out = memory.set_multi_valued(item["attribute"])
    say(f"'{item['attribute']}' holds several values now; "
        f"{len(out['closed_questions'])} question(s) closed.")
    return True


def _question(memory: MemoryMesh, item: dict, ask: _Asker, say) -> bool:
    n = len(item["options"])
    a = ask(f"Which is right? 1-{n}, [a]ll of them hold at once, Enter to skip: ",
            {str(i) for i in range(1, n + 1)} | {"a", ""})
    if a == "a":
        out = memory.set_multi_valued(item["attribute_norm"])
        say(f"'{item['attribute_norm']}' holds several values now, for every subject; "
            f"{len(out['closed_questions'])} question(s) closed.")
        return True
    if not a:
        return False
    chosen = item["options"][int(a) - 1]
    m = ask("Were the others [w]rong, or true before it and since [c]hanged? ", {"w", "c"})
    out = memory.resolve_question(item["id"], chosen["belief_id"],
                                  "correct" if m == "w" else "changed", _now(memory))
    say(out["reason"])
    return True


def _fact_answer(memory: MemoryMesh, item: dict, ask: _Asker, say) -> bool:
    a = ask("Is it still true? [y]es, [c]hanged (give the new value), [n]o (retract it), "
            "Enter to skip: ", {"y", "c", "n", ""})
    if not a:
        return False
    fact = {"subject": item["subject"], "attribute": item["attribute"], "context": item["context"],
            "project": item["project"], "source": SOURCE, "origin": "user"}
    if a == "y":
        # Confirming a fact read from a file records the file as it is now, so it
        # isn't flagged again for the change the person has just looked past.
        readable = [f for f in item["files"] if files.fingerprint(f) is not None]
        out = memory.ingest({**fact, "value": item["value"], "learned_at": _now(memory),
                             **({"from_file": readable[-1]} if readable else {})})
    elif a == "c":
        value = ask("What is it now? ")
        if not value:
            return False
        if memory.store.is_multi_valued(item["attribute"]):
            # A new value joins a multi-valued attribute's others, so the old one goes first.
            memory.ingest({**fact, "value": item["value"], "op": "retract", "learned_at": _now(memory)})
        out = memory.ingest({**fact, "value": value, "kind": "change", "learned_at": _now(memory)})
    else:
        out = memory.ingest({**fact, "value": item["value"], "op": "retract",
                             "learned_at": _now(memory)})
    say(out["reason"])
    return True


def _trust(memory: MemoryMesh, item: dict, ask: _Asker, say) -> bool:
    a = ask(f"[k]eep {item['trust']:.2f}, [r]eset to {item['anchor']:.2f}, [l]eave it learning, "
            f"Enter to skip: ", {"k", "r", "l", ""})
    if a == "l":
        memory.decline_review(item["key"])
        say("Noted; it comes up again if its trust moves on further.")
        return True
    if a not in ("k", "r"):
        return False
    value = item["trust"] if a == "k" else item["anchor"]
    memory.set_trust(item["name"], value)
    say(f"{item['name']} is trusted at {value:.2f} now, and learns from there.")
    return True


def _subject_alias(memory: MemoryMesh, item: dict, ask: _Asker, say) -> bool:
    return _alias(memory, item, ask, say, "subject")


ASK = {"subject_aliases": _subject_alias, "aliases": _alias, "multi_valued": _multi_valued, "questions": _question,
       "stale": _fact_answer, "unconfirmed": _fact_answer, "trust": _trust}
