"""Claude Code hooks: automatic session sync, active recall, Stop after-answer checks and updates, and tool checks."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import conflicts, embeddings, notes, paths, sync
from .curator import Curator, CuratorError, find_claude
from .db import LIVE_STATUSES, MemoryDB, attr_slug

MAX_ITEMS = 8
MAX_FACTS = 6
BG_SYNC_COOLDOWN_SEC = 300
BG_SYNC_LIMIT = 5
PENDING_NOTE = "answer_note:"
RECALLED = "recalled:"
SAVED = "saved:"


def _in_curator() -> bool:
    return os.environ.get("MEMORYMESH_IN_CURATOR") == "1"

_STATING = re.compile(
    r"\b(?:is|are|was|were|isn't|aren't|wasn't|weren't|has|had|uses|used|runs|ran|lives|sits|points|"
    r"listens|belongs|owns|owned|prefers|preferred|likes|moved|migrated|switched|changed|upgraded|"
    r"downgraded|renamed|replaced|deployed|hosted|installed|stored|kept|located|based|called|named|"
    r"always|never|usually|instead|default|anymore|remember|note|fyi|from now on|going forward|decided|fixed|configured)\b",
    re.I,
)
_SELF = re.compile(r"\b(?:i|i'm|i've|i'd|my|mine|we|we're|we've|our|ours)\b", re.I)
_VALUE = re.compile(r"\d|(?<!\w)[~.]*[/\\][\w.-]|\b[\w-]+\.[a-z]{2,5}\b|@\w", re.I)
_NAME = re.compile(r"(?<![.!?:]\s)(?<=\s)[A-Z][\w-]+")

_V, _SV, _LV = ("--version",), ("--version", "-V"), ("--version", "-v")
_TOOL_GROUPS = [
    (_SV, "python python3 pip pip3 poetry conda deno rustc cargo psql postgres mysql"),
    (_LV, "node npm pnpm yarn bun tsc mvn gradle ruby gem bundle php perl docker make redis-server brew"),
    (_V, "pyenv dotnet sqlite3 cmake"),
    (_SV + ("version",), "uv"),
    (_V + ("version",), "git gh"),
    (_LV + ("-version", "version"), "terraform"),
    (("-version", "--version"), "java javac"),
    (("version",), "go"),
    (("version --client",), "kubectl"),
    (("-version",), "ffmpeg"),
]
_ALIAS = {"python3": "python", "pip3": "pip", "tsc": "typescript", "rustc": "rust", "bundle": "bundler", "redis-server": "redis", "brew": "homebrew"}
TOOLS = {t: (f"{_ALIAS.get(t, t)}_version", flags) for flags, ts in _TOOL_GROUPS for t in ts.split()}
PROJECT_WRAPPERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("npx",), ("bunx",), ("pnpm", "exec"))
PROJECT_DIRS = re.compile(r"^(\.{1,2}/|\.?venv/|env/|node_modules/)")
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*(?:[-+]?(?:a|b|rc|alpha|beta|dev)\.?\d*)?)|(?<=[a-z])(\d+\.\d+(?:\.\d+)*)")
QUOTED = re.compile(r'version "(\d+(?:\.\d+)*)"')
FAILED = re.compile(r"command not found|not recognized as|no such file|unknown option|illegal option|invalid option|^\s*(?:[\w./-]+: )?(?:fatal|error)\b|^\s*usage:", re.I | re.M)
REDIRECT, SPLIT = re.compile(r"\s+\d?>&\d|\s+\d?>{1,2}\s*/dev/null"), re.compile(r"\s*(?:&&|;)\s*")


def states_facts(text: str) -> bool:
    """Fast local heuristic (<1 ms) checking whether text likely states a lasting fact."""
    return bool(_VALUE.search(text)) or (
        len(text.split()) >= 3 and bool(_STATING.search(text) or _SELF.search(text) or _NAME.search(text))
    )


def _read_one(command: str, output: str) -> tuple[str, str, str] | None:
    cmd = REDIRECT.sub("", command).strip()
    if not cmd or re.search(r"[|&;<>`$()\\\n]", cmd):
        return None
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]):
        words = words[1:]
    where = "machine"
    for w in PROJECT_WRAPPERS:
        if tuple(words[:len(w)]) == w:
            words, where = words[len(w):], "project"
            break
    if not words:
        return None
    where = "project" if PROJECT_DIRS.match(words[0]) else where
    tool, args = re.sub(r"^(python3|pip3)\.\d+$", r"\1", words[0].rsplit("/", 1)[-1]), " ".join(words[1:])
    if tool == "brew" and words[1:2] == ["info"]:
        names = [a for a in words[2:] if not a.startswith("-")]
        if len(names) != 1 or FAILED.search(output) or re.search(r"^Not installed$", output, re.M):
            return None
        name = names[0].rsplit("/", 1)[-1]
        found = re.findall(rf"^{re.escape(name)} (\d\S*)(.*)$", output, re.M) or re.findall(rf"^\S*/(?:Cellar|Caskroom)/{re.escape(name)}/(\d\S*)(.*)$", output, re.M)
        if len(found) > 1:
            found = [f for f in found if "[Linked]" in f[1] or f[1].rstrip().endswith("*")]
        return (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + "_version", re.sub(r"_\d+$", "", found[0][0]), "machine") if len(found) == 1 else None
    if tool == "git" and words[1:2] == ["config"]:
        flags, keys, val = {a for a in words[2:] if a.startswith("--")}, [a for a in words[2:] if not a.startswith("--")], output.strip()
        if len(keys) == 1 and keys[0] in ("user.name", "user.email") and not (flags - {"--global", "--get"}) and val and "\n" not in val and not FAILED.search(val):
            return ("git_" + keys[0].replace(".", "_"), val, "machine" if "--global" in flags else "project")
    elif tool in TOOLS and args in TOOLS[tool][1] and not FAILED.search(output):
        for line in output.strip().splitlines()[:4]:
            if m := (QUOTED.search(line) or VERSION.search(line)):
                return (TOOLS[tool][0], m.group(1) or m.group(2), where)
    elif tool == "sw_vers" and args in ("", "-productVersion", "--productVersion"):
        m = re.search(r"ProductVersion:\s*(\d+(?:\.\d+)*)\s*$", output, re.M) if not args else re.fullmatch(r"\s*(\d+(?:\.\d+)*)\s*", output)
        return ("macos_version", m.group(1), "machine") if m else None
    elif tool in ("uname", "arch") and args == ("-m" if tool == "uname" else ""):
        val = output.strip()
        return ("cpu_architecture", val, "machine") if re.fullmatch(r"[A-Za-z0-9_]+", val) and not FAILED.search(val) else None
    return None


def read_terminal(command: str, output: str) -> list[tuple[str, str, str]]:
    if not command or not output or not output.strip():
        return []
    parts = [p for p in SPLIT.split(command.strip()) if p]
    if len(parts) == 1:
        return [f] if (f := _read_one(parts[0], output)) else []
    lines = [line for line in output.strip().splitlines() if line.strip()]
    facts = [_read_one(p, line) for p, line in zip(parts, lines, strict=True)] if len(lines) == len(parts) else []
    return [f for f in facts if f is not None] if facts and all(facts) else []


def fact_line(project: str, subject: str, attribute: str, context: str, values: list, status: str | None) -> str:
    suffix = (
        "  [disputed: sources disagree and a question is open; ask the user instead of guessing]" if status == "disputed"
        else "  [stale: a dependency or source file changed; re-confirm before relying on it]" if status == "stale"
        else ""
    )
    return f"- {'[' + project + '] ' if project else ''}{subject}.{attribute}{' (' + context + ')' if context else ''} = {' / '.join(map(str, values))}{suffix}"


def _event(stdin: str) -> dict[str, Any]:
    with suppress(json.JSONDecodeError):
        if stdin.strip() and isinstance(ev := json.loads(stdin), dict):
            return ev
    return {}


def _open_existing(db: str | None) -> MemoryDB | None:
    p = db or paths.personal_db()
    if p != ":memory:" and not Path(p).exists():
        return None
    return MemoryDB(p, embedder=embeddings.from_env())


def _maybe_spawn_bg_sync(db_path: str | None, project: str) -> bool:
    """Trigger a debounced, single-instance background sync of recent ~/.claude/ sessions on SessionStart."""
    if _in_curator() or os.environ.get("MEMORYMESH_NO_BG_SYNC") == "1" or (db_path and db_path == ":memory:"):
        return False
    if find_claude() is None:
        return False
    with sync.sync_lock() as free:
        if not free:
            return False
    stamp = paths.home() / ".last_sync_spawn"
    with suppress(OSError, ValueError):
        if stamp.exists() and time.time() - float(stamp.read_text().strip() or 0) < BG_SYNC_COOLDOWN_SEC:
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(time.time()))
    cmd = [sys.executable, "-m", "memorymesh", "sync", "--quiet", "--limit", str(BG_SYNC_LIMIT)]
    if db_path:
        cmd += ["--db", db_path]
    if project:
        cmd += ["--project", project]
    with suppress(OSError):
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    return False


def session_start(stdin: str = "", db: str | None = None, *, auto_sync: bool = True) -> str:
    """SessionStart hook: check watched files, trigger background sync, inject compact memory briefing."""
    if _in_curator():
        return ""
    event = _event(stdin)
    project = paths.detect_project(event.get("cwd") or None)
    if auto_sync:
        _maybe_spawn_bg_sync(db, project)
    memory = _open_existing(db)
    if memory is None:
        return ""
    try:
        with suppress(Exception):
            memory.check_files(project)
        profile = memory.profile(project, limit=8)
        seen = memory.attention(project)
        questions, stale = seen["questions"], seen["stale"]
        recent_sessions = [
            s for s in memory.list_sessions(project, limit=3)
            if s.get("summary") or s.get("open_tasks")
        ][:2]
        if not (profile or questions or stale or recent_sessions):
            return ""
        lines = [f"MemoryMesh personal memory ({f'project {project!r} and ' if project else ''}global facts):"]
        if profile:
            lines.append("Active facts (use these automatically rather than asking again):")
            lines.extend(
                fact_line(p["project"], p["subject"], p["attribute"], p["context"], [p["value"]], p["status"])
                for p in profile
            )
        if recent_sessions:
            lines.append("Recent session continuity:")
            for s in recent_sessions:
                label = s["title"] or s["session_id"][:12]
                part = s["summary"] or ""
                if s["open_tasks"]:
                    part = f"{part} Next: {'; '.join(s['open_tasks'][:2])}." if part else f"Next: {'; '.join(s['open_tasks'][:2])}."
                lines.append(f"- [{s['project'] or 'global'}] {label}: {part}")
        if questions:
            lines.append("Open disputes (ask the user when relevant; only they can resolve via resolve_dispute):")
            lines.extend(
                f"- #{q['id']} {'[' + q['project'] + '] ' if q['project'] else ''}{q['question']}"
                for q in questions[:MAX_ITEMS]
            )
        if stale:
            lines.append("Stale facts (re-confirm before relying on them):")
            lines.extend(
                f"- {'[' + s['project'] + '] ' if s['project'] else ''}{s['subject']}.{s['attribute']}"
                f"{'@' + s['context'] if s['context'] else ''} = {s['value']} ({s['reason']})"
                for s in stale[:MAX_ITEMS]
            )
        if more := max(0, len(questions) - MAX_ITEMS) + max(0, len(stale) - MAX_ITEMS):
            lines.append(f"({more} more items waiting — check via search_memory(attention=True) or run `memorymesh ui`)")
        return "\n".join(lines)
    finally:
        memory.close()


def prompt(stdin: str = "", db: str | None = None) -> str:
    """UserPromptSubmit hook: actively search MemoryMesh and inject matching facts + dependents."""
    if _in_curator():
        return ""
    event = _event(stdin)
    text = (event.get("prompt") or "").strip()
    if not text or text.startswith("/"):
        return ""
    memory = _open_existing(db)
    if memory is None:
        return ""
    try:
        project = paths.detect_project(event.get("cwd") or None)
        sid = str(event.get("session_id") or "").strip()
        note = memory.pop_meta(PENDING_NOTE + sid) if sid else None
        lines = [
            "MemoryMesh showed the user this note under your last answer:",
            note,
            "If the user's message responds to it (says which value is correct, or that something saved is wrong), update "
            "memory to match with update_memory (or resolve_dispute for an open dispute). Otherwise leave memory as it is.",
            "",
        ] if note else []
        hits = memory.search(text, project=project, limit=MAX_FACTS)
        if sid:  # kept for the Stop hook, which notes facts found here that the answer leaves out
            memory.put_meta(RECALLED + sid, json.dumps([
                {k: h.get(k) for k in ("project", "subject", "attribute", "context", "values", "status")} for h in hits
            ]))
        if not hits:
            return "\n".join(lines).strip()
        lines.append("MemoryMesh relevant facts (use automatically; call search_memory or inspect_memory for deeper history or past dates):")
        facts_from = len(lines)
        for h in hits:
            vals = h["values"] or ([h["value"]] if h["value"] else [])
            if not vals:
                continue
            lines.append(fact_line(h["project"], h["subject"], h["attribute"], h["context"], vals, h["status"]))
            for d in h.get("dependents") or []:
                lines.append(
                    f"  -> depends on this: {'[' + d['project'] + '] ' if d['project'] else ''}"
                    f"{d['subject']}.{d['attribute']} = {d['value']} [{d['status']}]"
                )
        if len(lines) == facts_from:
            lines.pop()
        return "\n".join(lines).strip()
    finally:
        memory.close()


def _extract_turn_payload(event: dict[str, Any], db_path: str | None) -> dict[str, Any] | None:
    """Slice out only the newest turn from transcript_path (plus last_assistant_message)."""
    project = paths.detect_project(event.get("cwd") or None)
    sid = str(event.get("session_id") or "").strip()
    tpath_raw = str(event.get("transcript_path") or "").strip()
    last_reply = str(event.get("last_assistant_message") or "").strip()

    turns: list[dict[str, str]] = []
    title = started = ended = ""
    byte_offset = 0
    mtime = 0.0

    if tpath_raw and Path(tpath_raw).is_file():
        tpath = Path(tpath_raw)
        sid = sid or tpath.stem
        prev_offset = 0
        if (mem := _open_existing(db_path)) is not None:
            try:
                prev = mem.get_session(sid)
                prev_offset = prev["byte_offset"] if prev else 0
            finally:
                mem.close()
        delta = sync.read_transcript_delta(tpath, prev_offset)
        turns = delta["turns"]
        title, started, ended = delta["title"], delta["started_at"], delta["ended_at"]
        byte_offset = delta["byte_offset"]
        with suppress(OSError):
            mtime = tpath.stat().st_mtime

    if last_reply and (not turns or turns[-1]["role"] != "assistant" or last_reply[:80] not in turns[-1]["text"]):
        turns.append({"role": "assistant", "text": last_reply[:1200], "at": ended})

    if not turns:
        return None
    combined = " ".join(t["text"] for t in turns)
    worth = len(combined) >= 20 and states_facts(combined)
    return {
        "session_id": sid,
        "project": project,
        "transcript_path": tpath_raw,
        "title": title,
        "started_at": started,
        "ended_at": ended,
        "byte_offset": byte_offset,
        "mtime": mtime,
        "turns": turns,
        "worth_curating": worth,
    }


def after_answer_worker(payload: dict[str, Any], db: str | None = None, curator: Curator | None = None) -> dict[str, Any]:
    """Process one completed Claude turn and update MemoryDB via the Curator."""
    db_path = db or paths.personal_db()
    memory = MemoryDB(db_path)
    try:
        sid = payload.get("session_id") or ""
        project = payload.get("project") or ""
        turns = payload.get("turns") or []
        text = sync.format_turns(turns, title=payload.get("title") or "")
        curated = {"results": [], "summary": "", "open_tasks": [], "skipped": []}
        failed = False
        if text and payload.get("worth_curating", True):
            cur = curator or Curator()
            extra: dict[str, Any] = {"session_title": payload.get("title") or ""}
            if payload.get("conflicts"):
                extra["answer_conflicts_with_memory"] = {
                    "note": "The assistant's answer disagreed with memory on these points and the user has been asked which is "
                            "correct. Do not record the assistant's values for them; only the user's reply settles them.",
                    "points": payload["conflicts"],
                }
            try:
                curated = cur.curate(
                    memory, text, project=project, source="user",
                    session_id=sid, mode="turn", extra_context=extra,
                )
            except CuratorError:
                failed = True
        if sid and (saved := notes.saved_lines(curated.get("results") or [])):
            earlier = json.loads(memory.get_meta(SAVED + sid) or "[]")  # shown under the next answer
            memory.put_meta(SAVED + sid, json.dumps(earlier + saved))
        if sid and not failed:
            memory.upsert_session(
                sid,
                project=project,
                path=payload.get("transcript_path") or "",
                title=payload.get("title") or "",
                started_at=payload.get("started_at") or None,
                ended_at=payload.get("ended_at") or None,
                byte_offset=int(payload.get("byte_offset") or 0),
                mtime=float(payload.get("mtime") or 0.0),
                summary=curated.get("summary") or "",
                open_tasks=curated.get("open_tasks") or None,
                facts_delta=len(curated.get("results") or []),
            )
        return {"updated": len(curated.get("results") or []), "session_id": sid, "failed": failed}
    finally:
        memory.close()


def _check_answer(event: dict[str, Any], payload: dict[str, Any] | None, db: str | None) -> dict[str, Any] | None:
    """Build the note for this answer and keep it for the next prompt, so Claude knows what the user was shown."""
    answer = str(event.get("last_assistant_message") or "")
    if not answer.strip() and payload:
        answer = next((t["text"] for t in reversed(payload["turns"]) if t["role"] == "assistant"), "")
    memory = _open_existing(db)
    if memory is None:
        return None
    try:
        sid = str(event.get("session_id") or "").strip()
        recalled = json.loads(memory.pop_meta(RECALLED + sid) or "[]") if sid else []
        saved = json.loads(memory.pop_meta(SAVED + sid) or "[]") if sid else []
        note = notes.build(memory, answer, paths.detect_project(event.get("cwd") or None), recalled=recalled, saved=saved)
        if sid and (text := notes.render(note)):
            memory.put_meta(PENDING_NOTE + sid, text)
        return note
    finally:
        memory.close()


def after_answer(
    stdin: str = "",
    db: str | None = None,
    *,
    background: bool = True,
    curator: Curator | None = None,
) -> str:
    """Stop hook: after every Claude reply, show a MemoryMesh note under it if useful, then update memory in the background.

    The answer itself is never changed. The note says where it disagrees with memory (asking which is correct),
    what a change in it affects, which facts memory has that it left out, and what was saved from the last exchange.
    """
    if _in_curator():
        return ""
    event = _event(stdin)
    if not event or event.get("stop_hook_active"):
        return ""
    payload = _extract_turn_payload(event, db)
    note = None
    with suppress(Exception):
        note = _check_answer(event, payload, db)
    if payload is not None:
        payload["conflicts"] = [conflicts.describe(n) for n in (note or {}).get("conflicts", [])]
        _update_memory(payload, db, background=background, curator=curator)
    text = notes.render(note) if note else ""
    return json.dumps({"systemMessage": text}) if text else ""


def _update_memory(payload: dict[str, Any], db: str | None, *, background: bool, curator: Curator | None) -> None:
    if not payload["worth_curating"]:
        if payload["session_id"] and (mem := _open_existing(db)) is not None:
            try:
                mem.upsert_session(
                    payload["session_id"], project=payload["project"], path=payload["transcript_path"],
                    byte_offset=payload["byte_offset"], mtime=payload["mtime"],
                )
            finally:
                mem.close()
        return
    if not background:
        after_answer_worker(payload, db=db, curator=curator)
        return
    if find_claude() is None:
        return
    cmd = [sys.executable, "-m", "memorymesh", "hook", "after-answer-worker"]
    env = {**os.environ, **({"MEMORYMESH_DB": db} if db else {})}
    with suppress(OSError):
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True,
        )
        if proc.stdin:
            proc.stdin.write(json.dumps(payload).encode("utf-8"))
            proc.stdin.close()


def tool_output(stdin: str = "", db: str | None = None) -> str:
    """PostToolUse hook: spot lasting facts in Bash output and detect edits to watched files."""
    if _in_curator():
        return ""
    event = _event(stdin)
    tool_name = event.get("tool_name") or ""
    tool_input = event.get("tool_input") or {}
    project = paths.detect_project(event.get("cwd") or None)

    if tool_name in ("Edit", "Write", "MultiEdit"):
        raw_path = tool_input.get("file_path") or tool_input.get("path") or ""
        if not raw_path:
            return ""
        edited = paths.resolve(str(raw_path), event.get("cwd") or None)
        memory = _open_existing(db)
        if memory is None:
            return ""
        try:
            flagged = [f for f in memory.check_files(project) if f["file"] == edited]
            if not flagged:
                return ""
            names = ", ".join(f"{f['subject']}.{f['attribute']}" for f in flagged[:4])
            ctx = f"MemoryMesh: editing {Path(edited).name} marked {names} stale. Update memory if the value changed."
            return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}})
        finally:
            memory.close()

    resp = event.get("tool_response") or {}
    if tool_name != "Bash" or not (isinstance(resp, str) or (isinstance(resp, dict) and not resp.get("interrupted"))):
        return ""
    output = resp if isinstance(resp, str) else ((resp.get("stdout") or "") if (resp.get("stdout") or "").strip() else (resp.get("stderr") or ""))
    facts = read_terminal(tool_input.get("command") or "", output if isinstance(output, str) else "")
    if not facts:
        return ""
    unseen: list[tuple[str, str, str]] = []
    memory = _open_existing(db)
    if memory is not None:
        try:
            active_rows = [r for r in memory._rows_at(None) if r.status in LIVE_STATUSES and r.project in (project, "")]
            for attr, val, where in facts:
                a_norm = attr_slug(attr)
                if not any(r.attribute == a_norm and r.value.lower() == val.lower() for r in active_rows):
                    unseen.append((attr, val, where))
        finally:
            memory.close()
    else:
        unseen = list(facts)
    if not unseen:
        return ""
    stated = "; ".join(f"{a} = {v} ({'machine' if w == 'machine' else 'project'})" for a, v, w in unseen)
    ctx = f"MemoryMesh: terminal output states {stated}. Call update_memory if worth keeping (source='terminal', origin='tool')."
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}})


HOOKS = {
    "session-start": session_start,
    "prompt": prompt,
    "after-answer": after_answer,
    "tool-output": tool_output,
}


def main(name: str) -> int:
    if _in_curator():
        return 0
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if name == "after-answer-worker":
        with suppress(Exception):
            if payload := _event(raw):
                after_answer_worker(payload)
        return 0
    if name not in HOOKS:
        print(f"unknown hook: {name}", file=sys.stderr)
        return 2
    try:
        if text := HOOKS[name](raw):
            print(text)
    except Exception as e:
        print(f"MemoryMesh hook error: {e}", file=sys.stderr)
    return 0
