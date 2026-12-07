"""Bitemporal, append-only SQLite memory graph store for MemoryMesh."""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import math
import re
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from typing import Any, Literal, TypedDict, get_args

from . import paths, sensitive
from .embeddings import Embedder, cosine, fuse

log = logging.getLogger(__name__)

StatusName = Literal["active", "historical", "disputed", "rejected", "stale"]
ActionName = Literal[
    "add", "reinforce", "modify", "replace", "correct",
    "coexist", "reject", "dispute", "retract", "historical",
]
EdgeKind = Literal["supersedes", "refines", "contradicts", "coexists", "depends_on"]
OriginName = Literal["tool", "file", "user", "docs", "agent", "inferred", "chat", "web"]


class GraphOpInput(TypedDict, total=False):
    action: ActionName | str
    subject: str | None
    attribute: str | None
    value: Any
    project: str
    context: str
    target_id: str | None
    source: str
    origin: OriginName | str
    confidence: float | None
    valid_from: str | None
    valid_to: str | None
    learned_at: str | None
    depends_on: list[str]
    coexist_with: list[str]
    derived_from: str
    from_file: str
    quote: str
    reason: str
    question: str
    session_id: str


LIVE_STATUSES: tuple[StatusName, ...] = ("active", "disputed", "stale")
ALL_STATUSES: tuple[StatusName, ...] = get_args(StatusName)
VALID_ACTIONS: tuple[ActionName, ...] = get_args(ActionName)
VALID_EDGES: tuple[EdgeKind, ...] = get_args(EdgeKind)
ORIGIN_CONFIDENCE: dict[OriginName, float] = {
    "tool": 0.85, "file": 0.85, "user": 0.8, "docs": 0.8,
    "agent": 0.55, "inferred": 0.45, "chat": 0.5, "web": 0.35,
}
TRUST_MARGIN = 0.25
PURGED = "[purged]"
PURGE_BARE_MIN = 6
_STATUS_RANK = {"active": 0, "stale": 1, "disputed": 2, "historical": 3, "rejected": 4}
_STOPWORDS = set("what is the of a an does do which on in for run runs use uses who how are s now currently my our this that".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    project TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    ended_at TEXT,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    open_tasks TEXT NOT NULL DEFAULT '[]',
    facts_count INTEGER NOT NULL DEFAULT 0,
    synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions (project, ended_at);
CREATE TABLE IF NOT EXISTS memories (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    project TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL,
    value TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.7,
    valid_from TEXT,
    valid_to TEXT,
    recorded_at TEXT NOT NULL,
    retired_at TEXT,
    sources TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT 'add',
    session_id TEXT NOT NULL DEFAULT '',
    from_file TEXT NOT NULL DEFAULT '',
    file_sha256 TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_memories_slot ON memories (project, subject, attribute, retired_at);
CREATE INDEX IF NOT EXISTS idx_memories_id ON memories (memory_id, retired_at);
CREATE INDEX IF NOT EXISTS idx_memories_tx ON memories (recorded_at, retired_at);
CREATE INDEX IF NOT EXISTS idx_memories_status ON memories (status, retired_at);
CREATE INDEX IF NOT EXISTS idx_memories_session ON memories (session_id);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(kind, from_id, to_id)
);
CREATE INDEX IF NOT EXISTS idx_edges_from ON edges (from_id);
CREATE INDEX IF NOT EXISTS idx_edges_to ON edges (to_id);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    attribute TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    memory_ids TEXT NOT NULL DEFAULT '[]',
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_questions_slot ON questions (project, subject, attribute, context, status);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    memory_id TEXT,
    affected TEXT NOT NULL DEFAULT '[]',
    payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS embeddings (
    model TEXT NOT NULL,
    text TEXT NOT NULL,
    vector TEXT NOT NULL,
    PRIMARY KEY (model, text)
);
"""

FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(project, subject, attribute, value, context, content='', tokenize='unicode61')"
FTS_INSERT = "INSERT INTO memories_fts (rowid, project, subject, attribute, value, context) VALUES (?, ?, ?, ?, ?, ?)"
FTS_DELETE = "INSERT INTO memories_fts (memories_fts, rowid, project, subject, attribute, value, context) VALUES ('delete', ?, ?, ?, ?, ?, ?)"
_MEM_COLS = (
    "memory_id", "version", "project", "subject", "attribute", "value", "context",
    "status", "confidence", "valid_from", "valid_to", "recorded_at", "sources",
    "reason", "action", "session_id", "from_file", "file_sha256",
)
_LIVE_MARKS = ",".join("?" * len(LIVE_STATUSES))


def slug(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")


def attr_slug(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def to_ts(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        t = str(value).strip()
        if t.endswith("Z"):
            t = t[:-1]
        if len(t) == 10 and t[4] == "-" and t[7] == "-":
            dt = datetime.fromisoformat(t + "T00:00:00")
        else:
            dt = datetime.fromisoformat(t)
    return dt.replace(tzinfo=None, microsecond=0).isoformat()


def now_ts() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def days_between(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 86400.0


def _contains(m: Memory, when: str) -> bool:
    return (m.valid_from is None or m.valid_from <= when) and (m.valid_to is None or when < m.valid_to)


def _tx_cond(at: str | None, prefix: str = "") -> tuple[str, list]:
    if at is None:
        return f"{prefix}retired_at IS NULL", []
    return f"{prefix}recorded_at <= ? AND ({prefix}retired_at IS NULL OR {prefix}retired_at > ?)", [at, at]


def _combine_confidence(sources: list[dict]) -> float:
    """Combine independent source confidences with noisy-OR, deduplicating identical sources/quotes."""
    by_key: dict[str, float] = {}
    for i, s in enumerate(sources):
        quote_words = re.findall(r"[a-z0-9]+", (s.get("quote") or "").lower())
        key = (
            f"from:{slug(s['derived_from'])}" if s.get("derived_from")
            else f"quote:{' '.join(quote_words)}" if len(quote_words) >= 5
            else f"src:{slug(s.get('source') or str(i))}"
        )
        c = max(0.0, min(1.0, float(s.get("confidence", 0.6))))
        by_key[key] = max(by_key.get(key, 0.0), c)
    if not by_key:
        return 0.5
    return round(1.0 - math.prod(1.0 - c for c in by_key.values()), 4)


def _scrub_json(obj: Any, scrub) -> Any:
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, list):
        return [_scrub_json(x, scrub) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub_json(v, scrub) for k, v in obj.items()}
    return obj


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


@dataclass
class Memory:
    row_id: int
    memory_id: str
    version: int
    project: str
    subject: str
    attribute: str
    value: str
    context: str
    status: str
    confidence: float
    valid_from: str | None
    valid_to: str | None
    recorded_at: str
    retired_at: str | None
    sources: list[dict]
    reason: str
    action: str
    session_id: str
    from_file: str
    file_sha256: str

    @property
    def last_confirmed(self) -> str:
        return max((s.get("learned_at") or "" for s in self.sources), default="") or self.recorded_at

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Memory:
        d = dict(row)
        d["sources"] = json.loads(d["sources"] or "[]")
        return cls(**d)

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


class MemoryDB:
    """Append-only bitemporal graph database for agent-first MemoryMesh."""

    def __init__(self, path: str = ":memory:", embedder: Embedder | None = None):
        self.path = path
        self.embedder = embedder
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self._move_legacy_tables()
        self.conn.executescript(SCHEMA)
        self.fts = self._init_fts()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def __enter__(self) -> MemoryDB:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _move_legacy_tables(self) -> None:
        """Rename a `questions` table left by MemoryMesh 0.18 or earlier so the current schema can be created.

        The old table has no `project` column, which made every open fail with "no such column: project".
        Its rows are kept under the new name.
        """
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(questions)")}
        if not cols or "project" in cols:
            return
        taken = {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        name = next(n for n in (f"questions_legacy{'' if i == 0 else i}" for i in range(100)) if n not in taken)
        self.conn.execute(f"ALTER TABLE questions RENAME TO {name}")
        self.conn.commit()

    @contextlib.contextmanager
    def _tx(self):
        with self._lock:
            try:
                yield
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def _init_fts(self) -> bool:
        try:
            self.conn.execute(FTS_SCHEMA)
        except sqlite3.OperationalError:
            return False
        done = self.conn.execute("SELECT coalesce(max(rowid), 0) FROM memories_fts").fetchone()[0]
        rows = self.conn.execute(
            "SELECT row_id, project, subject, attribute, value, context FROM memories WHERE row_id > ? ORDER BY row_id",
            (done,),
        )
        self.conn.executemany(
            FTS_INSERT,
            ((r["row_id"], r["project"], r["subject"], r["attribute"], r["value"], r["context"]) for r in rows),
        )
        self.conn.commit()
        return True

    def _fts_add(self, row_id: int, project: str, subject: str, attribute: str, value: str, context: str) -> None:
        if self.fts:
            self.conn.execute(FTS_INSERT, (row_id, project, subject, attribute, value, context))

    def _fts_reindex(self, row: sqlite3.Row | dict, new_value: str) -> None:
        if self.fts:
            self.conn.execute(
                FTS_DELETE,
                (row["row_id"], row["project"], row["subject"], row["attribute"], row["value"], row["context"]),
            )
            self.conn.execute(
                FTS_INSERT,
                (row["row_id"], row["project"], row["subject"], row["attribute"], new_value, row["context"]),
            )

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def put_meta(self, key: str, value: str) -> None:
        """Set a meta value and commit it on its own, for callers outside a transaction (like hooks)."""
        with self._tx():
            self.set_meta(key, value)

    def pop_meta(self, key: str) -> str | None:
        """Read a meta value and delete it in one step, so it is handed over exactly once."""
        with self._tx():
            value = self.get_meta(key)
            self.conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            return value

    def _clock(self, at: str | None = None) -> str:
        return max(to_ts(at) or now_ts(), self.get_meta("clock") or "")

    def _next_id(self) -> str:
        n = int(self.get_meta("memory_seq") or 0) + 1
        self.set_meta("memory_seq", str(n))
        return f"m{n}"

    def _insert_memory(self, **fields_map) -> int:
        vals = [json.dumps(fields_map[c]) if c == "sources" else fields_map[c] for c in _MEM_COLS]
        cur = self.conn.execute(
            f"INSERT INTO memories ({', '.join(_MEM_COLS)}, retired_at) VALUES ({','.join('?' * len(_MEM_COLS))}, NULL)",
            vals,
        )
        row_id = cur.lastrowid
        self._fts_add(
            row_id, fields_map["project"], fields_map["subject"],
            fields_map["attribute"], fields_map["value"], fields_map["context"],
        )
        return row_id

    def _active_row(self, memory_id: str) -> Memory | None:
        row = self.conn.execute(
            "SELECT * FROM memories WHERE memory_id = ? AND retired_at IS NULL",
            (memory_id,),
        ).fetchone()
        return Memory.from_row(row) if row else None

    def _row_at(self, memory_id: str, at: str | None) -> Memory | None:
        tx_sql, tx_args = _tx_cond(at)
        row = self.conn.execute(f"SELECT * FROM memories WHERE memory_id = ? AND {tx_sql}", (memory_id, *tx_args)).fetchone()
        return Memory.from_row(row) if row else None

    def _rows_at(
        self,
        at: str | None,
        project: str | None = None,
        subject: str | None = None,
        attribute: str | None = None,
    ) -> list[Memory]:
        tx_sql, args = _tx_cond(at)
        conds = [tx_sql]
        for col, val in (("project", project), ("subject", subject), ("attribute", attribute)):
            if val is not None:
                conds.append(f"{col} = ?")
                args.append(val)
        rows = self.conn.execute(f"SELECT * FROM memories WHERE {' AND '.join(conds)} ORDER BY row_id", args)
        return [Memory.from_row(r) for r in rows]

    def _new_version(
        self,
        memory_id: str,
        at: str,
        *,
        status: str | None = None,
        value: str | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        clear_valid_to: bool = False,
        add_source: dict | None = None,
        drop_source: str | None = None,
        reason: str = "",
        action: str = "modify",
        session_id: str | None = None,
        from_file: str | None = None,
        file_sha256: str | None = None,
    ) -> Memory | None:
        old = self._active_row(memory_id)
        if old is None:
            return None
        srcs = list(old.sources)
        if add_source:
            srcs.append(add_source)
        if drop_source:
            srcs = [s for s in srcs if slug(s.get("source")) != slug(drop_source)]
        conf = _combine_confidence(srcs) if (add_source or drop_source) else old.confidence
        self.conn.execute("UPDATE memories SET retired_at = ? WHERE row_id = ? AND retired_at IS NULL", (at, old.row_id))
        self._insert_memory(
            memory_id=old.memory_id,
            version=old.version + 1,
            project=old.project,
            subject=old.subject,
            attribute=old.attribute,
            value=value if value is not None else old.value,
            context=old.context,
            status=status or old.status,
            confidence=conf,
            valid_from=valid_from or old.valid_from,
            valid_to=None if clear_valid_to else (valid_to if valid_to is not None else old.valid_to),
            recorded_at=at,
            sources=srcs,
            reason=reason or old.reason,
            action=action,
            session_id=session_id if session_id is not None else old.session_id,
            from_file=from_file if from_file is not None else old.from_file,
            file_sha256=file_sha256 if file_sha256 is not None else old.file_sha256,
        )
        return old

    def _move_handover(self, target: Memory, new_from: str, at: str, sid: str | None) -> list[str]:
        """When `target` gets a new start date, end the value it took over from on that date too,
        so the two never overlap or leave a gap in as_of answers."""
        if not target.valid_from:
            return []
        moved = []
        for h in self._rows_at(None, target.project, target.subject, target.attribute):
            if (h.memory_id != target.memory_id and h.context == target.context and h.status == "historical"
                    and h.valid_to == target.valid_from and (h.valid_from is None or h.valid_from < new_from)):
                self._new_version(
                    h.memory_id, at, valid_to=new_from, action="modify",
                    reason=f"Ended on {new_from[:10]}, when {target.memory_id} ('{target.value}') started.", session_id=sid,
                )
                moved.append(h.memory_id)
        return moved

    def _add_edge(self, kind: str, from_id: str, to_id: str, at: str, reason: str = "") -> None:
        if kind not in VALID_EDGES or not from_id or not to_id:
            return
        if kind != "refines" and from_id == to_id:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO edges (kind, from_id, to_id, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (kind, from_id, to_id, reason, at),
        )

    def _dependents_of(self, memory_id: str, at: str | None = None) -> list[str]:
        extra = (" AND created_at <= ?", [at]) if at is not None else ("", [])
        rows = self.conn.execute(
            f"SELECT from_id FROM edges WHERE kind = 'depends_on' AND to_id = ?{extra[0]} ORDER BY id",
            [memory_id, *extra[1]],
        )
        return [r[0] for r in rows]

    def _cascade_stale(
        self,
        memory_id: str,
        at: str,
        cause: str,
        visited: set[str],
        relink_to: str | None = None,
    ) -> list[str]:
        out: list[str] = []
        for dep_id in self._dependents_of(memory_id):
            if relink_to and relink_to != memory_id:
                self._add_edge("depends_on", dep_id, relink_to, at, f"followed update from {memory_id}")
            if dep_id in visited:
                continue
            visited.add(dep_id)
            row = self._active_row(dep_id)
            if row and row.status == "active":
                self._new_version(
                    dep_id, at, status="stale", action="stale",
                    reason=f"Stale: depends on {memory_id}, which changed ({cause}). Needs re-confirmation.",
                )
                out.append(dep_id)
                out.extend(self._cascade_stale(dep_id, at, f"{row.subject}.{row.attribute} became stale", visited))
        return out

    def _open_question(self, project: str, subject: str, attribute: str, context: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM questions WHERE project = ? AND subject = ? AND attribute = ? AND context = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (project, subject, attribute, context),
        ).fetchone()

    def _upsert_question(
        self,
        project: str,
        subject: str,
        attribute: str,
        context: str,
        memory_ids: list[str],
        question_text: str,
        at: str,
    ) -> int:
        existing = self._open_question(project, subject, attribute, context)
        if existing:
            merged = list(dict.fromkeys(json.loads(existing["memory_ids"]) + memory_ids))
            self.conn.execute(
                "UPDATE questions SET memory_ids = ?, question = ? WHERE id = ?",
                (json.dumps(merged), question_text or existing["question"], existing["id"]),
            )
            return existing["id"]
        cur = self.conn.execute(
            "INSERT INTO questions (project, subject, attribute, context, memory_ids, question, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)",
            (project, subject, attribute, context, json.dumps(list(dict.fromkeys(memory_ids))), question_text, at),
        )
        return cur.lastrowid

    def _log_event(
        self,
        at: str,
        action: str,
        source: str,
        session_id: str,
        summary: str,
        reason: str,
        memory_id: str | None,
        affected: list[str],
        payload: dict,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO events (at, action, source, session_id, summary, reason, memory_id, affected, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (at, action, source, session_id, summary, reason, memory_id, json.dumps(affected), json.dumps(payload)),
        )
        return cur.lastrowid

    def _build_source(self, op: dict, at: str, session_id: str) -> dict:
        origin = (op.get("origin") or "").strip().lower()
        conf = op.get("confidence")
        if conf is None:
            conf = ORIGIN_CONFIDENCE.get(origin, 0.7)
        conf = round(max(0.0, min(1.0, float(conf))), 4)
        entry = {
            "source": (op.get("source") or origin or "user").strip(),
            "origin": origin or "user",
            "confidence": conf,
            "learned_at": at,
            "quote": (op.get("quote") or "").strip(),
        }
        if op.get("derived_from"):
            entry["derived_from"] = str(op["derived_from"]).strip()
        if session_id:
            entry["session_id"] = session_id
        return entry

    def apply_ops(self, ops: Sequence[GraphOpInput], at: str | None = None, session_id: str = "") -> list[dict[str, Any]]:
        return [self.apply_op(op, at=at, session_id=session_id) for op in ops]

    def apply_op(self, op: GraphOpInput, at: str | None = None, session_id: str = "") -> dict[str, Any]:
        """Validate and apply one structured graph operation atomically."""
        action = (op.get("action") or "add").strip().lower()
        if action not in VALID_ACTIONS:
            raise ValueError(f"unsupported action: {action!r}")

        subject = slug(op.get("subject"))
        attribute = attr_slug(op.get("attribute"))
        project = slug(op.get("project"))
        context = slug(op.get("context"))
        value = None if op.get("value") is None else str(op["value"]).strip()
        reason = (op.get("reason") or "").strip()
        quote = (op.get("quote") or "").strip()
        derived_from = (op.get("derived_from") or "").strip()
        target_id = (op.get("target_id") or "").strip() or None
        depends_on = [str(x).strip() for x in (op.get("depends_on") or []) if str(x).strip()]
        coexist_with = [str(x).strip() for x in (op.get("coexist_with") or []) if str(x).strip()]
        sid = (op.get("session_id") or session_id or "").strip()

        sensitive.check(value, attribute, quote, derived_from)

        from_file = (op.get("from_file") or "").strip()
        file_sha = ""
        if from_file:
            from_file = paths.resolve(from_file)
            file_sha = paths.fingerprint(from_file) or ""
            if not file_sha:
                raise ValueError(f"from_file: cannot read {from_file}")

        with self._tx():
            explicit_at = to_ts(op.get("learned_at") or at)
            T = explicit_at or self._clock()
            clock = self.get_meta("clock") or ""
            if explicit_at and clock and explicit_at < clock:
                raise ValueError(f"observations must arrive in time order: {explicit_at} < clock {clock}")
            T = max(T, clock)

            src = self._build_source(op, T, sid)
            valid_from_explicit = op.get("valid_from") not in (None, "")
            valid_to = to_ts(op.get("valid_to"))
            valid_from = to_ts(op.get("valid_from")) or (None if valid_to else T)

            target = self._active_row(target_id) if target_id else None
            if target is not None:
                # An op about a target lives in the target's project, whatever project it named.
                project = target.project
                if not subject or action in ("reinforce", "modify", "retract"):
                    # These act on the target itself, so its slot is the op's slot.
                    subject, attribute, context = target.subject, target.attribute, target.context
                elif (subject, attribute, context or target.context) != (target.subject, target.attribute, target.context):
                    # The rest write a new row in the op's slot and close or link the target, so a
                    # target from another slot would end a value with nothing to take its place.
                    raise ValueError(
                        f"target_id {target.memory_id} is {target.subject}.{target.attribute}"
                        f"{f' ({target.context})' if target.context else ''}, not {subject}.{attribute}"
                        f"{f' ({context})' if context else ''}; pass the matching target_id or none"
                    )
                else:
                    context = target.context
            if not subject or not attribute:
                raise ValueError("operation requires subject and attribute (or a valid target_id)")
            if action != "retract" and not value:
                raise ValueError(f"action {action!r} requires a non-empty value")

            if target is not None and action in ("replace", "correct", "modify") and target.status == "rejected":
                raise ValueError(f"{target.memory_id} was rejected; {action} a live value instead")
            if target is not None and action == "replace" and target.status == "historical" and not (
                valid_from_explicit and valid_from
                and (not target.valid_from or target.valid_from < valid_from)
                and (not target.valid_to or valid_from < target.valid_to)
            ):
                # Replacing a closed value would put a second current value beside its successor.
                raise ValueError(
                    f"{target.memory_id} is already historical; replace the current value instead, "
                    "or give a valid_from inside its period to add a step to its history"
                )

            open_q = self._open_question(project, subject, attribute, context)
            if open_q and action in ("replace", "correct", "add", "dispute"):
                q_rows = [r for mid in json.loads(open_q["memory_ids"]) if (r := self._active_row(mid)) and r.status == "disputed"]
                strongest = max((r.confidence for r in q_rows), default=0.0)
                if q_rows and src["confidence"] - strongest < TRUST_MARGIN:
                    if strongest - src["confidence"] >= TRUST_MARGIN:
                        action = "reject"
                        target = max(q_rows, key=lambda r: r.confidence)
                        reason = reason or f"Much weaker than open dispute on {subject}.{attribute}; rejected."
                    elif action != "dispute":
                        action = "dispute"
                        target = q_rows[0]
                        reason = reason or f"Joins open dispute on {subject}.{attribute}."

            if target is not None and action in ("replace", "correct"):
                gap = target.confidence - src["confidence"]
                later = bool(valid_from_explicit and valid_from and target.valid_from and valid_from > target.valid_from)
                if action == "correct" and gap >= TRUST_MARGIN:
                    action = "reject"
                    reason = reason or f"Outweighed by more trusted {target.memory_id} ({target.confidence:.2f} vs {src['confidence']:.2f})."
                elif action == "replace" and target.status not in ("stale", "historical") and gap >= TRUST_MARGIN and not later:
                    action = "dispute"
                    reason = reason or f"{src['source']} claims a change from {target.memory_id}, but is much less trusted; opening dispute."

            new_id: str | None = None
            affected: list[str] = []
            stale: list[str] = []
            question_id: int | None = None

            if action == "retract":
                targets = [target] if target else [
                    r for r in self._rows_at(None, project, subject, attribute)
                    if r.context == context and r.status in LIVE_STATUSES and (value is None or r.value.lower() == value.lower())
                ]
                if not targets:
                    res_id = None
                    reason = reason or "Nothing matching to retract."
                else:
                    gone: list[Memory] = []
                    for t in targets:
                        backed = any(slug(s.get("source")) == slug(src["source"]) for s in t.sources)
                        if not backed and t.confidence - src["confidence"] >= TRUST_MARGIN:
                            action = "reject"
                            reason = f"Retraction by {src['source']} refused: much less trusted than {t.memory_id}."
                            continue
                        others = [s for s in t.sources if slug(s.get("source")) != slug(src["source"])]
                        if others and len(others) < len(t.sources):
                            self._new_version(
                                t.memory_id, T, drop_source=src["source"], action="retract",
                                reason=reason or f"{src['source']} withdrew support.", session_id=sid,
                            )
                            affected.append(t.memory_id)
                        else:
                            self._new_version(
                                t.memory_id, T, status="rejected", action="retract",
                                reason=reason or f"Retracted by {src['source']}.", session_id=sid,
                            )
                            affected.append(t.memory_id)
                            gone.append(t)
                    if len(gone) == 1:
                        prev = next(
                            (h for h in self._rows_at(None, project, subject, attribute)
                             if h.context == context and h.status == "historical" and h.valid_to and h.valid_to == gone[0].valid_from),
                            None,
                        )
                        if prev:
                            self._new_version(
                                prev.memory_id, T, status="active", clear_valid_to=True, action="retract",
                                reason=f"Restored after {gone[0].memory_id} was retracted.", session_id=sid,
                            )
                            affected.append(prev.memory_id)
                    if gone and open_q:
                        gone_ids = {g.memory_id for g in gone}
                        left = [
                            r for mid in json.loads(open_q["memory_ids"])
                            if mid not in gone_ids and (r := self._active_row(mid)) and r.status == "disputed"
                        ]
                        if len(left) == 1:
                            self._new_version(
                                left[0].memory_id, T, status="active", action="resolve",
                                reason=f"Dispute settled after competing claim retracted by {src['source']}.", session_id=sid,
                            )
                            self.conn.execute(
                                "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
                                (T, f"auto: competing claim retracted by {src['source']}", open_q["id"]),
                            )
                            affected.append(left[0].memory_id)
                            question_id = open_q["id"]
                        elif not left:
                            self.conn.execute(
                                "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
                                (T, "auto: all disputed options retracted", open_q["id"]),
                            )
                            question_id = open_q["id"]
                        else:
                            self.conn.execute(
                                "UPDATE questions SET memory_ids = ? WHERE id = ?",
                                (json.dumps([r.memory_id for r in left]), open_q["id"]),
                            )
                            question_id = open_q["id"]
                    for g in gone:
                        stale.extend(self._cascade_stale(g.memory_id, T, f"{g.subject}.{g.attribute} retracted", {g.memory_id}))
                    res_id = targets[0].memory_id

            elif (action == "historical" and target is not None and target.status in ("active", "stale", "historical")
                  and target.value.lower() == value.lower()):
                # The target is the past value itself: close it instead of storing a second copy.
                self._new_version(
                    target.memory_id, T, status="historical",
                    valid_to=None if target.status == "historical" else (valid_to or T), add_source=src,
                    reason=reason or "Closed as historical.", action="historical", session_id=sid,
                )
                affected.append(target.memory_id)
                res_id = target.memory_id

            elif action in ("add", "coexist", "historical"):
                status = "historical" if (action == "historical" or (valid_to and valid_to <= T)) else "active"
                new_id = self._next_id()
                self._insert_memory(
                    memory_id=new_id, version=1, project=project, subject=subject, attribute=attribute,
                    value=value, context=context, status=status, confidence=src["confidence"],
                    valid_from=valid_from, valid_to=valid_to, recorded_at=T, sources=[src],
                    reason=reason or ("Stored as historical." if status == "historical" else "Added to memory."),
                    action=action, session_id=sid, from_file=from_file, file_sha256=file_sha,
                )
                if action == "coexist":
                    peers = coexist_with or ([target.memory_id] if target else [
                        r.memory_id for r in self._rows_at(None, project, subject, attribute)
                        if r.memory_id != new_id and r.status in LIVE_STATUSES
                    ][:4])
                    for p in peers:
                        self._add_edge("coexists", new_id, p, T, reason or "coexisting values")
                elif action == "historical" and target:
                    self._add_edge("supersedes", target.memory_id, new_id, T, "later value")
                elif open_q and status == "active":
                    for mid in json.loads(open_q["memory_ids"]):
                        if (r := self._active_row(mid)) and r.status == "disputed":
                            self._new_version(mid, T, status="rejected", action="resolve", reason=f"Overruled by authoritative {src['source']}.", session_id=sid)
                            self._add_edge("supersedes", new_id, mid, T, "settles dispute")
                            affected.append(mid)
                            stale.extend(self._cascade_stale(mid, T, f"settled to '{value}'", {new_id, mid}, relink_to=new_id))
                    self.conn.execute(
                        "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
                        (T, f"auto: settled by {src['source']}", open_q["id"]),
                    )
                    question_id = open_q["id"]
                res_id = new_id

            elif action == "reinforce":
                if target is None:
                    raise ValueError("reinforce requires an existing target_id")
                earlier = valid_from if (valid_from_explicit and valid_from and target.valid_from and valid_from < target.valid_from) else None
                if earlier:
                    affected.extend(self._move_handover(target, earlier, T, sid))
                new_status = "active" if target.status == "stale" else None
                self._new_version(
                    target.memory_id, T, status=new_status, valid_from=earlier, add_source=src,
                    reason=reason or f"Confirmed by {src['source']}.", action="reinforce", session_id=sid,
                    from_file=from_file or None, file_sha256=file_sha or None,
                )
                affected.append(target.memory_id)
                updated = self._active_row(target.memory_id)
                if updated and target.status == "disputed" and open_q:
                    rivals = [
                        r for mid in json.loads(open_q["memory_ids"])
                        if mid != target.memory_id and (r := self._active_row(mid)) and r.status == "disputed"
                    ]
                    best_rival = max((r.confidence for r in rivals), default=0.0)
                    if updated.confidence - best_rival >= TRUST_MARGIN:
                        self._new_version(
                            target.memory_id, T, status="active", action="resolve",
                            reason=f"Dispute settled by evidence ({updated.confidence:.2f} vs {best_rival:.2f}).",
                            session_id=sid,
                        )
                        for r in rivals:
                            self._new_version(r.memory_id, T, status="rejected", action="resolve", reason=f"Lost dispute to '{updated.value}'.", session_id=sid)
                            affected.append(r.memory_id)
                        self.conn.execute(
                            "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
                            (T, f"auto: evidence favoured '{updated.value}'", open_q["id"]),
                        )
                        question_id = open_q["id"]
                res_id = target.memory_id

            elif action == "modify":
                if target is None:
                    raise ValueError("modify requires an existing target_id")
                redate = valid_from if (valid_from_explicit and valid_from and valid_from != target.valid_from) else None
                if redate:
                    affected.extend(self._move_handover(target, redate, T, sid))
                self._new_version(
                    target.memory_id, T, status="historical" if target.status == "historical" else "active",
                    value=value, valid_from=redate, add_source=src,
                    reason=reason or f"Refined from '{target.value}' to '{value}'.",
                    action="modify", session_id=sid,
                    from_file=from_file or None, file_sha256=file_sha or None,
                )
                self._add_edge("refines", target.memory_id, target.memory_id, T, f"refined to '{value}'")
                affected.append(target.memory_id)
                res_id = target.memory_id

            elif action in ("replace", "correct"):
                if target is None:
                    raise ValueError(f"{action} requires an existing target_id")
                new_id = self._next_id()
                new_vf = valid_from if (action == "replace" or valid_from_explicit) else target.valid_from
                # A step inside a closed period stays history and ends where the target used to end.
                past = target.status == "historical"
                self._insert_memory(
                    memory_id=new_id, version=1, project=project, subject=subject, attribute=attribute,
                    value=value, context=context, status="historical" if past else "active", confidence=src["confidence"],
                    valid_from=new_vf, valid_to=(valid_to or target.valid_to) if past else valid_to, recorded_at=T, sources=[src],
                    reason=reason or (f"Replaced {target.memory_id} ('{target.value}')." if action == "replace" else f"Corrected {target.memory_id} ('{target.value}')."),
                    action=action, session_id=sid, from_file=from_file, file_sha256=file_sha,
                )
                if action == "replace":
                    self._new_version(
                        target.memory_id, T, status="historical", valid_to=new_vf, action="replace",
                        reason=f"Superseded by '{value}' ({new_id}).", session_id=sid,
                    )
                    self._add_edge("supersedes", new_id, target.memory_id, T, reason or "updated value")
                else:
                    self._new_version(
                        target.memory_id, T, status="rejected", action="correct",
                        reason=f"Corrected by {src['source']} ('{value}').", session_id=sid,
                    )
                    self._add_edge("supersedes", new_id, target.memory_id, T, "correction")
                    self._add_edge("contradicts", new_id, target.memory_id, T, reason or "correction")
                affected.append(target.memory_id)
                if not past:
                    stale.extend(self._cascade_stale(
                        target.memory_id, T, f"{subject}.{attribute}: '{target.value}' -> '{value}'",
                        {new_id, target.memory_id}, relink_to=new_id,
                    ))
                res_id = new_id

            elif action == "reject":
                new_id = self._next_id()
                self._insert_memory(
                    memory_id=new_id, version=1, project=project, subject=subject, attribute=attribute,
                    value=value, context=context, status="rejected", confidence=src["confidence"],
                    valid_from=valid_from, valid_to=valid_to, recorded_at=T, sources=[src],
                    reason=reason or "Rejected as outweighed by more trusted memory.",
                    action="reject", session_id=sid, from_file=from_file, file_sha256=file_sha,
                )
                if target:
                    self._add_edge("contradicts", new_id, target.memory_id, T, "rejected")
                res_id = new_id

            elif action == "dispute":
                new_id = self._next_id()
                self._insert_memory(
                    memory_id=new_id, version=1, project=project, subject=subject, attribute=attribute,
                    value=value, context=context, status="disputed", confidence=src["confidence"],
                    valid_from=valid_from, valid_to=valid_to, recorded_at=T, sources=[src],
                    reason=reason or "Conflicting claim with similar trust; awaiting user resolution.",
                    action="dispute", session_id=sid, from_file=from_file, file_sha256=file_sha,
                )
                rivals: list[Memory] = []
                if target:
                    rivals.append(target)
                for r in self._rows_at(None, project, subject, attribute):
                    if r.context == context and r.memory_id != new_id and r.status == "disputed" and r.memory_id not in {x.memory_id for x in rivals}:
                        rivals.append(r)
                for r in rivals:
                    if r.status != "disputed":
                        self._new_version(
                            r.memory_id, T, status="disputed", action="dispute",
                            reason=f"Disputed by {src['source']} ('{value}').", session_id=sid,
                        )
                        affected.append(r.memory_id)
                    self._add_edge("contradicts", new_id, r.memory_id, T, reason or "unresolved conflict")
                    stale.extend(self._cascade_stale(r.memory_id, T, f"{subject}.{attribute} became disputed", {new_id, r.memory_id}))
                opts = " vs ".join(f"{r.value!r} ({', '.join(s['source'] for s in r.sources)})" for r in rivals)
                q_text = (op.get("question") or "").strip() or (
                    f"What is {subject}.{attribute}{' (' + context + ')' if context else ''}? "
                    f"Sources disagree: {opts}{' vs ' if opts else ''}{value!r} ({src['source']})."
                )
                question_id = self._upsert_question(
                    project, subject, attribute, context,
                    [r.memory_id for r in rivals] + [new_id], q_text, T,
                )
                res_id = new_id

            home_id = new_id or (target.memory_id if target and action in ("reinforce", "modify") else None)
            if home_id and depends_on:
                for dep in depends_on:
                    if self._active_row(dep):
                        self._add_edge("depends_on", home_id, dep, T, "prerequisite fact")

            all_affected = list(dict.fromkeys(affected + stale))
            summary = f"{project + ': ' if project else ''}{subject}.{attribute}{'@' + context if context else ''}" + (f" = {value}" if value else "")
            event_id = self._log_event(
                T, action, src["source"], sid, summary, reason, res_id, all_affected,
                {k: v for k, v in op.items() if k != "quote" or v},
            )
            self.set_meta("clock", T)
            row = self._active_row(res_id) if res_id else None
            return {
                "event_id": event_id,
                "action": action,
                "reason": reason or (row.reason if row else ""),
                "memory_id": res_id,
                "memory": row.to_dict() if row else None,
                "affected": all_affected,
                "stale": stale,
                "question_id": question_id,
            }

    def resolve_question(
        self,
        question_id: int,
        chosen_id: str,
        mode: str = "correct",
        note: str = "",
        at: str | None = None,
    ) -> dict[str, Any]:
        if mode not in ("correct", "changed"):
            raise ValueError("mode must be 'correct' or 'changed'")
        with self._tx():
            q = self.conn.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
            if q is None or q["status"] != "open":
                raise ValueError(f"question {question_id} is not open")
            ids = json.loads(q["memory_ids"])
            if chosen_id not in ids:
                raise ValueError(f"{chosen_id} is not an option of question {question_id}")
            T = self._clock(at)
            winner = self._active_row(chosen_id)
            if winner is None:
                raise ValueError(f"memory {chosen_id} not found")
            self._new_version(
                chosen_id, T, status="historical" if winner.status == "historical" else "active",
                add_source={"source": "user", "origin": "user", "confidence": 0.9, "learned_at": T, "quote": note},
                action="resolve", reason=f"Chosen by user in question #{question_id}. {note}".strip(),
            )
            losers: list[str] = []
            for other in ids:
                if other == chosen_id:
                    continue
                row = self._active_row(other)
                if row and row.status != "rejected":
                    if mode == "changed":
                        self._new_version(
                            other, T, status="historical", valid_to=winner.valid_from, action="resolve",
                            reason=f"User resolution #{question_id}: was true before '{winner.value}'.",
                        )
                    else:
                        self._new_version(
                            other, T, status="rejected", action="resolve",
                            reason=f"User resolution #{question_id}: '{winner.value}' is correct.",
                        )
                    losers.append(other)
            self.conn.execute(
                "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
                (T, f"user chose {chosen_id} ({mode})", question_id),
            )
            reason = f"Question #{question_id} resolved by user: '{winner.value}' ({mode})."
            self._log_event(
                T, "resolve", "user", "", f"resolve #{question_id} -> {winner.value}",
                reason, chosen_id, losers, {"question_id": question_id, "chosen_id": chosen_id, "mode": mode, "note": note},
            )
            self.set_meta("clock", T)
            return {"question_id": question_id, "action": "resolve", "reason": reason, "memory": self._active_row(chosen_id).to_dict()}

    def check_files(self, project: str | None = None) -> list[dict[str, Any]]:
        """Re-hash watched from_file paths; mark active memories from modified/missing files stale."""
        p = slug(project) if project is not None else None
        with self._tx():
            hashes: dict[str, str | None] = {}
            changed: list[Memory] = []
            for r in self._rows_at(None):
                if r.status == "active" and r.from_file and (p is None or r.project in (p, "")):
                    cur_hash = hashes.setdefault(r.from_file, paths.fingerprint(r.from_file))
                    if cur_hash != r.file_sha256:
                        changed.append(r)
            if not changed:
                return []
            T, out = self._clock(), []
            for r in changed:
                cur = self._active_row(r.memory_id)
                if not cur or cur.status != "active":
                    continue
                why = f"Stale: file {r.from_file} {'has changed' if hashes[r.from_file] else 'can no longer be read'} since it was read."
                self._new_version(r.memory_id, T, status="stale", action="stale", reason=why)
                stale = self._cascade_stale(r.memory_id, T, f"{r.subject}.{r.attribute} file changed", {r.memory_id})
                out.append({
                    "memory_id": r.memory_id, "project": r.project, "subject": r.subject,
                    "attribute": r.attribute, "context": r.context, "value": r.value,
                    "file": r.from_file, "reason": why, "stale": stale,
                })
            if out:
                self.set_meta("clock", T)
            return out

    def purge(
        self,
        subject: str,
        attribute: str,
        value: str | None = None,
        context: str | None = None,
        project: str | None = None,
        dry_run: bool = False,
        at: str | None = None,
    ) -> dict[str, Any]:
        """Permanently scrub a fact's values and quotes from every version, log, and search index."""
        with self._lock:
            s, a = slug(subject), attr_slug(attribute)
            p = self._resolve_project(s, a, project)
            rows = [
                Memory.from_row(r)
                for r in self.conn.execute(
                    "SELECT * FROM memories WHERE project = ? AND subject = ? AND attribute = ? ORDER BY row_id",
                    (p, s, a),
                )
            ]
            if context is not None:
                ctx = slug(context)
                rows = [r for r in rows if r.context == ctx]
            if value is not None:
                rows = [r for r in rows if r.value.lower() == value.strip().lower()]
            ids = list(dict.fromkeys(r.memory_id for r in rows))
            versions = [
                Memory.from_row(v)
                for mid in ids
                for v in self.conn.execute("SELECT * FROM memories WHERE memory_id = ? ORDER BY version", (mid,))
                if v["value"] != PURGED
            ]
            if not versions:
                raise ValueError(f"Nothing to purge for {s}.{a}.")
            latest = {v.memory_id: v for v in versions}
            res = {
                "subject": s, "attribute": a, "project": p, "versions": len(versions), "dry_run": dry_run,
                "memories": [
                    {
                        "memory_id": mid, "context": latest[mid].context, "status": latest[mid].status,
                        "versions": sum(v.memory_id == mid for v in versions),
                        "value": sensitive.mask(latest[mid].value),
                    }
                    for mid in ids if mid in latest
                ],
            }
            if dry_run:
                return res

            with self._tx():
                T = self._clock(at)
                purged_set = set(ids)
                values = {v.value for v in versions} - {PURGED}
                texts = sorted(
                    values | ({x["quote"] for v in versions for x in v.sources if x.get("quote")} - {PURGED}),
                    key=len, reverse=True,
                )

                def scrub(text: str) -> str:
                    for t in texts:
                        text = text.replace(f"'{t}'", f"'{PURGED}'")
                        if len(t) >= PURGE_BARE_MIN:
                            text = text.replace(t, PURGED)
                    return text

                self.conn.execute("PRAGMA secure_delete = ON")
                for v in versions:
                    srcs = [{**x, "quote": PURGED} if x.get("quote") else x for x in v.sources]
                    self.conn.execute(
                        "UPDATE memories SET value = ?, sources = ?, reason = ? WHERE row_id = ?",
                        (PURGED, json.dumps(_scrub_json(srcs, scrub)), scrub(v.reason), v.row_id),
                    )
                    self._fts_reindex(v.to_dict(), PURGED)
                for r in self.conn.execute("SELECT row_id, reason, sources FROM memories").fetchall():
                    new_r, new_s = scrub(r["reason"]), json.dumps(_scrub_json(json.loads(r["sources"]), scrub))
                    if (new_r, new_s) != (r["reason"], r["sources"]):
                        self.conn.execute("UPDATE memories SET reason = ?, sources = ? WHERE row_id = ?", (new_r, new_s, r["row_id"]))
                for r in self.conn.execute("SELECT id, summary, reason, payload FROM events").fetchall():
                    new_vals = (scrub(r["summary"]), scrub(r["reason"]), json.dumps(_scrub_json(json.loads(r["payload"]), scrub)))
                    if new_vals != (r["summary"], r["reason"], r["payload"]):
                        self.conn.execute("UPDATE events SET summary = ?, reason = ?, payload = ? WHERE id = ?", (*new_vals, r["id"]))
                for r in self.conn.execute("SELECT id, question, resolution FROM questions").fetchall():
                    new_q, new_res = scrub(r["question"]), scrub(r["resolution"])
                    if (new_q, new_res) != (r["question"], r["resolution"]):
                        self.conn.execute("UPDATE questions SET question = ?, resolution = ? WHERE id = ?", (new_q, new_res, r["id"]))
                for r in self.conn.execute("SELECT id, reason FROM edges").fetchall():
                    new_reason = scrub(r["reason"])
                    if new_reason != r["reason"]:
                        self.conn.execute("UPDATE edges SET reason = ? WHERE id = ?", (new_reason, r["id"]))
                for t in values:
                    self.conn.execute("DELETE FROM embeddings WHERE instr(text, ?) > 0", (t,))

                live = [r for mid in ids if (r := self._active_row(mid)) and r.status in LIVE_STATUSES]
                stale: list[str] = []
                for r in live:
                    self._new_version(r.memory_id, T, status="rejected", action="purge", reason="Purged on request.")
                    stale.extend(self._cascade_stale(r.memory_id, T, f"{s}.{a} was purged", set(purged_set)))

                for q in self.conn.execute("SELECT * FROM questions WHERE status = 'open'").fetchall():
                    q_ids = json.loads(q["memory_ids"])
                    if purged_set & set(q_ids):
                        rest = [mid for mid in q_ids if mid not in purged_set and (r := self._active_row(mid)) and r.status in LIVE_STATUSES]
                        if len(rest) >= 2:
                            self.conn.execute("UPDATE questions SET memory_ids = ? WHERE id = ?", (json.dumps(rest), q["id"]))
                        else:
                            self.conn.execute(
                                "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = 'competing option purged' WHERE id = ?",
                                (T, q["id"]),
                            )
                            for mid in rest:
                                if (r := self._active_row(mid)) and r.status == "disputed":
                                    self._new_version(mid, T, status="active", action="resolve", reason="Competing value was purged.")
                self._log_event(T, "purge", "user", "", f"purge {s}.{a}", f"Purged {len(ids)} memory(s).", None, list(dict.fromkeys(ids + stale)), {"subject": s, "attribute": a, "project": p})
                self.set_meta("clock", T)
                res.update(purged_at=T, stale=stale)

            if self.fts:
                self.conn.execute("INSERT INTO memories_fts (memories_fts) VALUES ('optimize')")
                self.conn.commit()
            self.conn.execute("VACUUM")
            busy = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            res["compacted"] = not busy or busy[0] == 0
            return res

    def upsert_session(
        self,
        session_id: str,
        *,
        project: str = "",
        path: str = "",
        title: str = "",
        started_at: str | None = None,
        ended_at: str | None = None,
        byte_offset: int = 0,
        mtime: float = 0.0,
        summary: str = "",
        open_tasks: list[str] | None = None,
        facts_delta: int = 0,
    ) -> dict[str, Any]:
        with self._tx():
            now = now_ts()
            existing = self.conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            tasks_json = json.dumps(open_tasks if open_tasks is not None else (json.loads(existing["open_tasks"]) if existing else []))
            facts_count = (existing["facts_count"] if existing else 0) + facts_delta
            self.conn.execute(
                """INSERT INTO sessions (session_id, project, path, title, started_at, ended_at, byte_offset, mtime, summary, open_tasks, facts_count, synced_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET
                     project = CASE WHEN excluded.project != '' THEN excluded.project ELSE sessions.project END,
                     path = CASE WHEN excluded.path != '' THEN excluded.path ELSE sessions.path END,
                     title = CASE WHEN excluded.title != '' THEN excluded.title ELSE sessions.title END,
                     started_at = coalesce(sessions.started_at, excluded.started_at),
                     ended_at = coalesce(excluded.ended_at, sessions.ended_at),
                     byte_offset = max(sessions.byte_offset, excluded.byte_offset),
                     mtime = max(sessions.mtime, excluded.mtime),
                     summary = CASE WHEN excluded.summary != '' THEN excluded.summary ELSE sessions.summary END,
                     open_tasks = excluded.open_tasks,
                     facts_count = excluded.facts_count,
                     synced_at = excluded.synced_at""",
                (session_id, slug(project), path, title, to_ts(started_at), to_ts(ended_at), byte_offset, mtime, summary, tasks_json, facts_count, now),
            )
            session = self.get_session(session_id)
            assert session is not None
            return session

    @_locked
    def get_session(self, session_id: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["open_tasks"] = json.loads(d["open_tasks"] or "[]")
        return d

    @_locked
    def list_sessions(self, project: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if project is not None:
            p = slug(project)
            rows = self.conn.execute(
                "SELECT * FROM sessions WHERE project IN (?, '') ORDER BY coalesce(ended_at, synced_at) DESC LIMIT ?",
                (p, limit),
            )
        else:
            rows = self.conn.execute("SELECT * FROM sessions ORDER BY coalesce(ended_at, synced_at) DESC LIMIT ?", (limit,))
        return [{**dict(r), "open_tasks": json.loads(r["open_tasks"] or "[]")} for r in rows]

    def _resolve_project(self, subject: str, attribute: str | None, project: str | None) -> str:
        if project is not None:
            p = slug(project)
            if p and self._has_slot(p, subject, attribute):
                return p
            return "" if self._has_slot("", subject, attribute) else p
        if self._has_slot("", subject, attribute):
            return ""
        found = [
            r[0] for r in self.conn.execute(
                "SELECT DISTINCT project FROM memories WHERE subject = ?" + (" AND attribute = ?" if attribute else ""),
                (subject, attribute) if attribute else (subject,),
            ) if r[0]
        ]
        return found[0] if len(found) == 1 else ""

    def _has_slot(self, project: str, subject: str, attribute: str | None) -> bool:
        if attribute is None:
            return self.conn.execute("SELECT 1 FROM memories WHERE project = ? AND subject = ? LIMIT 1", (project, subject)).fetchone() is not None
        return self.conn.execute(
            "SELECT 1 FROM memories WHERE project = ? AND subject = ? AND attribute = ? LIMIT 1",
            (project, subject, attribute),
        ).fetchone() is not None

    def _in_force(self, live: list[Memory], held: list[Memory], at: str) -> tuple[list[Memory], list[Memory]]:
        scheduled = [r for r in live if r.valid_from and r.valid_from > at]
        if not scheduled:
            return live, []
        later_ids = {r.row_id for r in scheduled}
        starts = {r.valid_from for r in scheduled}
        prior = [
            Memory(**{**r.to_dict(), "status": "active"})
            for r in held
            if r.status == "historical" and r.valid_to in starts and _contains(r, at)
        ]
        return [r for r in live if r.row_id not in later_ids] + prior, scheduled

    def _pick_context(self, rows: list[Memory], context: str | None) -> tuple[list[Memory], str, list[Memory]]:
        if context is not None:
            ctx = slug(context)
            exact = [r for r in rows if r.context == ctx]
            others = [r for r in rows if r.context != ctx]
            if exact or not ctx:
                return exact, "", others
            glob = [r for r in rows if r.context == ""]
            return (glob, f"No value specific to '{ctx}'; using the global value.", others) if glob else ([], f"No value for context '{ctx}'.", others)
        glob = [r for r in rows if r.context == ""]
        others = [r for r in rows if r.context != ""]
        if glob:
            return glob, "", others
        if len({r.context for r in rows}) == 1:
            return rows, "", []
        return [], "", rows

    def _format_answer(
        self,
        project: str,
        subject: str,
        attribute: str,
        rows: list[Memory],
        context: str | None,
        mode: str,
        *,
        scheduled: list[Memory] | None = None,
        extra: dict | None = None,
    ) -> dict[str, Any]:
        chosen, note, others = self._pick_context(rows, context)
        upcoming = sorted(self._pick_context(scheduled or [], context)[0], key=lambda m: m.valid_from or "")
        if upcoming:
            sched_txt = "; ".join(f"to '{m.value}' on {m.valid_from[:10]}" for m in upcoming if m.valid_from)
            note = f"{note} Scheduled to change {sched_txt}.".strip()
        ans: dict[str, Any] = {
            "project": project, "subject": subject, "attribute": attribute, "context": context,
            "mode": mode, "note": note, **(extra or {}),
            "scheduled": [
                {"memory_id": m.memory_id, "value": m.value, "valid_from": m.valid_from, "confidence": m.confidence}
                for m in upcoming
            ],
        }
        if not chosen and others:
            return {
                **ans, "status": "context_dependent", "value": None,
                "values": sorted({r.value for r in others}),
                "note": note or "Value depends on context; specify one.",
                "memories": [], "alternatives": [r.to_dict() for r in others], "question": None,
            }
        chosen.sort(key=lambda m: (_STATUS_RANK[m.status], -m.confidence))
        values = list(dict.fromkeys(m.value for m in chosen))
        if not chosen:
            status = "none"
        elif any(m.status == "disputed" for m in chosen):
            status = "disputed"
        else:
            status = chosen[0].status
        q_row = self._open_question(project, subject, attribute, chosen[0].context) if status == "disputed" and mode == "current" else None
        ans.update(
            status=status,
            value=None if status in ("none", "disputed") else (", ".join(values) if len(values) > 1 else values[0]),
            values=values,
            confidence=chosen[0].confidence if chosen else None,
            memories=[m.to_dict() for m in chosen],
            alternatives=[r.to_dict() for r in others if r.status in LIVE_STATUSES],
            question={"id": q_row["id"], "question": q_row["question"]} if q_row else None,
        )
        if status == "stale":
            ans["note"] = f"{note} Needs re-confirmation before relying on this.".strip()
        return ans

    def _dependents_summary(self, memory_ids: list[str], at: str | None = None, skip: set[tuple[str, str, str]] = frozenset()) -> list[dict]:
        out, seen = [], set()
        for mid in memory_ids:
            for dep_id in self._dependents_of(mid, at):
                if dep_id in seen:
                    continue
                seen.add(dep_id)
                row = self._row_at(dep_id, at)
                if row and row.status in LIVE_STATUSES and (row.project, row.subject, row.attribute) not in skip:
                    out.append({
                        "memory_id": row.memory_id, "project": row.project, "subject": row.subject,
                        "attribute": row.attribute, "value": row.value, "status": row.status, "context": row.context,
                    })
        return out

    @_locked
    def current(self, subject: str, attribute: str, context: str | None = None, project: str | None = None, include_history: bool = True) -> dict[str, Any]:
        s, a = slug(subject), attr_slug(attribute)
        p = self._resolve_project(s, a, project)
        held = self._rows_at(None, p, s, a)
        live, scheduled = self._in_force([r for r in held if r.status in LIVE_STATUSES], held, self._clock())
        ans = self._format_answer(p, s, a, live, context, "current", scheduled=scheduled)
        if include_history:
            all_rows = [
                Memory.from_row(r)
                for r in self.conn.execute(
                    "SELECT * FROM memories WHERE project = ? AND subject = ? AND attribute = ? ORDER BY row_id",
                    (p, s, a),
                )
            ]
            latest = {r.memory_id: r for r in all_rows}
            ans["history"] = [
                {
                    "memory_id": m.memory_id, "value": m.value, "context": m.context, "status": m.status,
                    "valid_from": m.valid_from, "valid_to": m.valid_to, "confidence": m.confidence,
                    "sources": [x["source"] for x in m.sources], "reason": m.reason, "session_id": m.session_id,
                }
                for m in latest.values()
            ]
            deps = self._dependents_summary([m["memory_id"] for m in ans["memories"]])
            if deps:
                ans["dependents"] = deps
        return ans

    @_locked
    def as_of(self, subject: str, attribute: str, when: str, context: str | None = None, project: str | None = None) -> dict[str, Any]:
        """What was true in the real world on `when`, using everything known today."""
        s, a, w = slug(subject), attr_slug(attribute), to_ts(when)
        p = self._resolve_project(s, a, project)
        held = [r for r in self._rows_at(None, p, s, a) if r.status != "rejected" and _contains(r, w)]
        return self._format_answer(p, s, a, held, context, "as_of", extra={"as_of": w})

    @_locked
    def believed_at(
        self,
        subject: str,
        attribute: str,
        at: str,
        context: str | None = None,
        valid_at: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """What the memory believed at transaction time `at` (optionally about world time `valid_at`)."""
        s, a, t = slug(subject), attr_slug(attribute), to_ts(at)
        p = self._resolve_project(s, a, project)
        held = self._rows_at(t, p, s, a)
        if valid_at:
            v = to_ts(valid_at)
            rows, scheduled = [r for r in held if r.status != "rejected" and _contains(r, v)], []
        else:
            rows, scheduled = self._in_force([r for r in held if r.status in LIVE_STATUSES], held, t)
        return self._format_answer(p, s, a, rows, context, "believed_at", scheduled=scheduled, extra={"at": t, "valid_at": to_ts(valid_at)})

    @_locked
    def describe_subject(self, subject: str, context: str | None = None, project: str | None = None) -> list[dict[str, Any]]:
        s = slug(subject)
        p = slug(project) if project else ""
        scopes = [p, ""] if p else [self._resolve_project(s, None, None)]
        attrs: dict[str, str] = {}
        for proj in dict.fromkeys(scopes):
            for r in self._rows_at(None, proj, s):
                attrs.setdefault(r.attribute, proj)
        return [self.current(s, a, context=context, project=proj) for a, proj in attrs.items()]

    @_locked
    def search(
        self,
        query: str,
        project: str | None = None,
        context: str | None = None,
        at: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in _STOPWORDS and len(w) > 1}
        here = slug(project) if project is not None else None
        ctx = slug(context) if context else None
        t = to_ts(at) if at else None

        tx_sql, tx_args = _tx_cond(t, "m.")
        scored: dict[tuple[str, str, str], float] = {}
        if words:
            if self.fts:
                match_expr = " OR ".join(f'"{w}"' for w in sorted(words))
                sql = (
                    f"SELECT m.project, m.subject, m.attribute, m.value, m.context, m.status "
                    f"FROM memories m JOIN (SELECT rowid FROM memories_fts WHERE memories_fts MATCH ?) f ON f.rowid = m.row_id "
                    f"WHERE m.status IN ({_LIVE_MARKS}) AND {tx_sql}"
                )
                rows = self.conn.execute(sql, [match_expr, *LIVE_STATUSES, *tx_args]).fetchall()
            else:
                rows = self.conn.execute(
                    f"SELECT project, subject, attribute, value, context, status FROM memories m WHERE status IN ({_LIVE_MARKS}) AND {tx_sql}",
                    [*LIVE_STATUSES, *tx_args],
                ).fetchall()
            for r in rows:
                if here is not None and r["project"] not in (here, ""):
                    continue
                s_toks = set(r["subject"].split("-"))
                a_toks = set(r["attribute"].split("_"))
                v_toks = set(re.findall(r"[a-z0-9]+", r["value"].lower()))
                p_toks = set(r["project"].split("-")) - {""}
                c_toks = set(r["context"].split("-")) - {""}
                score = 2.0 * len(words & s_toks) + 1.5 * len(words & a_toks) + len(words & v_toks) + len(words & p_toks) + len(words & c_toks)
                if score == 0:
                    continue
                if ctx is not None:
                    score += 1.0 if r["context"] == ctx else (-0.5 if r["context"] else 0.0)
                if here is not None and r["project"] == here:
                    score += 1.5
                key = (r["project"], r["subject"], r["attribute"])
                scored[key] = max(scored.get(key, 0.0), score)

        ranked = sorted(scored, key=lambda k: -scored[k])

        if self.embedder and query.strip():
            live_vals: dict[tuple[str, str, str], list[str]] = defaultdict(list)
            for r in self._rows_at(t):
                if r.status in LIVE_STATUSES and (here is None or r.project in (here, "")):
                    k = (r.project, r.subject, r.attribute)
                    if r.value not in live_vals[k]:
                        live_vals[k].append(r.value)
            if sim := self._semantic_scores(query, live_vals):
                sem_ranked = sorted(sim, key=lambda k: -sim[k])[: max(limit * 2, 10)]
                ranked = fuse(ranked, sem_ranked) if ranked else sem_ranked

        chosen = ranked[:limit]
        chosen_set = set(chosen)
        out = []
        for proj, subj, attr in chosen:
            ans = self.believed_at(subj, attr, t, context=context, project=proj) if t else self.current(subj, attr, context=context, project=proj, include_history=False)
            deps = self._dependents_summary([m["memory_id"] for m in ans["memories"]], at=t, skip=chosen_set)
            item = {
                "project": ans["project"], "subject": ans["subject"], "attribute": ans["attribute"],
                "value": ans["value"], "values": ans["values"], "status": ans["status"],
                "context": ans["memories"][0]["context"] if ans["memories"] else context or "",
                "memory_ids": [m["memory_id"] for m in ans["memories"]],
            }
            if deps:
                item["dependents"] = deps
            if ans.get("question"):
                item["question"] = ans["question"]
            out.append(item)
        return out

    def _semantic_scores(self, query: str, live_vals: dict[tuple[str, str, str], list[str]]) -> dict[tuple[str, str, str], float]:
        if not self.embedder or not live_vals:
            return {}
        model = self.embedder.name
        texts = {k: f"{k[1]} {k[2].replace('_', ' ')}: {', '.join(vs)}" for k, vs in live_vals.items()}
        try:
            uniq = list(dict.fromkeys(texts.values()))
            cached: dict[str, list[float]] = {}
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                rows = self.conn.execute(
                    f"SELECT text, vector FROM embeddings WHERE model = ? AND text IN ({','.join('?' * len(chunk))})",
                    (model, *chunk),
                )
                cached.update({r["text"]: json.loads(r["vector"]) for r in rows})
            missing = [t for t in uniq if t not in cached]
            if missing:
                fresh = dict(zip(missing, self.embedder.embed(missing, "document"), strict=True))
                self.conn.executemany(
                    "INSERT OR REPLACE INTO embeddings (model, text, vector) VALUES (?, ?, ?)",
                    [(model, t, json.dumps(v)) for t, v in fresh.items()],
                )
                self.conn.commit()
                cached.update(fresh)
            qv = self.embedder.embed([query], "query")[0]
        except Exception as e:
            log.warning("embedding recall failed, using FTS5 only: %s", e)
            return {}
        return {k: cosine(qv, cached[t]) for k, t in texts.items()}

    @_locked
    def related_memories(self, project: str = "", text: str = "", limit: int = 30) -> list[dict[str, Any]]:
        """Return compact existing memories relevant to a project and text snippet for the Curator Agent."""
        p = slug(project)
        said = f"-{slug(text)}-"
        named = lambda r: bool(r.project) and (f"-{r.subject}-" in said or f"-{r.project}-" in said)
        rows = [
            r for r in self._rows_at(None)
            if (r.project in (p, "") or named(r)) and r.status in ("active", "disputed", "stale", "historical")
        ]
        if not rows:
            return []
        words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS and len(w) > 1}

        def rank(r: Memory) -> tuple[int, float, str]:
            live_rank = 1 if r.status in LIVE_STATUSES else 0
            toks = set(r.subject.split("-")) | set(r.attribute.split("_")) | set(re.findall(r"[a-z0-9]+", r.value.lower()))
            overlap = len(words & toks) + (0.5 if r.project == p and p else 0.0)
            return (live_rank, overlap, r.recorded_at)

        picked = sorted(rows, key=rank, reverse=True)[:limit]
        return [
            {
                "memory_id": r.memory_id, "project": r.project, "subject": r.subject,
                "attribute": r.attribute, "value": r.value, "context": r.context,
                "status": r.status, "confidence": r.confidence,
                "valid_from": r.valid_from, "valid_to": r.valid_to,
                "sources": [s["source"] for s in r.sources],
            }
            for r in picked
        ]

    @_locked
    def profile(self, project: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
        p = slug(project) if project else ""
        rows = [r for r in self._rows_at(None) if r.status == "active" and r.project in (p, "")]
        rows.sort(key=lambda r: r.last_confirmed, reverse=True)
        seen: set[tuple[str, str, str]] = set()
        proj_items, glob_items = [], []
        for r in rows:
            k = (r.subject, r.attribute, r.context)
            if k in seen:
                continue
            seen.add(k)
            item = {"memory_id": r.memory_id, "project": r.project, "subject": r.subject, "attribute": r.attribute, "value": r.value, "context": r.context, "status": r.status}
            (proj_items if r.project else glob_items).append(item)
        g_quota = max(limit // 2, limit - len(proj_items))
        kept_g = glob_items[:g_quota]
        return proj_items[: limit - len(kept_g)] + kept_g

    @_locked
    def questions(self, status: str | None = None, project: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM questions" + (" WHERE status = ?" if status else "") + " ORDER BY id"
        rows = self.conn.execute(sql, (status,) if status else ()).fetchall()
        out = []
        for q in rows:
            ids = json.loads(q["memory_ids"])
            opts = [r.to_dict() for mid in ids if (r := self._active_row(mid))]
            out.append({**dict(q), "memory_ids": ids, "options": opts})
        if project is None:
            return out
        p = slug(project)
        return sorted((q for q in out if q["project"] in (p, "")), key=lambda q: q["project"] != p)

    @_locked
    def attention(self, project: str | None = None) -> dict[str, Any]:
        p = slug(project) if project is not None else None
        stale = [
            {
                "memory_id": r.memory_id, "project": r.project, "subject": r.subject,
                "attribute": r.attribute, "value": r.value, "context": r.context, "reason": r.reason,
            }
            for r in self._rows_at(None)
            if r.status == "stale" and (p is None or r.project in (p, ""))
        ]
        return {"project": p, "questions": self.questions("open", project), "stale": stale}

    @_locked
    def review_items(self, project: str | None = None, unconfirmed_days: float = 90) -> dict[str, Any]:
        p = slug(project) if project is not None else None
        now = self._clock()
        rows = [r for r in self._rows_at(None) if p is None or r.project in (p, "")]
        stale = [r.to_dict() for r in rows if r.status == "stale"]
        unconfirmed = [
            r.to_dict() for r in rows
            if r.status == "active" and days_between(r.last_confirmed, now) > unconfirmed_days
            and not (r.from_file and paths.fingerprint(r.from_file) == r.file_sha256)
        ]
        return {
            "project": p,
            "questions": self.questions("open", project),
            "stale": stale,
            "unconfirmed": unconfirmed,
            "unconfirmed_days": unconfirmed_days,
        }

    @_locked
    def projects(self) -> list[str]:
        return sorted({r[0] for r in self.conn.execute("SELECT DISTINCT project FROM memories WHERE project != ''")})

    @_locked
    def subjects(self, project: str | None = None) -> list[str]:
        if project is None:
            return sorted({r[0] for r in self.conn.execute("SELECT DISTINCT subject FROM memories")})
        p = slug(project)
        return sorted({r[0] for r in self.conn.execute("SELECT DISTINCT subject FROM memories WHERE project IN (?, '')", (p,))})

    @_locked
    def all_rows(self) -> list[Memory]:
        return [Memory.from_row(r) for r in self.conn.execute("SELECT * FROM memories ORDER BY row_id")]

    @_locked
    def all_edges(self, at: str | None = None) -> list[dict[str, Any]]:
        if at is None:
            return [dict(r) for r in self.conn.execute("SELECT * FROM edges ORDER BY id")]
        return [dict(r) for r in self.conn.execute("SELECT * FROM edges WHERE created_at <= ? ORDER BY id", (to_ts(at),))]

    @_locked
    def events(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM events ORDER BY id LIMIT ?", (limit,))
        return [{**dict(r), "affected": json.loads(r["affected"] or "[]"), "payload": json.loads(r["payload"] or "{}")} for r in rows]

    @_locked
    def timeline(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT at FROM events ORDER BY 1")]

    @_locked
    def snapshot(self, at: str | None = None) -> dict[str, Any]:
        t = to_ts(at) if at else None
        rows = self._rows_at(t)
        ids = {r.memory_id for r in rows}
        nodes, edges, seen_subj, counts = [], [], set(), defaultdict(int)
        for r in rows:
            counts[r.status] += 1
            s_key = f"{r.project}/{r.subject}" if r.project else r.subject
            if s_key not in seen_subj:
                seen_subj.add(s_key)
                nodes.append({
                    "id": f"s:{s_key}", "type": "subject",
                    "label": f"{r.subject} ({r.project})" if r.project else r.subject,
                    "project": r.project,
                })
            nodes.append({
                "id": r.memory_id, "type": "memory", "parent": f"s:{s_key}",
                "label": f"{r.attribute}{'@' + r.context if r.context else ''}: {r.value}",
                "project": r.project, "subject": r.subject, "attribute": r.attribute,
                "value": r.value, "context": r.context, "status": r.status,
                "confidence": r.confidence, "version": r.version,
                "valid_from": r.valid_from, "valid_to": r.valid_to,
                "recorded_at": r.recorded_at, "reason": r.reason,
                "sources": [x["source"] for x in r.sources], "session_id": r.session_id,
            })
            edges.append({"source": f"s:{s_key}", "target": r.memory_id, "kind": "has"})
        for e in self.all_edges(t):
            if e["from_id"] in ids and e["to_id"] in ids and e["from_id"] != e["to_id"]:
                edges.append({"source": e["from_id"], "target": e["to_id"], "kind": e["kind"], "reason": e["reason"]})
        qs = [
            {**q, **({"status": "open"} if t is not None and q["resolved_at"] and q["resolved_at"] > t else {})}
            for q in self.questions()
            if t is None or q["created_at"] <= t
        ]
        return {"at": t, "nodes": nodes, "edges": edges, "counts": dict(counts), "questions": qs, "projects": sorted({r.project for r in rows} - {""})}
