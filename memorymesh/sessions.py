"""Digest Claude Code saved session transcripts and memory files for /memorymesh."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from . import paths
from .sensitive import redact

SESSIONS, PER_PROJECT, BUDGET = 10, 3, 30_000
MAX_PROMPT, MAX_PROMPTS, FIRST_PROMPTS = 500, 12, 4
MAX_REPLY, MAX_SUMMARY, MAX_MEMORY, FOLDER_LINES = 1_200, 1_500, 4_000, 500
_ADDED = re.compile(r"<(system-reminder|local-command-stdout|local-command-stderr|local-command-caveat|command-message|task-notification|side-sessions-event|ci-monitor-event)\b[^>]*>.*?</\1>", re.DOTALL)
_COMMAND, _ARGS = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL), re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_NOT_SAID = ("[Request interrupted", "Caveat:", "This session is being continued")
TEMP_ROOTS = tuple({r.resolve() for r in (Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/folders")) if r.exists()})

def _clip(text: str, limit: int) -> str:
    t = re.sub(r"\n{3,}", "\n\n", text.strip())
    return t if len(t) <= limit else t[:limit].rstrip() + " …"
_text = lambda c: c if isinstance(c, str) else ("\n".join(b.get("text") or "" for b in c if isinstance(b, dict) and b.get("type") == "text") if isinstance(c, list) else "")


def _records(path: Path, limit: int | None = None) -> Iterator[dict]:
    with suppress(OSError), path.open(encoding="utf-8", errors="replace") as f:
        for n, line in enumerate(f):
            if limit is not None and n >= limit:
                return
            with suppress(ValueError):
                if isinstance(rec := json.loads(line), dict):
                    yield rec


def _said(text: str) -> str:
    if cmd := _COMMAND.search(text):
        args = _ARGS.search(text)
        return f"{cmd.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
    text = _ADDED.sub("", text).strip()
    return "" if text.startswith(_NOT_SAID) else text


def project_of(folder: str) -> str:
    for marker in ("/.claude/worktrees/", "/.worktrees/"):
        if marker in folder:
            folder = folder.split(marker)[0]
    return paths.detect_project(folder) if folder else ""


def temporary(folder: str) -> bool:
    with suppress(OSError, ValueError):
        path = Path(folder).resolve()
        return any(path == root or root in path.parents for root in TEMP_ROOTS)
    return False


def read(path: Path, project: str = "") -> dict:
    started = ended = last_reply = ""
    prompts, summaries, titles = [], [], []
    for r in _records(path):
        kind, stamp = r.get("type"), r.get("timestamp")
        if isinstance(stamp, str) and kind in ("user", "assistant"):
            started, ended = started or stamp, stamp
        if (k := {"custom-title": "customTitle", "summary": "summary"}.get(kind)) and isinstance(r.get(k), str):
            titles.append(r[k])
        if kind not in ("user", "assistant") or r.get("isSidechain") or r.get("isMeta"):
            continue
        content = r["message"].get("content") if isinstance(r.get("message"), dict) else None
        if kind == "assistant":
            if t := _text(content).strip():
                last_reply = t
        elif r.get("isCompactSummary"):
            summaries.append(_clip(redact(_text(content)), MAX_SUMMARY))
        elif (t := _said(_text(content))) and not t.startswith("/memorymesh"):
            prompts.append(_clip(redact(t), MAX_PROMPT))
    kept = [*prompts[:FIRST_PROMPTS], f"[{len(prompts) - MAX_PROMPTS} more messages]", *prompts[-(MAX_PROMPTS - FIRST_PROMPTS):]] if len(prompts) > MAX_PROMPTS else prompts
    return {"id": path.stem, "project": project, "title": _clip(redact(titles[-1]), 200) if titles else "", "started": started, "ended": ended,
            "messages": len(prompts), "prompts": kept, "last_reply": _clip(redact(last_reply), MAX_REPLY), **({"summary": summaries[-1]} if summaries else {})}


def _memories(folder: Path, project: str) -> list[dict]:
    out, left = [], MAX_MEMORY
    for path in sorted((folder / "memory").glob("*.md")):
        if left <= 0:
            break
        with suppress(OSError):
            if text := path.read_text(encoding="utf-8", errors="replace").strip():
                text = _clip(redact(text), left)
                left -= len(text)
                out.append({"project": project, "file": path.name, "text": text})
    return out


def digest(project: str | None, sessions: int = SESSIONS, claude: Path | None = None, budget: int = BUDGET) -> dict:
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    root = (claude or (Path(cfg).expanduser() if cfg else Path.home() / ".claude")) / "projects"
    files = []
    with suppress(OSError):
        files = sorted((p for p in root.glob("*/*.jsonl") if p.is_file()), key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
    out, per_project, memories, seen_folders, used, left_out = [], {}, [], set(), 0, 0
    for path in files:
        folder = next((c for r in _records(path, FOLDER_LINES) if isinstance(c := r.get("cwd"), str) and c), "")
        where = project_of(folder)
        if (where != project) if project is not None else temporary(folder):
            continue
        if len(out) >= sessions or (project is None and per_project.get(where, 0) >= PER_PROJECT):
            left_out += 1
            continue
        item = read(path, where)
        if not item["prompts"]:
            continue
        if out and used + (size := len(json.dumps(item))) > budget:
            left_out += 1
            continue
        used += len(json.dumps(item)) if not out else size
        out.append(item)
        per_project[where] = per_project.get(where, 0) + 1
        if path.parent not in seen_folders:
            seen_folders.add(path.parent)
            memories.extend(_memories(path.parent, where))
    return {"sessions": out, "left_out": left_out, "claude_memories": memories}
