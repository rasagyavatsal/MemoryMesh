"""Claude Code hooks and terminal-output fact extraction."""

from __future__ import annotations

import json
import re
import shlex
import sys
import time
from contextlib import suppress
from pathlib import Path

from . import paths
from .memory import MemoryMesh
from .models import LIVE_STATUSES
from .normalize import normalize_attribute, normalize_value, split_scope

MAX_ITEMS, MAX_FACTS, MIN_SCORE, MAX_REMINDERS = 8, 6, 2.0, 20
REMINDER = "MemoryMesh: if this message or your work on it brings lasting facts that aren't stored yet (about this project, or the user's machines and preferences), store them with `remember` as you go and mention them in one line; say nothing about memory otherwise."
STOPWORDS = set("a about after again all also am an and any are as at be been before but by can could did do does doing done for from get go going got had has have having he her here hey him his how i if in into is it its just know let like ll me more my need no not now of off ok okay on once one only or our out over please re s same should so some such than thanks that the their them then there these they this those to too try up us use using ve want was we were what when where which while who why will with would yes you your".split())
_STATING = re.compile(r"\b(?:is|are|was|were|isn't|aren't|wasn't|weren't|has|had|uses|used|runs|ran|lives|sits|points|listens|belongs|owns|owned|prefers|preferred|likes|moved|migrated|switched|changed|upgraded|downgraded|renamed|replaced|deployed|hosted|installed|stored|kept|located|based|called|named|always|never|usually|instead|default|anymore|remember|note|fyi|from now on|going forward)\b", re.I)
_SELF = re.compile(r"\b(?:i|i'm|i've|i'd|my|mine|we|we're|we've|our|ours)\b", re.I)
_VALUE, _NAME = re.compile(r"\d|(?<!\w)[~.]*[/\\][\w.-]|\b[\w-]+\.[a-z]{2,5}\b|@\w", re.I), re.compile(r"(?<![.!?:]\s)(?<=\s)[A-Z][\w-]+")

_V, _SV, _LV = ("--version",), ("--version", "-V"), ("--version", "-v")
_TOOL_GROUPS = [
    (_SV, "python python3 pip pip3 poetry conda deno rustc cargo psql postgres mysql"),
    (_LV, "node npm pnpm yarn bun tsc mvn gradle ruby gem bundle php perl docker make redis-server brew"),
    (_V, "pyenv dotnet sqlite3 cmake"), (_SV + ("version",), "uv"), (_V + ("version",), "git gh"),
    (_LV + ("-version", "version"), "terraform"), (("-version", "--version"), "java javac"),
    (("version",), "go"), (("version --client",), "kubectl"), (("-version",), "ffmpeg"),
]
_ALIAS = {"python3": "python", "pip3": "pip", "tsc": "typescript", "rustc": "rust", "bundle": "bundler", "redis-server": "redis", "brew": "homebrew"}
TOOLS = {t: (f"{_ALIAS.get(t, t)}_version", flags) for flags, ts in _TOOL_GROUPS for t in ts.split()}
PROJECT_WRAPPERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("npx",), ("bunx",), ("pnpm", "exec"))
PROJECT_DIRS = re.compile(r"^(\.{1,2}/|\.?venv/|env/|node_modules/)")
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)*(?:[-+]?(?:a|b|rc|alpha|beta|dev)\.?\d*)?)|(?<=[a-z])(\d+\.\d+(?:\.\d+)*)")
QUOTED = re.compile(r'version "(\d+(?:\.\d+)*)"')
FAILED = re.compile(r"command not found|not recognized as|no such file|unknown option|illegal option|invalid option|^\s*(?:[\w./-]+: )?(?:fatal|error)\b|^\s*usage:", re.I | re.M)
REDIRECT, SPLIT = re.compile(r"\s+\d?>&\d|\s+\d?>{1,2}\s*/dev/null"), re.compile(r"\s*(?:&&|;)\s*")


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
    facts = [_read_one(p, line) for p, line in zip(parts, lines)] if len(lines) == len(parts) else []
    return facts if facts and all(facts) else []  # type: ignore[return-value]


