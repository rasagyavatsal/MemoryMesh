"""Streamlined agent-first MCP server exposing MemoryMesh tools over stdio."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import embeddings, paths, sync
from .curator import Curator, CuratorError
from .db import MemoryDB

INSTRUCTIONS = (
    "MemoryMesh is the user's personal bitemporal long-term memory graph across projects. "
    "Facts relevant to the current project and message are injected automatically by hooks, and memory updates automatically after answers and across ~/.claude/ sessions. "
    "Call `search_memory` or `time_travel` for deeper lookups or past dates, `inspect_subject` for full history and links, "
    "`update_memory` to store/update/retract a fact immediately (either as a plain-English `note` or structured graph op), "
    "`sync_sessions` to extract unsynced ~/.claude/ sessions on demand, and `resolve_dispute` ONLY after the user answers an open dispute. "
    "Never store or quote secrets—store where the secret lives instead. Only call `purge_memory` when the user explicitly asks to wipe a value from history."
)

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


def build_server(
    db: MemoryDB,
    project: str = "",
    folder: str | None = None,
    *,
    curator: Curator | None = None,
    claude_dir: Path | None = None,
    graph_path: Path | None = None,
    dashboard_writer: Callable[[MemoryDB, Path], Path] | None = None,
) -> MCPServer:
    server = MCPServer(name="memorymesh", title="MemoryMesh", instructions=INSTRUCTIONS, version="1.0.0")
    cur = curator or Curator()
    here = lambda p: project if p is None else p
    where = lambda scope, p: "" if scope == "global" else (project if p is None else p)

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
            return _call(cur.curate, db, note, project=proj, source=source, mode="note")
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
        query: str,
        context: str | None = None,
        at: Annotated[str | None, Field(description="Optional ISO timestamp to search what was believed then.")] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 8,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Search active, stale, and disputed memories by keyword (and meaning when embeddings are enabled)."""
        return {"results": _call(db.search, query, here(project) or None, context, at, limit)}

    @server.tool(annotations=READ_ONLY)
    def time_travel(
        subject: str,
        attribute: str,
        date: Annotated[str, Field(description="ISO date or timestamp, e.g. '2026-07-15'.")],
        mode: Literal["as_of", "believed_at"] = "as_of",
        valid_at: Annotated[str | None, Field(description="Optional world date when mode='believed_at'.")] = None,
        context: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Bitemporal lookup: `as_of` asks what was true on `date` (known today); `believed_at` asks what memory thought at `date`."""
        proj = here(project)
        if mode == "believed_at":
            return _call(db.believed_at, subject, attribute, date, context, valid_at, proj)
        return _call(db.as_of, subject, attribute, date, context, proj)

    @server.tool(annotations=READ_ONLY)
    def inspect_subject(
        subject: str,
        context: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Return every current fact, scheduled change, full version history, and dependent for a subject."""
        return {"subject": subject, "facts": _call(db.describe_subject, subject, context, here(project))}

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

    @server.tool(annotations=READ_ONLY)
    def open_questions(all_projects: bool = False) -> dict[str, Any]:
        """List open disputes and stale facts waiting for attention."""
        scope = None if all_projects or not project else project
        return {**db.attention(scope), "project": project}

    @server.tool(annotations=WRITE)
    def open_dashboard(open_browser: bool = True) -> dict[str, Any]:
        """Export the MemoryMesh memory graph HTML page and optionally open it in the browser."""
        if graph_path is None:
            return {"graph": None, "opened": False, "error": "No dashboard output path configured."}
        try:
            if dashboard_writer is not None:
                out = dashboard_writer(db, graph_path).resolve()
            else:
                from . import server as srv
                out = srv.write_dashboard(db, graph_path, "personal memory").resolve()
                opened = open_browser and srv.open_in_browser(out)
                return {"graph": str(out), "opened": opened}
        except Exception as e:
            return {"graph": None, "opened": False, "error": str(e)}
        return {"graph": str(out), "opened": open_browser}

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


def main() -> None:
    folder = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    db_path = paths.personal_db()
    graph = Path(db_path).with_suffix(".html") if db_path != ":memory:" else paths.home() / "memory.html"
    build_server(open_db(), paths.detect_project(folder), folder, graph_path=graph).run("stdio")


if __name__ == "__main__":
    main()
