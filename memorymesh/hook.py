"""Claude Code hooks.

``memorymesh hook session-start`` runs when a Claude Code session starts. It
reads the hook's JSON from stdin to learn the session's folder, and prints the
open questions and stale facts for that project and the person's global
facts. Claude Code adds what a SessionStart hook prints to the session's
context, so Claude sees them before it relies on the memory. It prints nothing
when there is nothing to say, and never fails the session.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

from . import paths
from .memory import MemoryMesh

MAX_ITEMS = 8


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


def session_start(stdin: str = "", db: Optional[str] = None) -> str:
    try:
        event = json.loads(stdin) if stdin.strip() else {}
    except json.JSONDecodeError:
        event = {}
    db = db or paths.personal_db()
    if db != ":memory:" and not Path(db).exists():
        return ""  # nothing remembered yet; don't create the database from a hook
    project = paths.detect_project(event.get("cwd") or None)
    memory = MemoryMesh(db)
    try:
        return session_start_text(memory, project)
    finally:
        memory.store.conn.close()


def main(name: str) -> int:
    if name != "session-start":
        print(f"unknown hook: {name}", file=sys.stderr)
        return 2
    try:
        text = session_start(sys.stdin.read() if not sys.stdin.isatty() else "")
    except Exception as e:  # a broken memory must never stop a session from starting
        print(f"MemoryMesh hook could not read the memory: {e}", file=sys.stderr)
        return 0
    if text:
        print(text)
    return 0