def fact_line(project: str, subject: str, attribute: str, context: str, values: list, status: str | None) -> str:
    suffix = ("  [disputed: sources disagree and a question is open; don't pick one]" if status == "disputed"
              else "  [stale: something it depends on, or its file, changed; re-confirm before relying on it]" if status == "stale" else "")
    return f"- {'[' + project + '] ' if project else ''}{subject}.{attribute}{' (' + context + ')' if context else ''} = {' / '.join(map(str, values))}{suffix}"


def _event(stdin: str) -> dict:
    with suppress(json.JSONDecodeError):
        if stdin.strip() and isinstance(ev := json.loads(stdin), dict):
            return ev
    return {}


_open = lambda db: None if (p := db or paths.personal_db()) != ":memory:" and not Path(p).exists() else MemoryMesh(p)
states_facts = lambda text: bool(_VALUE.search(text)) or (len(text.split()) >= 3 and bool(_STATING.search(text) or _SELF.search(text) or _NAME.search(text)))


def session_start(stdin: str = "", db: str | None = None) -> str:
    event = _event(stdin)
    if (memory := _open(db)) is None:
        return ""
    try:
        project = paths.detect_project(event.get("cwd") or None)
        with suppress(Exception):
            memory.check_files(project)
        seen, profile = memory.attention(project), []
        with suppress(Exception):
            profile = memory.profile(project, flagged=False)
        questions, stale = seen["questions"], seen["stale"]
        if not (profile or questions or stale):
            return ""
        lines = [f"MemoryMesh, the user's personal memory ({f'project {project!r} and ' if project else ''}global facts):"]
        if profile:
            lines += ["Facts most likely to matter here, latest confirmed first (use them rather than asking again, and recall for more):",
                      *(fact_line(p["project"], p["subject"], p["attribute"], p["context"] or "", [p["value"]] if p["value"] is not None else p.get("values", []), p["status"]) for p in profile)]
        if questions:
            lines += ["Open questions (tell the user when relevant; only they can answer, with resolve_question):",
                      *(f"- #{q['id']} {'[' + q['project'] + '] ' if q['project'] else ''}{q['question']}" for q in questions[:MAX_ITEMS])]
        if stale:
            lines += ["Stale facts (re-confirm before relying on them, and store them again once you have):",
                      *(f"- {'[' + s['project'] + '] ' if s['project'] else ''}{s['subject']}.{s['attribute']}{'@' + s['context'] if s['context'] else ''} = {s['value']} ({s['reason'].removeprefix('Stale: ').removesuffix(' Needs re-confirmation.')})" for s in stale[:MAX_ITEMS])]
        if more := max(0, len(questions) - MAX_ITEMS) + max(0, len(stale) - MAX_ITEMS):
            lines.append(f"({more} more: call open_questions)")
        return "\n".join(lines)
    finally:
        memory.store.conn.close()


def _remind(session_id: object) -> bool:
    if not (name := re.sub(r"[^A-Za-z0-9_-]", "", session_id)[:80] if isinstance(session_id, str) else ""):
        return True
    with suppress(OSError, ValueError):
        folder = paths.home() / "reminders"
        path = folder / name
        if path.exists():
            count = int(path.read_text().strip() or 0)
        else:
            count = 0
            folder.mkdir(parents=True, exist_ok=True)
            for f in folder.iterdir():
                if f.stat().st_mtime < time.time() - 172800:
                    f.unlink(missing_ok=True)
        if count >= MAX_REMINDERS:
            return False
        path.write_text(str(count + 1))
    return True


