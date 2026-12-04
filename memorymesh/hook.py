"""Claude Code hooks, so the memory works without the user asking for it.

Each hook reads Claude Code's JSON event from stdin, prints its answer, and
never fails the session: a broken memory only means the hook stays quiet.

``memorymesh hook session-start`` runs when a session starts and prints the
open questions and stale facts for the session's project and the person's
global facts. Claude Code adds what it prints to the session's context.

``memorymesh hook prompt`` runs on every message the user sends. It looks up
facts whose names, contexts or values the message mentions, in the current
project and among global facts, and prints them for Claude's context. It
reads with plain keyword matching: no model, no network, nothing printed when
nothing matches.

``memorymesh hook stop`` runs when Claude is about to end its turn. If the
user's message said something and Claude stored nothing in the turn, it asks
Claude, once, to store any lasting facts the turn brought and say what it
stored. It never asks twice in a row (``stop_hook_active``), and stays quiet
for short replies and slash commands.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Optional

from . import paths
from .memory import MemoryMesh
from .models import LIVE_STATUSES
from .normalize import split_scope

MAX_ITEMS = 8
MAX_FACTS = 6       # facts the prompt hook adds to one message
MIN_SCORE = 2.0     # a subject word, or two other matching words
MIN_WORDS = 6       # shorter messages ("yes", "go ahead") don't trigger the stop hook


def session_start_text(memory: MemoryMesh, project: str) -> str:
    seen = memory.attention(project)
    questions, stale = seen["questions"], seen["stale"]
    if not questions and not stale:
        return ""
    where = f"project '{project}' and global facts" if project else "global facts"
    lines = [f"MemoryMesh, the user's personal memory, needs attention ({where}):"]
    if questions:
        lines.append("Open questions (tell the user when relevant; only they can answer, "
                     "with resolve_question):")
        for q in questions[:MAX_ITEMS]:
            tag = f"[{q['project']}] " if q["project"] else ""
            lines.append(f"- #{q['id']} {tag}{q['question']}")
    if stale:
        lines.append("Stale facts (something they depend on changed; re-confirm before relying on them):")
        for s in stale[:MAX_ITEMS]:
            tag = f"[{s['project']}] " if s["project"] else ""
            ctx = f"@{s['context']}" if s["context"] else ""
            lines.append(f"- {tag}{s['subject']}.{s['attribute']}{ctx} = {s['value']}")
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


def prompt_text(memory: MemoryMesh, project: str, prompt: str) -> str:
    """Facts in ``project`` or global ones that the user's message mentions, as context for Claude."""
    words = _words(prompt)
    if not words:
        return ""
    slots: dict[tuple, float] = {}
    for r in memory.store.rows_at(None):
        if r.status not in LIVE_STATUSES:
            continue
        proj, bare = split_scope(r.subject_norm)
        if proj and proj != project:
            continue  # another project's facts are never shown here
        score = (2.0 * len(words & set(bare.split("-")))
                 + 1.5 * len(words & set(r.attribute_norm.split("_")))
                 + 1.0 * len(words & set(re.findall(r"[a-z0-9]+", (r.context or "").lower())))
                 + 1.0 * len(words & set(r.value_norm.split())))
        key = (proj, bare, r.attribute_norm, r.context or "")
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
        tag = f"[{proj}] " if proj else ""
        at = f" ({ctx})" if ctx else ""
        line = f"- {tag}{bare}.{attr}{at} = {' / '.join(str(v) for v in values)}"
        if ans.get("status") == "disputed":
            line += "  [disputed: sources disagree and a question is open; don't pick one]"
        elif ans.get("status") == "stale":
            line += "  [stale: something it depends on changed; re-confirm before relying on it]"
        lines.append(line)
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
        return session_start_text(memory, paths.detect_project(event.get("cwd") or None))
    finally:
        memory.store.conn.close()


def prompt(stdin: str = "", db: Optional[str] = None) -> str:
    event = _event(stdin)
    text = event.get("prompt") or ""
    if not text.strip() or text.lstrip().startswith("/"):
        return ""
    memory = _open(db)
    if memory is None:
        return ""
    try:
        return prompt_text(memory, paths.detect_project(event.get("cwd") or None), text)
    finally:
        memory.store.conn.close()


STOP_REASON = (
    "MemoryMesh: before you finish, check whether the user's last message or this turn's work "
    "taught you lasting facts that are not in memory yet: about this project, or about the user, "
    "their machines and their preferences (scope \"global\"). Store each one with the memorymesh "
    "`remember` tool, naming the real source, and then say in one short line what you stored, with "
    "any dispute it opened. Skip passing details, guesses and things already stored. If there is "
    "nothing to store, end your turn without saying anything more."
)


def _last_turn(transcript: Path) -> tuple[str, list[str]]:
    """The last message the user typed, and the names of the tools Claude called after it."""
    prompt_text_, tools = "", []
    for line in transcript.read_text().splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind, content = entry.get("type"), (entry.get("message") or {}).get("content")
        if kind == "user" and not entry.get("isMeta"):
            if isinstance(content, str):
                prompt_text_, tools = content, []
            elif isinstance(content, list) and content and not any(
                    b.get("type") == "tool_result" for b in content if isinstance(b, dict)):
                prompt_text_ = " ".join(b.get("text", "") for b in content
                                        if isinstance(b, dict) and b.get("type") == "text")
                tools = []
        elif kind == "assistant" and isinstance(content, list):
            tools += [b.get("name", "") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
    return prompt_text_, tools


def stop(stdin: str = "") -> str:
    """The JSON a Stop hook prints to ask Claude to store facts first, or "" to let it finish."""
    event = _event(stdin)
    if event.get("stop_hook_active") or not event.get("transcript_path"):
        return ""
    path = Path(event["transcript_path"]).expanduser()
    if not path.exists():
        return ""
    said, tools = _last_turn(path)
    if said.lstrip().startswith(("<command-name>", "<local-command", "/")):
        return ""  # a slash command, such as /remember, which stores what it means to
    if len(said.split()) < MIN_WORDS:
        return ""
    if any("memorymesh" in t and t.rsplit("__", 1)[-1] in ("remember", "retract", "resolve_question")
           for t in tools):
        return ""  # Claude already stored what it learned in this turn
    return json.dumps({"decision": "block", "reason": STOP_REASON})


HOOKS = {"session-start": session_start, "prompt": prompt, "stop": stop}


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
