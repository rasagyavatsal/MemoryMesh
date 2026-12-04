"""Claude Code hooks, so the memory works without the user asking for it.

Each hook reads Claude Code's JSON event from stdin, prints its answer, and
never fails the session: a broken memory only means the hook stays quiet.

``memorymesh hook session-start`` runs when a session starts. It first checks
the files that facts were read from (``MemoryMesh.check_files``) and marks the
facts stale whose file has changed. Then, for the session's project and the
person's global facts, it prints a short profile of the facts most likely to
matter (``MemoryMesh.profile``: the latest confirmed, a handful at most),
followed by the open questions and stale facts, which the profile leaves out
so nothing is listed twice. Claude Code adds what it prints to the session's
context, so a session starts out knowing the basics without being asked.

``memorymesh hook prompt`` runs on every message the user sends. It looks up
facts whose names, contexts or values the message mentions, in the current
project and among global facts, and prints them for Claude's context. When the
message looks like it states something lasting (a value, a name, "my" or "our"
things, "is", "runs on", "moved to"), it adds a one-line reminder to store new
facts; a plain request such as "run the tests" gets none, and a session gets
at most ``MAX_REMINDERS`` in all. It reads with plain keyword matching: no
model, no network. A reminder costs no extra step and adds no reply, unlike
asking Claude again when it ends a turn, which added a line to every answer
that had nothing to store.

``memorymesh hook tool-output`` runs after each Bash command. When the command
is one that states a lasting fact, such as ``python --version`` or ``brew info
node`` (the list is in ``terminal.py``), and memory doesn't already hold that
value, it adds a one-line suggestion to store it with the terminal as the
source. It never stores anything itself and says nothing for other commands,
so ordinary tool calls add no noise.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Optional

from . import paths, terminal
from .memory import MemoryMesh
from .models import LIVE_STATUSES
from .normalize import normalize_attribute, normalize_value, split_scope

MAX_ITEMS = 8
MAX_FACTS = 6       # facts the prompt hook adds to one message
MIN_SCORE = 2.0     # a subject word, or two other matching words
MAX_REMINDERS = 20  # reminders one session gets; by then Claude has read it many times

REMINDER = ("MemoryMesh: if this message or your work on it brings lasting facts that aren't stored "
            "yet (about this project, or the user's machines and preferences), store them with "
            "`remember` as you go and mention them in one line; say nothing about memory otherwise.")


def session_start_text(memory: MemoryMesh, project: str) -> str:
    seen = memory.attention(project)
    questions, stale = seen["questions"], seen["stale"]
    try:
        # Stale and disputed facts are left out: the lists below already show them.
        profile = memory.profile(project, flagged=False)
    except Exception:  # without a profile the questions and stale facts still matter
        profile = []
    if not profile and not questions and not stale:
        return ""
    where = f"project '{project}' and global facts" if project else "global facts"
    lines = [f"MemoryMesh, the user's personal memory ({where}):"]
    if profile:
        lines.append("Facts most likely to matter here, latest confirmed first (use them rather than "
                     "asking again, and recall for more):")
        for p in profile:
            values = [p["value"]] if p["value"] is not None else p.get("values", [])
            lines.append(fact_line(p["project"], p["subject"], p["attribute"], p["context"] or "",
                                   values, p["status"]))
    if questions:
        lines.append("Open questions (tell the user when relevant; only they can answer, "
                     "with resolve_question):")
        for q in questions[:MAX_ITEMS]:
            tag = f"[{q['project']}] " if q["project"] else ""
            lines.append(f"- #{q['id']} {tag}{q['question']}")
    if stale:
        lines.append("Stale facts (something they depend on, or the file they were read from, changed; "
                     "re-confirm before relying on them, and store them again once you have):")
        for s in stale[:MAX_ITEMS]:
            tag = f"[{s['project']}] " if s["project"] else ""
            ctx = f"@{s['context']}" if s["context"] else ""
            why = s["reason"].removeprefix("Stale: ").removesuffix(" Needs re-confirmation.")
            lines.append(f"- {tag}{s['subject']}.{s['attribute']}{ctx} = {s['value']} ({why})")
    more = max(0, len(questions) - MAX_ITEMS) + max(0, len(stale) - MAX_ITEMS)
    if more:
        lines.append(f"({more} more: call open_questions)")
    return "\n".join(lines)


# Words too common to say what a message is about.
STOPWORDS = set("""
a about after again all also am an and any are as at be been before but by can could did do does
doing done for from get go going got had has have having he her here hey him his how i if in into
is it its just know let like ll me more my need no not now of off ok okay on once one only or our
out over please re s same should so some such than thanks that the their them then there these
they this those to too try up us use using ve want was we were what when where which while who
why will with would yes you your
""".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1 and w not in STOPWORDS}


def fact_line(project: str, subject: str, attribute: str, context: str, values: list,
              status: Optional[str]) -> str:
    """One fact as a context line, with disputed and stale values flagged as uncertain."""
    tag = f"[{project}] " if project else ""
    at = f" ({context})" if context else ""
    line = f"- {tag}{subject}.{attribute}{at} = {' / '.join(str(v) for v in values)}"
    if status == "disputed":
        line += "  [disputed: sources disagree and a question is open; don't pick one]"
    elif status == "stale":
        line += "  [stale: something it depends on, or its file, changed; re-confirm before relying on it]"
    return line


def prompt_text(memory: MemoryMesh, project: str, prompt: str) -> str:
    """Facts in ``project`` or global ones that the user's message mentions, as context for Claude."""
    words = _words(prompt)
    if not words:
        return ""
    slots: dict[tuple, float] = {}
    # The full-text index hands back only facts that share a word with the message.
    for r in memory.store.search(words):
        proj, bare = split_scope(r["subject_norm"])
        if proj and proj != project:
            continue  # another project's facts are never shown here
        ctx = r["context"] or ""
        score = (2.0 * len(words & set(bare.split("-")))
                 + 1.5 * len(words & set(r["attribute_norm"].split("_")))
                 + 1.0 * len(words & set(re.findall(r"[a-z0-9]+", ctx.lower())))
                 + 1.0 * len(words & set(r["value_norm"].split())))
        key = (proj, bare, r["attribute_norm"], ctx)
        if score > slots.get(key, 0):
            slots[key] = score
    # A clear match brings along the subject's other facts that the message touches,
    # so "connect to staging" with a matching database name also shows its port and user.
    strong = {(k[0], k[1]) for k, s in slots.items() if s >= MIN_SCORE}
    picked = [k for k, s in slots.items() if s >= MIN_SCORE or (k[0], k[1]) in strong]
    lines = []
    for proj, bare, attr, ctx in sorted(picked, key=lambda k: -slots[k])[:MAX_FACTS]:
        ans = memory.current(bare, attr, ctx or None, project=proj)
        values = ans.get("values") or ([ans["value"]] if ans.get("value") else [])
        if not values:
            continue
        lines.append(fact_line(proj, bare, attr, ctx, values, ans.get("status")))
    if not lines:
        return ""
    return "\n".join(["MemoryMesh facts that may bear on this message (from the user's personal memory; "
                      "use them rather than asking again, and recall for more):", *lines])