def prompt(stdin: str = "", db: str | None = None) -> str:
    event = _event(stdin)
    text = event.get("prompt") or ""
    if not text.strip() or text.lstrip().startswith("/"):
        return ""
    facts = ""
    if (memory := _open(db)) is not None:
        try:
            project = paths.detect_project(event.get("cwd") or None)
            words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1 and w not in STOPWORDS}
            slots: dict[tuple, float] = {}
            for r in memory.store.search(words):
                proj, bare = split_scope(r["subject_norm"])
                if not proj or proj == project:
                    ctx = r["context"] or ""
                    score = 2.0 * len(words & set(bare.split("-"))) + 1.5 * len(words & set(r["attribute_norm"].split("_"))) + len(words & set(re.findall(r"[a-z0-9]+", ctx.lower()))) + len(words & set(r["value_norm"].split()))
                    slots[(proj, bare, r["attribute_norm"], ctx)] = max(slots.get((proj, bare, r["attribute_norm"], ctx), 0), score)
            strong = {(k[0], k[1]) for k, s in slots.items() if s >= MIN_SCORE}
            picked = sorted((k for k, s in slots.items() if s >= MIN_SCORE or (k[0], k[1]) in strong), key=lambda k: -slots[k])[:MAX_FACTS]
            lines = [fact_line(p, b, a, c, vals, ans.get("status")) for p, b, a, c in picked
                     for ans in [memory.current(b, a, c or None, project=p)] if (vals := ans.get("values") or ([ans["value"]] if ans.get("value") else []))]
            if lines:
                facts = "\n".join(["MemoryMesh facts that may bear on this message (use them rather than asking again, and recall for more):", *lines])
        finally:
            memory.store.conn.close()
    return "\n".join(p for p in (facts, REMINDER if states_facts(text) and _remind(event.get("session_id")) else "") if p)


def tool_output(stdin: str = "", db: str | None = None) -> str:
    event = _event(stdin)
    resp = event.get("tool_response") or {}
    if event.get("tool_name") != "Bash" or not (isinstance(resp, str) or (isinstance(resp, dict) and not resp.get("interrupted"))):
        return ""
    output = resp if isinstance(resp, str) else ((resp.get("stdout") or "") if (resp.get("stdout") or "").strip() else (resp.get("stderr") or ""))
    if not (facts := read_terminal((event.get("tool_input") or {}).get("command") or "", output if isinstance(output, str) else "")):
        return ""
    new: list[tuple[tuple[str, str, str], list[str]]] = [(f, []) for f in facts]
    if (memory := _open(db)) is not None:
        try:
            project, aliases, kept = paths.detect_project(event.get("cwd") or None), memory.store.aliases("attribute"), []
            for attr, val, where in facts:
                a = normalize_attribute(attr, aliases)
                v = normalize_value(val, a)
                live = [(split_scope(r.subject_norm), r) for r in memory.store.rows_at(None, attribute_norm=a) if r.status in LIVE_STATUSES and split_scope(r.subject_norm)[0] in (project, "")]
                if not any(r.value_norm == v for _, r in live):
                    kept.append(((attr, val, where), [f"{'[' + p + '] ' if p else ''}{b}.{attr} = {r.value}" for (p, b), r in live if bool(p) == (where == "project")]))
            new = kept
        except Exception:
            pass
        finally:
            memory.store.conn.close()
    if not new:
        return ""
    stated = [f"{a} = {v} for {'this machine' if w == 'machine' else 'this project' + chr(39) + 's environment'}" + (f", while memory has {' and '.join(o[:2])}" if o else "") for (a, v, w), o in new]
    scopes = [s for ok, s in ((any(w == "machine" for (_, _, w), _ in new), 'scope "global" and the subject memory uses for this machine'),
                              (any(w == "project" for (_, _, w), _ in new), "the default project scope for this project's environment")) if ok]
    ctx = f"MemoryMesh: that output states {'; '.join(stated)}. If it is worth keeping, store it with `remember` (source \"terminal\", origin \"tool\", {', or '.join(scopes)}) and mention it in one line; otherwise say nothing about it."
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}})


HOOKS = {"session-start": session_start, "prompt": prompt, "tool-output": tool_output}


def main(name: str) -> int:
    if name not in HOOKS:
        print(f"unknown hook: {name}", file=sys.stderr)
        return 2
    try:
        if text := HOOKS[name](sys.stdin.read() if not sys.stdin.isatty() else ""):
            print(text)
    except Exception as e:
        print(f"MemoryMesh hook could not read the memory: {e}", file=sys.stderr)
    return 0
