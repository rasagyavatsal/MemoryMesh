"""Streamlined agent-first MCP server exposing MemoryMesh tools over stdio."""

from __future__ import annotations

import argparse
import os
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import embeddings, paths, sync
from .curator import Curator, CuratorError
from .db import MemoryDB, attr_slug

ClientName = Literal["code", "desktop"]

CODE_INSTRUCTIONS = (
    "MemoryMesh is the user's personal bitemporal long-term memory graph across projects. "
    "When MemoryMesh hooks are active (Claude Code), relevant facts are injected automatically and updates run in the background; "
    "if no MemoryMesh context was injected in this session (e.g. Claude Desktop or Cowork plugin mode), proactively call `search_memory` before answering about the user's preferences, setup, projects, or past work, "
    "and proactively call `update_memory` with structured fields (`action`, `subject`, `attribute`, `value`, `target_id`) whenever the user states a lasting fact, change, or correction. "
    "Call `search_memory` for keyword/semantic lookups (or with `attention=True` to list open disputes and stale facts), "
    "`inspect_memory` for a subject's full history, links, or bitemporal `as_of`/`believed_at` time travel, "
    "`update_memory` to store/update/retract a fact immediately (either as a plain-English `note` or structured graph op), "
    "`sync_sessions` to extract unsynced ~/.claude/ sessions on demand, and `resolve_dispute` ONLY after the user answers an open dispute. "
    "Never store or quote secrets—store where the secret lives instead. Only call `purge_memory` when the user explicitly asks to wipe a value from history."
)

DESKTOP_INSTRUCTIONS = (
    "MemoryMesh is the user's personal bitemporal long-term memory graph shared across all projects and Claude apps. "
    "Because Claude Desktop does not run automatic lifecycle hooks, YOU are responsible for proactive recall and updates: "
    "1) Before answering questions involving the user's preferences, setup, projects, tools, servers, or past decisions, proactively call `search_memory` (or `inspect_memory` for version history or past dates, and `search_memory(attention=True)` for open disputes/stale facts). "
    "2) Whenever the user states a lasting fact, preference, decision, version/config change, or correction, proactively call `update_memory` right away without waiting to be asked. "
    "Check existing facts first (`search_memory` / `inspect_memory`), pick the right `action` (`add`, `reinforce`, `modify`, `replace`, `correct`, `coexist`, `dispute`, `retract`, or `historical`, with `target_id` when updating an existing fact), and pass structured fields directly (`subject`, `attribute`, `value`, `scope`='global' or `project`) so it works without requiring the `claude` CLI. "
    "3) Never guess on `[disputed]` or `[stale]` facts—surface them to the user and call `resolve_dispute` ONLY after they confirm. "
    "4) Never store or quote secrets—store where the secret lives instead. Only call `purge_memory` when explicitly asked."
)

INSTRUCTIONS = CODE_INSTRUCTIONS

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)

ActionName = Literal[
    "add", "reinforce", "modify", "replace", "correct",
    "coexist", "reject", "dispute", "retract", "historical",
]
OriginName = Literal["tool", "file", "user", "docs", "agent", "inferred", "chat", "web"]


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ValueError, KeyError, CuratorError) as e:
        raise ToolError(str(e).strip("'\"")) from e


def open_db() -> MemoryDB:
    return MemoryDB(paths.personal_db(), embedder=embeddings.from_env())


def format_briefing(db: MemoryDB, project: str = "", limit: int = 10) -> str:
    """Render a compact summary of active facts, recent sessions, open disputes, and stale items."""
    scope = project or None
    with suppress(Exception):
        db.check_files(scope)
    profile = db.profile(scope, limit=limit)
    seen = db.attention(scope)
    questions, stale = seen["questions"], seen["stale"]
    recent = [
        s for s in db.list_sessions(scope, limit=3)
        if s.get("summary") or s.get("open_tasks")
    ][:2]
    if not (profile or questions or stale or recent):
        return ""
    lines = ["MemoryMesh briefing:"]
    if profile:
        lines.append("Active facts:")
        for p in profile:
            tag = f"[{p['project']}] " if p["project"] else ""
            ctx = f" ({p['context']})" if p["context"] else ""
            note = f" [{p['status']}]" if p["status"] in ("disputed", "stale") else ""
            lines.append(f"- {tag}{p['subject']}.{p['attribute']}{ctx} = {p['value']}{note}")
    if recent:
        lines.append("Recent sessions:")
        for s in recent:
            label = s["title"] or s["session_id"][:12]
            part = s["summary"] or ""
            if s["open_tasks"]:
                nxt = f"Next: {'; '.join(s['open_tasks'][:2])}."
                part = f"{part} {nxt}" if part else nxt
            lines.append(f"- [{s['project'] or 'global'}] {label}: {part}")
    if questions:
        lines.append("Open disputes (ask the user before calling resolve_dispute):")
        for q in questions[:8]:
            tag = f"[{q['project']}] " if q["project"] else ""
            lines.append(f"- #{q['id']} {tag}{q['question']}")
    if stale:
        lines.append("Stale facts (re-confirm before relying on them):")
        for s in stale[:8]:
            tag = f"[{s['project']}] " if s["project"] else ""
            ctx = f"@{s['context']}" if s["context"] else ""
            lines.append(f"- {tag}{s['subject']}.{s['attribute']}{ctx} = {s['value']} ({s['reason']})")
    return "\n".join(lines)