def _event(stdin: str) -> dict:
    try:
        event = json.loads(stdin) if stdin.strip() else {}
    except json.JSONDecodeError:
        return {}
    return event if isinstance(event, dict) else {}


def _open(db: Optional[str]) -> Optional[MemoryMesh]:
    db = db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        return None  # nothing remembered yet; don't create the database from a hook
    return MemoryMesh(db)


def session_start(stdin: str = "", db: Optional[str] = None) -> str:
    event = _event(stdin)
    memory = _open(db)
    if memory is None:
        return ""
    try:
        project = paths.detect_project(event.get("cwd") or None)
        try:
            memory.check_files(project)
        except Exception:  # a busy database only puts the check off to the next session
            pass
        return session_start_text(memory, project)
    finally:
        memory.store.conn.close()


# What a message that states a lasting fact tends to contain. Bare verbs such as "run" and
# "use" are left out on purpose: they open requests ("run the tests"), while a statement
# says "it runs", "we use" or "the api moved to".
_STATING = re.compile(r"""\b(?:
    is|are|was|were|isn't|aren't|wasn't|weren't|has|had|
    uses|used|runs|ran|lives|sits|points|listens|belongs|owns|owned|prefers|preferred|likes|
    moved|migrated|switched|changed|upgraded|downgraded|renamed|replaced|deployed|hosted|
    installed|stored|kept|located|based|called|named|
    always|never|usually|instead|default|anymore|
    remember|note|fyi|from\ now\ on|going\ forward
)\b""", re.IGNORECASE | re.VERBOSE)
# The user or their team speaking for themselves: "my laptop", "our staging db", "we deploy".
_SELF = re.compile(r"\b(?:i|i'm|i've|i'd|my|mine|we|we're|we've|our|ours)\b", re.IGNORECASE)
# Values: a version, port or date (any digit), a path, a file name, a domain or an address.
_VALUE = re.compile(r"\d|(?<!\w)[~.]*[/\\][\w.-]|\b[\w-]+\.[a-z]{2,5}\b|@\w", re.IGNORECASE)
# A name: a capitalised word that doesn't start a sentence ("ask Maya", "we host on Fly").
_NAME = re.compile(r"(?<![.!?:]\s)(?<=\s)[A-Z][\w-]+")


def states_facts(text: str) -> bool:
    """Whether a message may state a lasting fact, so it is worth the reminder to store it.

    Plain cues, no model: a value, a name, the user speaking of their own things, or a
    statement such as "is", "runs on" or "moved to". A request with none of these, such as
    "run the tests", gets no reminder; when unsure the answer is yes, because a missed fact
    costs more than a line of context.
    """
    if _VALUE.search(text):
        return True
    if len(text.split()) < 3:
        return False  # "ok", "go ahead", "yes please"
    return bool(_STATING.search(text) or _SELF.search(text) or _NAME.search(text))


