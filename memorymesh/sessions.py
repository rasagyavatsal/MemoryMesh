"""Reading Claude Code's saved sessions, so the `/memorymesh` command can sum them up.

Claude Code keeps every session as a JSON Lines transcript under
``~/.claude/projects/<folder>/<session id>.jsonl`` (``CLAUDE_CONFIG_DIR`` moves
``~/.claude``), and the notes it keeps for itself as Markdown files in a
``memory`` folder next to them. A transcript is mostly tool calls and their
output, megabytes of it, so it can't be handed to a model as it is.
``digest`` keeps only what says what the work was about: the session's title,
what the person asked, any summary written when the session was compacted,
and Claude's last reply. Everything it returns goes through
``sensitive.redact`` first, because transcripts hold whatever was pasted or
printed, keys included.

The transcript format isn't documented and changes between Claude Code
versions, so every field is read defensively: a line or a session that can't
be read is skipped, never an error.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

from . import paths
from .sensitive import redact

SESSIONS = 10        # sessions a digest covers, newest first
PER_PROJECT = 3      # sessions one project may take when a digest covers every project
BUDGET = 30_000      # characters of session text in one digest, so it fits a model's context
MAX_PROMPT = 500     # characters kept of one message from the person
MAX_PROMPTS = 12     # messages kept from one session: the first few and the latest
FIRST_PROMPTS = 4
MAX_REPLY = 1_200    # characters kept of Claude's last reply
MAX_SUMMARY = 1_500  # characters kept of a compaction summary
MAX_MEMORY = 4_000   # characters kept of one project's memory files
FOLDER_LINES = 500   # lines read from the top of a transcript to find where it ran

# Blocks Claude Code adds to a person's message that they didn't write.
_ADDED = re.compile(r"<(system-reminder|local-command-stdout|local-command-stderr|local-command-caveat|"
                    r"command-message|task-notification|side-sessions-event|ci-monitor-event)\b[^>]*>"
                    r".*?</\1>", re.DOTALL)
_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
# Messages that are Claude Code's, not the person's.
_NOT_SAID = ("[Request interrupted", "Caveat:", "This session is being continued")


def _temp_roots() -> tuple[Path, ...]:
    roots = {Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/folders")}
    return tuple({r.resolve() for r in roots if r.exists()})


# Folders whose sessions are throwaway (a test run in a scratch folder), left out of a digest
# of every project.
TEMP_ROOTS = _temp_roots()


def claude_dir() -> Path:
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(config).expanduser() if config else Path.home() / ".claude"


@dataclass
class Session:
    id: str
    project: str
    title: str = ""
    started: str = ""
    ended: str = ""
    messages: int = 0
    prompts: list[str] = field(default_factory=list)
    summaries: list[str] = field(default_factory=list)
    last_reply: str = ""

    def as_dict(self) -> dict:
        prompts = self.prompts
        if len(prompts) > MAX_PROMPTS:
            last = MAX_PROMPTS - FIRST_PROMPTS
            prompts = [*prompts[:FIRST_PROMPTS],
                       f"[{len(prompts) - MAX_PROMPTS} more messages]", *prompts[-last:]]
        out = {"id": self.id, "project": self.project, "title": self.title,
               "started": self.started, "ended": self.ended, "messages": self.messages,
               "prompts": prompts, "last_reply": self.last_reply}
        if self.summaries:
            out["summary"] = self.summaries[-1]
        return out


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text.strip())
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _records(path: Path, limit: Optional[int] = None) -> Iterator[dict]:
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f):
                if limit is not None and n >= limit:
                    return
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _text(content) -> str:
    """The text of a message's content, leaving out tool calls, tool results and thinking."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _said(text: str) -> str:
    """What the person wrote, without the blocks Claude Code adds; a slash command as typed."""
    command = _COMMAND.search(text)
    if command:
        args = _ARGS.search(text)
        return f"{command.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
    text = _ADDED.sub("", text).strip()
    return "" if text.startswith(_NOT_SAID) else text


def project_of(folder: str) -> str:
    """The project a session ran in, named as the memory names it (``paths.detect_project``)."""
    if not folder:
        return ""
    # A worktree that Claude Code made for a session belongs to the repository it came from.
    for marker in ("/.claude/worktrees/", "/.worktrees/"):
        if marker in folder:
            folder = folder.split(marker)[0]
    return paths.detect_project(folder)


