"""Incremental auto-extractor for all Claude Code sessions and memory files under ~/.claude/."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths
from .curator import Curator, CuratorError
from .db import MemoryDB, slug, to_ts
from .sensitive import redact

MAX_USER_CHARS = 800
MAX_ASSISTANT_CHARS = 1200
MAX_SUMMARY_CHARS = 1500
MAX_TRANSCRIPT_CHARS = 14_000
FOLDER_SCAN_LINES = 500

_ADDED_TAGS = re.compile(
    r"<(system-reminder|local-command-stdout|local-command-stderr|local-command-caveat|"
    r"command-message|task-notification|side-sessions-event|ci-monitor-event)\b[^>]*>.*?</\1>",
    re.DOTALL,
)
_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_SKIP_PREFIXES = ("[Request interrupted", "Caveat:", "This session is being continued")
_TEMP_ROOTS = tuple(
    {r.resolve() for r in (Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/folders")) if r.exists()}
)


def claude_root(claude_dir: Path | None = None) -> Path:
    if claude_dir is not None:
        return Path(claude_dir).expanduser()
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(cfg).expanduser() if cfg else Path.home() / ".claude"


@contextlib.contextmanager
def sync_lock(lock_path: Path | None = None):
    """Acquire a non-blocking exclusive lock so only one sync runs at a time."""
    path = lock_path or (paths.home() / ".sync.lock")
    fh = None
    acquired = False
    try:
        import fcntl
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = path.open("a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
    except ImportError:
        acquired = True
    except OSError:
        acquired = False
    try:
        yield acquired
    finally:
        if fh is not None:
            with suppress(OSError):
                if acquired:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            with suppress(OSError):
                fh.close()


def is_temporary_folder(folder: str) -> bool:
    if not folder:
        return False
    with suppress(OSError, ValueError):
        path = Path(folder).resolve()
        return any(path == root or root in path.parents for root in _TEMP_ROOTS)
    return False


def project_of_folder(folder: str) -> str:
    if not folder:
        return ""
    for marker in ("/.claude/worktrees/", "/.worktrees/"):
        if marker in folder:
            folder = folder.split(marker)[0]
    return paths.detect_project(folder)


def opened_project(project: str, claude_dir: Path | None = None) -> bool:
    """Whether Claude Code has opened a folder that belongs to `project`.

    Claude Code names each folder's directory under projects/ after its path, so only
    directories ending in the project's name are opened, and their transcript's cwd decides."""
    want = slug(project)
    root = claude_root(claude_dir) / "projects"
    if not want or not root.is_dir():
        return False
    with suppress(OSError):
        for d in root.iterdir():
            if not slug(d.name).endswith(f"-{want}"):
                continue
            newest = max(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, default=None)
            if newest is None or _inspect_header(newest)[1] == want:
                return True
    return False


def _clip(text: str, limit: int) -> str:
    clean = re.sub(r"\n{3,}", "\n\n", text.strip())
    return clean if len(clean) <= limit else clean[:limit].rstrip() + " …"


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(block.get("text") or "")
        return "\n".join(p for p in parts if p)
    return ""


def _clean_user_text(text: str) -> str:
    if cmd := _COMMAND.search(text):
        args = _ARGS.search(text)
        return f"{cmd.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
    cleaned = _ADDED_TAGS.sub("", text).strip()
    return "" if cleaned.startswith(_SKIP_PREFIXES) else cleaned


def _inspect_header(path: Path) -> tuple[str, str, str]:
    """Quickly scan the head of a .jsonl file for cwd, project slug, and first timestamp."""
    cwd = ""
    started = ""
    with suppress(OSError), path.open(encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i >= FOLDER_SCAN_LINES and cwd and started:
                break
            with suppress(ValueError):
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    continue
                if not cwd and isinstance(rec.get("cwd"), str) and rec["cwd"]:
                    cwd = rec["cwd"]
                if not started and rec.get("type") in ("user", "assistant") and isinstance(rec.get("timestamp"), str):
                    started = rec["timestamp"]
    if not started:
        with suppress(OSError):
            started = datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0).isoformat()
    return cwd, project_of_folder(cwd), to_ts(started) or ""


def read_transcript_delta(path: Path, start_offset: int = 0) -> dict[str, Any]:
    """Read only bytes appended since `start_offset` and return structured turns."""
    turns: list[dict[str, str]] = []
    titles: list[str] = []
    started = ended = ""
    new_offset = start_offset

    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        if start_offset > file_size:
            start_offset = 0
        f.seek(start_offset)
        while raw_line := f.readline():
            new_offset = f.tell()
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue

            kind = rec.get("type")
            stamp = rec.get("timestamp")
            if isinstance(stamp, str) and kind in ("user", "assistant"):
                ts = to_ts(stamp) or stamp
                started = started or ts
                ended = ts
            if kind == "custom-title" and isinstance(rec.get("customTitle"), str):
                titles.append(rec["customTitle"])
            elif kind == "summary" and isinstance(rec.get("summary"), str):
                titles.append(rec["summary"])

            if kind not in ("user", "assistant") or rec.get("isSidechain") or rec.get("isMeta"):
                continue
            msg = rec.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            text = _extract_text(content)
            if not text.strip():
                continue

            if kind == "assistant":
                turns.append({"role": "assistant", "text": _clip(redact(text), MAX_ASSISTANT_CHARS), "at": ended})
            elif rec.get("isCompactSummary"):
                turns.append({"role": "summary", "text": _clip(redact(text), MAX_SUMMARY_CHARS), "at": ended})
            else:
                said = _clean_user_text(text)
                if said and not said.startswith("/memorymesh"):
                    turns.append({"role": "user", "text": _clip(redact(said), MAX_USER_CHARS), "at": ended})

    return {
        "title": _clip(redact(titles[-1]), 200) if titles else "",
        "started_at": started,
        "ended_at": ended,
        "turns": turns,
        "byte_offset": new_offset,
        "file_size": file_size,
    }


def format_turns(turns: list[dict[str, str]], title: str = "", budget: int = MAX_TRANSCRIPT_CHARS) -> str:
    """Render structured turns into a clean, compact transcript within `budget` characters."""
    if not turns:
        return ""
    lines = [f"Title: {title}"] if title else []
    rendered = [f"[{t['role'].upper()}] {t['text']}" for t in turns]
    body = "\n\n".join(rendered)
    if len(body) <= budget:
        return "\n\n".join(lines + [body])
    head = rendered[:3]
    summaries = [r for r in rendered[3:-6] if r.startswith("[SUMMARY]")]
    tail = rendered[-6:]
    kept = head + summaries + [f"... ({max(0, len(rendered) - len(head) - len(summaries) - len(tail))} middle turns omitted) ..."] + tail
    text = "\n\n".join(lines + kept)
    return text[:budget].rstrip() + " …" if len(text) > budget else text


def discover_transcripts(
    claude_dir: Path | None = None,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """Find all non-temporary Claude Code session transcripts, sorted oldest -> newest."""
    root = claude_root(claude_dir) / "projects"
    if not root.exists():
        return []
    want_proj = slug(project) if project is not None else None
    found: list[dict[str, Any]] = []
    with suppress(OSError):
        for p in root.glob("*/*.jsonl"):
            if not p.is_file():
                continue
            cwd, proj, started = _inspect_header(p)
            if want_proj is None and is_temporary_folder(cwd):
                continue
            if want_proj is not None and proj != want_proj:
                continue
            stat = p.stat()
            found.append({
                "session_id": p.stem,
                "path": p,
                "project": proj,
                "started_at": started,
                "mtime": stat.st_mtime,
                "size": stat.st_size,
            })
    found.sort(key=lambda x: (x["started_at"] or "", x["mtime"], str(x["path"])))
    return found


def discover_memory_files(
    claude_dir: Path | None = None,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """Find Claude Code per-project memory/*.md files."""
    root = claude_root(claude_dir) / "projects"
    if not root.exists():
        return []
    want_proj = slug(project) if project is not None else None
    out: list[dict[str, Any]] = []
    with suppress(OSError):
        for proj_dir in sorted(root.iterdir()):
            mem_dir = proj_dir / "memory"
            if not mem_dir.is_dir():
                continue
            proj = ""
            for j in sorted(proj_dir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:1]:
                _, proj, _ = _inspect_header(j)
            proj = proj or slug(proj_dir.name)
            if want_proj is not None and proj != want_proj:
                continue
            for md in sorted(mem_dir.glob("*.md")):
                if md.is_file():
                    stat = md.stat()
                    out.append({
                        "session_id": f"claude-md:{proj}:{md.name}",
                        "path": md,
                        "project": proj,
                        "mtime": stat.st_mtime,
                        "size": stat.st_size,
                    })
    return out


def sync_transcript(
    db: MemoryDB,
    curator: Curator,
    path: Path,
    *,
    project: str = "",
    session_id: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally sync one .jsonl transcript from its saved byte_offset."""
    sid = session_id or path.stem
    prev = None if force else db.get_session(sid)
    start_offset = prev["byte_offset"] if prev else 0
    stat = path.stat()
    if prev and stat.st_size <= start_offset and stat.st_mtime <= prev["mtime"]:
        return {"session_id": sid, "project": project or prev["project"], "status": "unchanged", "facts": 0}

    if not project:
        _, project, _ = _inspect_header(path)
    delta = read_transcript_delta(path, start_offset)
    if not delta["turns"]:
        db.upsert_session(
            sid, project=project, path=str(path), title=delta["title"],
            started_at=delta["started_at"] or None, ended_at=delta["ended_at"] or None,
            byte_offset=delta["byte_offset"], mtime=stat.st_mtime,
        )
        return {"session_id": sid, "project": project, "status": "empty", "facts": 0}

    transcript_text = format_turns(delta["turns"], title=delta["title"])
    session_time = delta["ended_at"] or delta["started_at"] or datetime.fromtimestamp(stat.st_mtime).replace(microsecond=0).isoformat()
    clock = db.get_meta("clock") or ""
    ingest_at = max(to_ts(session_time) or clock, clock) if clock else to_ts(session_time)

    curated = curator.curate(
        db,
        transcript_text,
        project=project,
        source="user",
        date=ingest_at,
        session_id=sid,
        mode="session" if start_offset == 0 else "turn",
        extra_context={"session_date": session_time, "session_title": delta["title"]},
    )
    db.upsert_session(
        sid,
        project=project,
        path=str(path),
        title=delta["title"],
        started_at=delta["started_at"] or None,
        ended_at=delta["ended_at"] or None,
        byte_offset=delta["byte_offset"],
        mtime=stat.st_mtime,
        summary=curated["summary"],
        open_tasks=curated["open_tasks"],
        facts_delta=len(curated["results"]),
    )
    return {
        "session_id": sid,
        "project": project,
        "status": "synced",
        "facts": len(curated["results"]),
        "skipped_ops": len(curated["skipped"]),
        "summary": curated["summary"],
    }


def sync_memory_file(
    db: MemoryDB,
    curator: Curator,
    item: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Sync one Claude Code project memory/*.md file if modified since last sync."""
    sid, path, project = item["session_id"], item["path"], item["project"]
    prev = None if force else db.get_session(sid)
    if prev and item["mtime"] <= prev["mtime"] and item["size"] <= prev["byte_offset"]:
        return {"session_id": sid, "project": project, "status": "unchanged", "facts": 0}
    text = redact(path.read_text(encoding="utf-8", errors="replace")).strip()
    if not text:
        return {"session_id": sid, "project": project, "status": "empty", "facts": 0}
    file_time = datetime.fromtimestamp(item["mtime"]).replace(microsecond=0).isoformat()
    clock = db.get_meta("clock") or ""
    ingest_at = max(file_time, clock) if clock else file_time
    curated = curator.curate(
        db,
        f"Claude Code memory file ({path.name}):\n\n{_clip(text, MAX_TRANSCRIPT_CHARS)}",
        project=project,
        source="claude-memory",
        date=ingest_at,
        session_id=sid,
        mode="session",
        extra_context={"session_date": file_time, "from_file": str(path)},
    )
    db.upsert_session(
        sid,
        project=project,
        path=str(path),
        title=f"Claude memory: {path.name}",
        started_at=file_time,
        ended_at=file_time,
        byte_offset=item["size"],
        mtime=item["mtime"],
        summary=curated["summary"],
        open_tasks=curated["open_tasks"],
        facts_delta=len(curated["results"]),
    )
    return {"session_id": sid, "project": project, "status": "synced", "facts": len(curated["results"])}


def sync_all(
    db: MemoryDB,
    curator: Curator,
    *,
    claude_dir: Path | None = None,
    project: str | None = None,
    limit: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally extract all Claude Code sessions and memory files oldest -> newest."""
    transcripts = discover_transcripts(claude_dir=claude_dir, project=project)
    if limit is not None:
        transcripts = transcripts[-limit:]
    md_files = discover_memory_files(claude_dir=claude_dir, project=project)

    synced = skipped = failed = facts = 0
    errors: list[dict[str, str]] = []
    details: list[dict[str, Any]] = []

    for item in transcripts:
        try:
            res = sync_transcript(db, curator, item["path"], project=item["project"], session_id=item["session_id"], force=force)
            details.append(res)
            if res["status"] == "synced":
                synced += 1
                facts += res["facts"]
            else:
                skipped += 1
        except (CuratorError, OSError) as e:
            failed += 1
            errors.append({"session_id": item["session_id"], "error": str(e)})

    for item in md_files:
        try:
            res = sync_memory_file(db, curator, item, force=force)
            details.append(res)
            if res["status"] == "synced":
                synced += 1
                facts += res["facts"]
            else:
                skipped += 1
        except (CuratorError, OSError) as e:
            failed += 1
            errors.append({"session_id": item["session_id"], "error": str(e)})

    return {
        "discovered_sessions": len(transcripts),
        "discovered_memory_files": len(md_files),
        "synced": synced,
        "skipped": skipped,
        "failed": failed,
        "facts": facts,
        "errors": errors,
        "details": details,
    }