def _remind(session_id: object) -> bool:
    """Count one more reminder for this session; False once it has had ``MAX_REMINDERS``.

    The count is a small file per session under the MemoryMesh home folder, and files from
    sessions untouched for two days are cleared when a new session starts counting. Anything
    that goes wrong, such as a missing session id or a read-only folder, means the reminder
    is shown: a lost count must never cost a fact or stall the session.
    """
    name = re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:80] if isinstance(session_id, str) else ""
    if not name:
        return True
    try:
        folder = paths.home() / "reminders"
        path = folder / name
        try:
            count = int(path.read_text().strip() or 0)
        except FileNotFoundError:
            count = 0
            folder.mkdir(parents=True, exist_ok=True)
            old = time.time() - 2 * 86400
            for f in folder.iterdir():
                if f.stat().st_mtime < old:
                    f.unlink(missing_ok=True)
        if count >= MAX_REMINDERS:
            return False
        path.write_text(str(count + 1))
    except (OSError, ValueError):
        pass
    return True


def prompt(stdin: str = "", db: Optional[str] = None) -> str:
    """The facts a message mentions, then the reminder to store new ones; "" for slash commands.

    The reminder is left out when the message states nothing that could be stored
    (``states_facts``), and once the session has had ``MAX_REMINDERS`` of them; the facts the
    message mentions are shown either way.
    """
    event = _event(stdin)
    text = event.get("prompt") or ""
    if not text.strip() or text.lstrip().startswith("/"):
        return ""  # a slash command, such as /remember, does its own storing
    facts = ""
    memory = _open(db)
    if memory is not None:
        try:
            facts = prompt_text(memory, paths.detect_project(event.get("cwd") or None), text)
        finally:
            memory.store.conn.close()
    reminder = REMINDER if states_facts(text) and _remind(event.get("session_id")) else ""
    return "\n".join(part for part in (facts, reminder) if part)


def _held(memory: MemoryMesh, project: str, fact: terminal.Fact) -> Optional[list[str]]:
    """None when memory already holds this value; else the other values it holds for the attribute."""
    a = normalize_attribute(fact.attribute, memory.store.aliases("attribute"))
    v = normalize_value(fact.value, a)
    others = []
    for r in memory.store.rows_at(None, attribute_norm=a):
        proj, bare = split_scope(r.subject_norm)
        if r.status not in LIVE_STATUSES or (proj and proj != project):
            continue
        if r.value_norm == v:
            return None
        if bool(proj) == (fact.where == "project"):  # same scope as the fact, so the same subject
            others.append(f"{f'[{proj}] ' if proj else ''}{bare}.{fact.attribute} = {r.value}")
    return others


def suggestion_text(facts: list[tuple[terminal.Fact, list[str]]]) -> str:
    """One line asking Claude to store the facts, with what memory holds for them now."""
    stated = []
    for fact, others in facts:
        whose = "this machine" if fact.where == "machine" else "this project's environment"
        held = f", while memory has {' and '.join(others[:2])}" if others else ""
        stated.append(f"{fact.attribute} = {fact.value} for {whose}{held}")
    scopes = []
    if any(f.where == "machine" for f, _ in facts):
        scopes.append('scope "global" and the subject memory uses for this machine')
    if any(f.where == "project" for f, _ in facts):
        scopes.append('the default project scope for this project\'s environment')
    return (f"MemoryMesh: that output states {'; '.join(stated)}. If it is worth keeping, store it with "
            f"`remember` (source \"terminal\", origin \"tool\", {', or '.join(scopes)}) and mention it in "
            "one line; otherwise say nothing about it.")


def tool_output(stdin: str = "", db: Optional[str] = None) -> str:
    """After a Bash command: a suggestion to store the lasting facts its output states, or ""."""
    event = _event(stdin)
    if event.get("tool_name") != "Bash":
        return ""
    command = (event.get("tool_input") or {}).get("command") or ""
    response = event.get("tool_response") or {}
    if isinstance(response, str):
        output = response
    elif isinstance(response, dict) and not response.get("interrupted"):
        stdout, stderr = response.get("stdout") or "", response.get("stderr") or ""
        output = stdout if stdout.strip() else stderr  # java -version prints to stderr
    else:
        return ""
    facts = terminal.read(command, output if isinstance(output, str) else "")
    if not facts:
        return ""
    new = [(f, []) for f in facts]
    memory = _open(db)
    if memory is not None:
        try:
            project = paths.detect_project(event.get("cwd") or None)
            held = [(f, _held(memory, project, f)) for f in facts]
            new = [(f, others) for f, others in held if others is not None]
        except Exception:  # an unreadable memory only means nothing is filtered out
            pass
        finally:
            memory.store.conn.close()
    if not new:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                              "additionalContext": suggestion_text(new)}})


HOOKS = {"session-start": session_start, "prompt": prompt, "tool-output": tool_output}


def main(name: str) -> int:
    if name not in HOOKS:
        print(f"unknown hook: {name}", file=sys.stderr)
        return 2
    try:
        text = HOOKS[name](sys.stdin.read() if not sys.stdin.isatty() else "")
    except Exception as e:  # a broken memory must never stop or stall a session
        print(f"MemoryMesh hook could not read the memory: {e}", file=sys.stderr)
        return 0
    if text:
        print(text)
    return 0