def build_server(
    db: MemoryDB,
    project: str = "",
    folder: str | None = None,
    *,
    client: ClientName = "code",
    curator: Curator | None = None,
    claude_dir: Path | None = None,
) -> MCPServer:
    instructions = DESKTOP_INSTRUCTIONS if client == "desktop" else CODE_INSTRUCTIONS
    if client == "desktop":
        if brief := format_briefing(db, project):
            instructions = f"{instructions}\n\n{brief}"
    server = MCPServer(name="memorymesh", title="MemoryMesh", instructions=instructions, version="1.0.0")
    cur = curator or Curator()
    here = lambda p: project if p is None else p
    where = lambda scope, p: "" if scope == "global" else (project if p is None else p)

    @server.resource(
        "memorymesh://briefing",
        name="briefing",
        title="MemoryMesh Briefing",
        description="Live summary of active facts, recent sessions, open disputes, and stale facts.",
    )
    def briefing_resource() -> str:
        return format_briefing(db, project) or "No memories stored yet."

    @server.prompt(
        name="remember",
        title="Remember in MemoryMesh",
        description="Store or reconcile a lasting fact, preference, or update in MemoryMesh.",
    )
    def remember_prompt(note: str) -> str:
        if client == "desktop":
            return (
                "Check existing MemoryMesh facts (`search_memory` / `inspect_memory`) and store or reconcile the note below "
                "using `update_memory` with structured fields (`action`, `subject`, `attribute`, `value`, and `target_id` if updating). "
                "Never store or quote secrets; report what changed in one concise line and never resolve open disputes without asking me.\n\n"
                f"Note:\n\n{note}"
            )
        return (
            "Pass the note below to MemoryMesh `update_memory` so the Curator reconciles it against existing memory "
            "(handling changes, corrections, refinements, coexistence, dependencies, and retractions). "
            "Never store or quote secrets; report what changed in one concise line and never resolve open disputes without asking me.\n\n"
            f"Note:\n\n{note}"
        )

    @server.tool(annotations=WRITE)
    def update_memory(
        note: Annotated[str | None, Field(description="Free-text note to curate and reconcile against memory.")] = None,
        action: ActionName = "add",
        subject: Annotated[str | None, Field(description="Lowercase slug, e.g. 'server-a', 'laptop'.")] = None,
        attribute: Annotated[str | None, Field(description="snake_case property, e.g. 'python_version'.")] = None,
        value: Annotated[str | None, Field(description="Fact value (omit only for broad retractions).")] = None,
        target_id: Annotated[str | None, Field(description="Existing memory_id when reinforcing, modifying, replacing, correcting, rejecting, disputing, or retracting.")] = None,
        context: str = "",
        source: str = "user",
        origin: OriginName = "user",
        confidence: Annotated[float | None, Field(ge=0.0, le=1.0)] = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        depends_on: list[str] | None = None,
        coexist_with: list[str] | None = None,
        derived_from: str = "",
        from_file: str = "",
        quote: str = "",
        reason: str = "",
        question: str = "",
        scope: Literal["project", "global"] = "project",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Store, update, replace, coexist, dispute, or retract a memory (pass `note` for free text or structured fields directly)."""
        proj = where(scope, project)
        if note and not (subject and attribute):
            try:
                return cur.curate(db, note, project=proj, source=source, mode="note")
            except CuratorError as e:
                raise ToolError(
                    f"{e} You can also call `update_memory` directly with structured fields "
                    "(action, subject, attribute, value, target_id) instead of `note`."
                ) from e
            except (ValueError, KeyError) as e:
                raise ToolError(str(e).strip("'\"")) from e
        resolved_file = paths.resolve(from_file, folder) if from_file else ""
        op = {
            "action": action,
            "subject": subject or "",
            "attribute": attribute or "",
            "value": value,
            "target_id": target_id,
            "context": context,
            "project": proj,
            "source": source,
            "origin": origin,
            "confidence": confidence,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "depends_on": depends_on or [],
            "coexist_with": coexist_with or [],
            "derived_from": derived_from,
            "from_file": resolved_file,
            "quote": quote,
            "reason": reason,
            "question": question,
        }
        return _call(db.apply_op, op)

    @server.tool(annotations=READ_ONLY)
    def search_memory(
        query: Annotated[str, Field(description="Search text (omit when attention=True to list open disputes and stale facts).")] = "",
        attention: Annotated[bool, Field(description="If true, include open disputes and stale facts waiting for attention.")] = False,
        context: str | None = None,
        at: Annotated[str | None, Field(description="Optional ISO timestamp to search what was believed then.")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 8,
        project: str | None = None,
        all_projects: bool = False,
    ) -> dict[str, Any]:
        """Search active, stale, and disputed memories by keyword/meaning, or list open disputes and stale facts (`attention=True`)."""
        scope = None if all_projects else (here(project) or None)
        out: dict[str, Any] = {}
        if query.strip():
            out["results"] = _call(db.search, query, scope, context, at, limit)
        if attention or not query.strip():
            out.update(db.attention(scope))
            out["project"] = project
        return out

    @server.tool(annotations=READ_ONLY)
    def inspect_memory(
        subject: str,
        attribute: Annotated[str | None, Field(description="snake_case property (required when `date` is set for time-travel lookup).")] = None,
        date: Annotated[str | None, Field(description="Optional ISO date or timestamp for bitemporal time travel, e.g. '2026-07-15'.")] = None,
        mode: Literal["as_of", "believed_at"] = "as_of",
        valid_at: Annotated[str | None, Field(description="Optional world date when mode='believed_at'.")] = None,
        context: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Inspect a subject's current facts, full version history, and dependents—or pass `attribute` and `date` for bitemporal `as_of`/`believed_at` time travel."""
        proj = here(project)
        if date:
            if not attribute:
                raise ToolError("`attribute` is required when `date` is provided.")
            if mode == "believed_at":
                return _call(db.believed_at, subject, attribute, date, context, valid_at, proj)
            return _call(db.as_of, subject, attribute, date, context, proj)
        facts = _call(db.describe_subject, subject, context, proj)
        if attribute:
            slug = attr_slug(attribute)
            facts = [f for f in facts if f["attribute"] == slug]
        return {"subject": subject, "facts": facts}

    @server.tool(annotations=WRITE)
    def resolve_dispute(
        question_id: int,
        chosen_id: Annotated[str, Field(description="Winning memory_id from the open question's options.")],
        mode: Literal["correct", "changed"] = "correct",
        note: str = "",
    ) -> dict[str, Any]:
        """Settle an open dispute after the user chooses which value is right (`correct`) or newer (`changed`)."""
        return _call(db.resolve_question, question_id, chosen_id, mode, note)

    @server.tool(annotations=WRITE)
    def sync_sessions(
        all_projects: bool = False,
        limit: Annotated[int | None, Field(ge=1, le=200)] = None,
    ) -> dict[str, Any]:
        """Incrementally extract unsynced ~/.claude/ sessions into MemoryMesh and return summaries + pending items."""
        scope = None if all_projects or not project else project
        synced = _call(sync.sync_all, db, cur, claude_dir=claude_dir, project=scope, limit=limit)
        seen = db.attention(scope)
        return {
            "project": project,
            "all_projects": all_projects,
            "sync": synced,
            "recent_sessions": db.list_sessions(scope, limit=10),
            "profile": db.profile(scope),
            "questions": seen["questions"],
            "stale": seen["stale"],
        }

    @server.tool(annotations=DESTRUCTIVE)
    def purge_memory(
        subject: str,
        attribute: str,
        value: str | None = None,
        context: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Permanently scrub a fact's value from every version, log, quote, and search index. Call ONLY when explicitly asked."""
        return _call(db.purge, subject, attribute, value, context, here(project))

    return server


def main(argv: list[str] | None = None, *, client: ClientName | None = None) -> None:
    if client is None:
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument("--client", choices=("code", "desktop"), default=None)
        parsed, _ = p.parse_known_args(argv if argv is not None else [])
        env_client = (os.environ.get("MEMORYMESH_CLIENT") or "").strip().lower()
        client = parsed.client or (env_client if env_client in ("code", "desktop") else "code")  # type: ignore[assignment]
    folder = os.environ.get("CLAUDE_PROJECT_DIR") or (None if client == "desktop" else os.getcwd())
    proj = paths.detect_project(folder) if folder else ""
    build_server(open_db(), proj, folder, client=client).run("stdio")


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