def temporary(folder: str) -> bool:
    """Whether a session ran in a temporary folder, such as a scratch copy made for a test."""
    try:
        path = Path(folder).resolve()
    except (OSError, ValueError):
        return False
    return any(path == root or root in path.parents for root in TEMP_ROOTS)


def folder_of(path: Path) -> str:
    """The folder a transcript's session ran in, from the first record that says."""
    for record in _records(path, FOLDER_LINES):
        cwd = record.get("cwd")
        if isinstance(cwd, str) and cwd:
            return cwd
    return ""


def read(path: Path, project: str = "") -> Session:
    """The parts of one transcript that say what its session was about."""
    session = Session(id=path.stem, project=project)
    titles: list[str] = []
    for r in _records(path):
        kind = r.get("type")
        stamp = r.get("timestamp")
        if isinstance(stamp, str) and kind in ("user", "assistant"):
            session.started = session.started or stamp
            session.ended = stamp
        if kind == "custom-title" and isinstance(r.get("customTitle"), str):
            titles.append(r["customTitle"])
        elif kind == "summary" and isinstance(r.get("summary"), str):
            titles.append(r["summary"])
        if kind not in ("user", "assistant") or r.get("isSidechain") or r.get("isMeta"):
            continue
        message = r.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if kind == "assistant":
            text = _text(content).strip()
            if text:
                session.last_reply = text
            continue
        if r.get("isCompactSummary"):
            session.summaries.append(_clip(redact(_text(content)), MAX_SUMMARY))
            continue
        text = _said(_text(content))
        if text and not text.startswith("/memorymesh"):
            session.prompts.append(_clip(redact(text), MAX_PROMPT))
            session.messages += 1
    session.title = _clip(redact(titles[-1]), 200) if titles else ""
    session.last_reply = _clip(redact(session.last_reply), MAX_REPLY)
    return session


def transcripts(claude: Optional[Path] = None) -> list[Path]:
    """Every saved session's transcript, newest first. Subagents' transcripts are left out."""
    root = (claude or claude_dir()) / "projects"
    try:
        found = [p for p in root.glob("*/*.jsonl") if p.is_file()]
    except OSError:
        return []

    def changed(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    return sorted(found, key=changed, reverse=True)


def _memories(folder: Path, project: str) -> list[dict]:
    """Claude's own memory files for one project folder, cut to ``MAX_MEMORY`` characters in all."""
    out, left = [], MAX_MEMORY
    for path in sorted((folder / "memory").glob("*.md")):
        if left <= 0:
            break
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            text = _clip(redact(text), left)
            left -= len(text)
            out.append({"project": project, "file": path.name, "text": text})
    return out


def digest(project: Optional[str], sessions: int = SESSIONS, claude: Optional[Path] = None,
           budget: int = BUDGET) -> dict:
    """The newest ``sessions`` sessions of ``project`` (``None`` for every project), cut down
    to what says what the work was about, and Claude's own memory files for them.

    Sessions are added newest first until ``budget`` characters are used; the rest are
    counted in ``left_out``. Sessions where nothing was asked are skipped. Across every
    project, one project takes at most ``PER_PROJECT`` sessions, so the busiest one
    doesn't hide the others, and sessions run in a temporary folder are left out.
    """
    out: list[dict] = []
    per_project: dict[str, int] = {}
    memories: list[dict] = []
    seen_folders: set[Path] = set()
    used, left_out = 0, 0
    for path in transcripts(claude):
        folder = folder_of(path)
        where = project_of(folder)
        if (where != project) if project is not None else temporary(folder):
            continue
        if len(out) >= sessions or (project is None and per_project.get(where, 0) >= PER_PROJECT):
            left_out += 1
            continue
        session = read(path, where)
        if not session.prompts:
            continue
        item = session.as_dict()
        size = len(json.dumps(item))
        if out and used + size > budget:
            left_out += 1
            continue
        used += size
        out.append(item)
        per_project[where] = per_project.get(where, 0) + 1
        if path.parent not in seen_folders:
            seen_folders.add(path.parent)
            memories.extend(_memories(path.parent, where))
    return {"sessions": out, "left_out": left_out, "claude_memories": memories}
