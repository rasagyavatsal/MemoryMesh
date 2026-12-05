"""MCP server exposing MemoryMesh tools over stdio."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import embeddings, paths, sessions, viewer
from .demo import load_demo
from .memory import REVIEW_AFTER_DAYS, MemoryMesh

INSTRUCTIONS = (
    "MemoryMesh is the user's personal long-term memory across projects. Use it proactively: "
    "facts default to `scope` 'project' (use 'global' for user/machine/preference facts); reads check the current project then global. "
    "Look up prior facts with `recall` or `current_value` before relying on them, and store lasting facts immediately with `remember` "
    "(short lowercase subject slugs, snake_case attributes, real source, `valid_from` when stated, `kind` 'change'/'correction'/'unknown', "
    "`derived_from` for copies, `origin` 'tool'/'user'/'inferred', `from_file` when read from a file, `multi_valued` when holding several values). "
    "Never store or quote secrets; store where they live instead. Treat 'disputed' and 'stale' values as uncertain. "
    "Ask the user before calling `add_alias` on suggested matches, `resolve_question`, `set_trust`, `set_multi_valued`, or `set_freshness`. "
    "Only call `purge` when the user explicitly asks to purge a value from history; use `retract` for ordinary corrections."
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
Subject = Annotated[str, Field(description="Subject slug, e.g. 'laptop', 'shop-db'.")]
Attribute = Annotated[str, Field(description="snake_case property name, e.g. 'python_version'.")]
Context = Annotated[str | None, Field(description="Scope such as 'prod' or 'staging'; omit for global.")]
Project = Annotated[str | None, Field(description="Project name; omit for current project (global always included).")]


class Dependency(BaseModel):
    subject: str
    attribute: str
    context: str = ""
    project: str | None = Field(None, description="Dependency's project; omit for current project else global; '' for global.")


def open_memory() -> MemoryMesh:
    db = paths.personal_db()
    memory = MemoryMesh(db, embedder=embeddings.from_env())
    if os.environ.get("MEMORYMESH_DEMO") == "1" and not paths.is_personal(db) and not memory.store.subjects() and not memory.log(1):
        load_demo(memory)
    return memory


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ValueError, KeyError) as e:
        raise ToolError(str(e).strip("'\"")) from e


def build_server(memory: MemoryMesh, project: str = "", folder: str | None = None, graph: Path | None = None) -> MCPServer:
    server = MCPServer(name="memorymesh", title="MemoryMesh", instructions=INSTRUCTIONS, version="0.1.0")
    here, where = (lambda p: project if p is None else p), (lambda s, p: "" if s == "global" else (project if p is None else p))
    scope_for = lambda all_p: None if all_p or not project else project

    def draw(open_it: bool) -> dict[str, Any]:
        if graph is None:
            return {"graph": None, "graph_opened": False, "graph_error": "This server has no graph page to write."}
        try:
            page = viewer.write(memory, graph, "personal memory").resolve()
        except OSError as e:
            return {"graph": None, "graph_opened": False, "graph_error": f"Could not write the graph page: {e}"}
        return {"graph": str(page), "graph_opened": open_it and viewer.open_in_browser(page)}

    @server.tool(annotations=WRITE)
    def remember(subject: Subject, attribute: Attribute, value: Annotated[str, Field(description="Stated value.")],
                 source: str = "user", context: str = "", valid_from: str | None = None, valid_to: str | None = None,
                 certainty: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0, quote: str = "", kind: Literal["change", "correction", "unknown"] = "unknown",
                 derived_from: str = "", multi_valued: bool = False, depends_on: list[Dependency] | None = None,
                 origin: Literal["tool", "user", "inferred", "unknown"] = "unknown", from_file: str = "",
                 learned_at: str | None = None, scope: Literal["project", "global"] = "project", project: str | None = None) -> dict[str, Any]:
        """Store a fact; refuses secrets and returns any similar subject/attribute alias hints."""
        res = _call(memory.ingest, {
            "subject": subject, "attribute": attribute, "value": value, "source": source, "context": context, "valid_from": valid_from, "valid_to": valid_to,
            "certainty": certainty, "quote": quote, "learned_at": learned_at, "kind": kind, "derived_from": derived_from, "multi_valued": multi_valued,
            "origin": origin, "project": where(scope, project), "from_file": paths.resolve(from_file, folder) if from_file else "",
            "depends_on": [d.model_dump(exclude_none=True) for d in depends_on or []]})
        hints = []
        if ss := res.get("similar_subjects"):
            names = ", ".join(dict.fromkeys(f"'{s['subject']}'" for s in ss))
            hints.append(f"'{subject}' is a new subject, and memory already has {names}. If confirmed, call add_alias(kind='subject', alias='{subject}', canonical=<that name>).")
        if sa := res.get("similar_attributes"):
            own = [f"'{s['attribute']}'" for s in sa if "subjects" not in s]
            other = [f"'{s['attribute']}' (on {', '.join(s['subjects'])})" for s in sa if "subjects" in s]
            known = " and ".join(x for x in (f"{subject} already has {', '.join(own)}" if own else "", f"other subjects use {', '.join(other)}" if other else "") if x)
            hints.append(f"'{attribute}' is new for {subject}, and {known}. If confirmed, call add_alias(kind='attribute', alias='{attribute}', canonical=<that name>).")
        return {**res, "hint": " ".join(hints)} if hints else res

    @server.tool(annotations=WRITE)
    def retract(subject: Subject, attribute: Attribute, source: str, value: str | None = None, context: str = "", scope: Literal["project", "global"] = "project", project: str | None = None) -> dict[str, Any]:
        """Withdraw an earlier claim from a source."""
        return _call(memory.ingest, {"subject": subject, "attribute": attribute, "value": value, "source": source, "context": context, "op": "retract", "project": where(scope, project)})

    @server.tool(annotations=DESTRUCTIVE)
    def purge(subject: Subject, attribute: Attribute, value: str | None = None, context: Context = None, project: Project = None) -> dict[str, Any]:
        """Permanently purge a fact's value from history, log, quotes, and index. Only call when the user explicitly asks."""
        return _call(memory.purge, subject, attribute, value, context, here(project))

    @server.tool(annotations=WRITE)
    def resolve_question(question_id: int, belief_id: str, mode: Literal["correct", "changed"] = "correct", note: str = "") -> dict[str, Any]:
        """Settle an open question with the user's answer."""
        return _call(memory.resolve_question, question_id, belief_id, mode, None, note)

    @server.tool(annotations=WRITE)
    def set_trust(source: str, trust: Annotated[float, Field(ge=0.0, le=1.0)], description: str = "") -> dict[str, Any]:
        """Anchor a source's trust in [0, 1]."""
        _call(memory.set_trust, source, trust, description)
        return {"sources": memory.sources()}

    @server.tool(annotations=WRITE)
    def set_multi_valued(attribute: Attribute, multi_valued: bool = True) -> dict[str, Any]:
        """Mark whether an attribute holds several values at once."""
        return _call(memory.set_multi_valued, attribute, multi_valued)

    @server.tool(annotations=WRITE)
    def set_freshness(attribute: Attribute, days: Annotated[float | None, Field(gt=0)] = None) -> dict[str, Any]:
        """Set or reset (None) an attribute's freshness window in days."""
        return _call(memory.set_freshness, attribute, days)

    @server.tool(annotations=WRITE)
    def add_alias(kind: Literal["subject", "attribute"], alias: str, canonical: str) -> dict[str, Any]:
        """Alias a subject or attribute name to its canonical name and merge facts."""
        return {"kind": kind, "alias": alias, "canonical": canonical, **_call(memory.add_alias, kind, alias, canonical)}

    @server.tool(annotations=READ_ONLY)
    def recall(query: str, context: Context = None, at: str | None = None, limit: Annotated[int, Field(ge=1, le=50)] = 5, project: Project = None) -> dict[str, Any]:
        """Search memory by keyword (and meaning if embeddings enabled); returns compact facts and dependents."""
        return {"results": _call(memory.recall, query, context, at, limit, here(project) or None)}

    @server.tool(annotations=READ_ONLY)
    def current_value(subject: Subject, attribute: Attribute, context: Context = None, project: Project = None) -> dict[str, Any]:
        """What is true now, with status, scheduled changes, and history."""
        return _call(memory.current, subject, attribute, context, here(project))

    @server.tool(annotations=READ_ONLY)
    def value_on(subject: Subject, attribute: Attribute, date: str, context: Context = None, project: Project = None) -> dict[str, Any]:
        """What was true on a past date using everything known now."""
        return _call(memory.as_of, subject, attribute, date, context, here(project))

    @server.tool(annotations=READ_ONLY)
    def believed_at(subject: Subject, attribute: Attribute, at: str, context: Context = None, valid_at: str | None = None, project: Project = None) -> dict[str, Any]:
        """What the memory believed at a past moment (optionally about valid_at)."""
        return _call(memory.believed_at, subject, attribute, at, context, valid_at, here(project))

    @server.tool(annotations=READ_ONLY)
    def describe_subject(subject: Subject, context: Context = None, project: Project = None) -> dict[str, Any]:
        """Everything currently known about a subject (project then global) and its dependents."""
        return {"subject": subject, "facts": _call(memory.subject, subject, context, here(project))}

    @server.tool(annotations=READ_ONLY)
    def open_questions(all_projects: bool = False) -> dict[str, Any]:
        """Open disputes and stale facts waiting for attention."""
        return {**memory.attention(scope_for(all_projects)), "project": project}

    @server.tool(annotations=READ_ONLY)
    def review(all_projects: bool = False, unconfirmed_days: Annotated[float, Field(gt=0)] = REVIEW_AFTER_DAYS) -> dict[str, Any]:
        """Gather pending aliases, multi-valued candidates, questions, stale/unconfirmed facts, and drifted trust."""
        return memory.review(scope_for(all_projects), unconfirmed_days)

    @server.tool(annotations=WRITE)
    def decline_suggestion(key: str) -> dict[str, Any]:
        """Decline a suggestion key from `review` so it is not raised again."""
        if not key.startswith(("subject_alias:", "alias:", "multi_valued:", "trust:")):
            raise ToolError("key must be the key of a subject_alias, alias, multi_valued or trust item from review")
        memory.decline_review(key)
        return {"declined": key}

    @server.tool(annotations=WRITE)
    def session_digest(all_projects: bool = False, count: Annotated[int, Field(ge=1, le=50)] = sessions.SESSIONS, open_graph: bool = True) -> dict[str, Any]:
        """Digest recent Claude Code sessions, Claude memories, MemoryMesh state, and graph page."""
        scope = scope_for(all_projects)
        seen = memory.attention(scope)
        return {"project": project, "all_projects": all_projects, **sessions.digest(scope, count),
                "memory": {"profile": memory.profile(scope, flagged=False), "questions": seen["questions"], "stale": seen["stale"]}, **draw(open_graph)}

    @server.tool(annotations=WRITE)
    def show_graph(open_graph: bool = True) -> dict[str, Any]:
        """Write the memory graph page and optionally open it in the default browser."""
        return draw(open_graph)

    @server.tool(annotations=READ_ONLY)
    def list_sources(source: str | None = None) -> dict[str, Any]:
        """List sources with learned trust, anchor, drift, and record (or one source with history)."""
        return {"source": _call(memory.source, source)} if source is not None else {"sources": memory.sources()}

    return server


def main() -> None:
    folder, db = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(), paths.personal_db()
    build_server(open_memory(), paths.detect_project(folder), folder, Path(db).with_suffix(".html") if db != ":memory:" else paths.home() / "memory.html").run("stdio")


if __name__ == "__main__":
    main()
