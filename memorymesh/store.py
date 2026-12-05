"""Append-only SQLite persistence and FTS5 index for MemoryMesh."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable

from .models import LIVE_STATUSES, Belief

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY, trust REAL NOT NULL, description TEXT NOT NULL DEFAULT '', anchor REAL, anchored_by TEXT NOT NULL DEFAULT 'set', anchored_at TEXT, good REAL NOT NULL DEFAULT 0, bad REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS trust_events (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, at TEXT NOT NULL, event TEXT NOT NULL, weight REAL NOT NULL, belief_id TEXT, observation_id INTEGER, trust_before REAL, trust_after REAL NOT NULL, reason TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_trust_events ON trust_events (source, id);
CREATE TABLE IF NOT EXISTS aliases (kind TEXT NOT NULL, alias TEXT NOT NULL, canonical TEXT NOT NULL, PRIMARY KEY (kind, alias));
CREATE TABLE IF NOT EXISTS attributes (attribute_norm TEXT PRIMARY KEY, multi_valued INTEGER NOT NULL DEFAULT 0, freshness_days REAL);
CREATE TABLE IF NOT EXISTS embeddings (model TEXT NOT NULL, text TEXT NOT NULL, vector TEXT NOT NULL, PRIMARY KEY (model, text));
CREATE TABLE IF NOT EXISTS observations (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL, source TEXT NOT NULL, learned_at TEXT NOT NULL, action TEXT, reason TEXT, belief_id TEXT, affected TEXT);
CREATE TABLE IF NOT EXISTS beliefs (row_id INTEGER PRIMARY KEY AUTOINCREMENT, belief_id TEXT NOT NULL, version INTEGER NOT NULL, subject TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL, subject_norm TEXT NOT NULL, attribute_norm TEXT NOT NULL, value_norm TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', valid_from TEXT, valid_to TEXT, recorded_at TEXT NOT NULL, retired_at TEXT, status TEXT NOT NULL, confidence REAL NOT NULL, sources TEXT NOT NULL, reason TEXT NOT NULL, action TEXT NOT NULL, observation_id INTEGER);
CREATE INDEX IF NOT EXISTS idx_beliefs_slot ON beliefs (subject_norm, attribute_norm, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_id ON beliefs (belief_id, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_tx ON beliefs (recorded_at, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_subj ON beliefs (subject_norm);
CREATE INDEX IF NOT EXISTS idx_beliefs_attr ON beliefs (attribute_norm, retired_at);
CREATE TABLE IF NOT EXISTS links (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, from_belief TEXT NOT NULL, from_version INTEGER, to_belief TEXT NOT NULL, to_version INTEGER, created_at TEXT NOT NULL, observation_id INTEGER, reason TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_links_from ON links (from_belief);
CREATE INDEX IF NOT EXISTS idx_links_to ON links (to_belief);
CREATE TABLE IF NOT EXISTS dependencies (dependent_belief TEXT NOT NULL, on_subject_norm TEXT NOT NULL, on_attribute_norm TEXT NOT NULL, on_context TEXT NOT NULL DEFAULT '', on_subject TEXT NOT NULL, on_attribute TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (dependent_belief, on_subject_norm, on_attribute_norm, on_context));
CREATE INDEX IF NOT EXISTS idx_deps_slot ON dependencies (on_subject_norm, on_attribute_norm, on_context);
CREATE TABLE IF NOT EXISTS questions (id INTEGER PRIMARY KEY AUTOINCREMENT, subject_norm TEXT NOT NULL, attribute_norm TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', belief_ids TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, resolved_at TEXT, resolution TEXT);
"""

FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS beliefs_fts USING fts5(subject, attribute, value, context, project, content='', tokenize='unicode61')"
FTS_INSERT = "INSERT INTO beliefs_fts (rowid, subject, attribute, value, context, project) VALUES (?, ?, ?, ?, ?, ?)"
FTS_DELETE = "INSERT INTO beliefs_fts (beliefs_fts, rowid, subject, attribute, value, context, project) VALUES ('delete', ?, ?, ?, ?, ?, ?)"
_BELIEF_COLS = ("belief_id", "version", "subject", "attribute", "value", "subject_norm", "attribute_norm",
                "value_norm", "context", "valid_from", "valid_to", "recorded_at", "status", "confidence",
                "sources", "reason", "action", "observation_id")
_LIVE_VALS = [s.value for s in LIVE_STATUSES]
_LIVE_MARKS = ",".join("?" * len(LIVE_STATUSES))


def _scrub_json(obj, scrub: Callable[[str], str]):
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, list):
        return [_scrub_json(x, scrub) for x in obj]
    return {k: _scrub_json(v, scrub) for k, v in obj.items()} if isinstance(obj, dict) else obj


def _fts_fields(r) -> tuple:
    project, _, subject = r["subject_norm"].rpartition("/")
    return (r["row_id"], subject, r["attribute_norm"], r["value_norm"], r["context"], project)


def _tx_cond(at: str | None, p: str = "") -> tuple[str, list]:
    return (f"{p}retired_at IS NULL", []) if at is None else (f"{p}recorded_at <= ? AND ({p}retired_at IS NULL OR {p}retired_at > ?)", [at, at])


class Store:
    def __init__(self, path: str = ":memory:"):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.fts = self._open_fts()

    def exec(self, sql: str, args=()):
        return self.conn.execute(sql, args)

    def one(self, sql: str, args=()):
        return self.conn.execute(sql, args).fetchone()

    def beliefs(self, sql: str, args=()) -> list[Belief]:
        return [Belief.from_row(r) for r in self.conn.execute(sql, args)]

    def dicts(self, sql: str, args=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args)]

    def _migrate(self) -> None:
        if "freshness_days" not in {r["name"] for r in self.exec("PRAGMA table_info(attributes)")}:
            self.exec("ALTER TABLE attributes ADD COLUMN freshness_days REAL")
            self.commit()
        if "anchor" not in {r["name"] for r in self.exec("PRAGMA table_info(sources)")}:
            for ddl in ("anchor REAL", "anchored_by TEXT NOT NULL DEFAULT 'set'", "anchored_at TEXT", "good REAL NOT NULL DEFAULT 0", "bad REAL NOT NULL DEFAULT 0"):
                self.exec(f"ALTER TABLE sources ADD COLUMN {ddl}")
            self.exec("UPDATE sources SET anchor = trust, anchored_by = CASE WHEN description LIKE 'auto-registered%' THEN 'start' ELSE 'set' END")
            self.commit()

    def _open_fts(self) -> bool:
        try:
            self.exec(FTS_SCHEMA)
        except sqlite3.OperationalError:
            return False
        done = self.one("SELECT coalesce(max(rowid), 0) FROM beliefs_fts")[0]
        rows = self.exec("SELECT row_id, subject_norm, attribute_norm, value_norm, context FROM beliefs WHERE row_id > ? ORDER BY row_id", (done,))
        self.conn.executemany(FTS_INSERT, (_fts_fields(r) for r in rows))
        self.commit()
        return True

    def _reindex(self, row, new_norm: str) -> None:
        if self.fts:
            self.exec(FTS_DELETE, _fts_fields(row))
            self.exec(FTS_INSERT, _fts_fields({**row, "value_norm": new_norm}))

    def search(self, words: Iterable[str], at: str | None = None) -> list[sqlite3.Row]:
        terms = sorted({w for w in words if w and w.isalnum()})
        if not terms:
            return []
        join = "JOIN (SELECT rowid FROM beliefs_fts WHERE beliefs_fts MATCH ?) f ON f.rowid = b.row_id " if self.fts else ""
        tx_sql, tx_args = _tx_cond(at, "b.")
        args = ([" OR ".join(f'"{t}"' for t in terms)] if self.fts else []) + _LIVE_VALS + tx_args
        return self.exec(f"SELECT b.row_id, b.subject, b.attribute, b.subject_norm, b.attribute_norm, b.value_norm, b.context, b.status "
                         f"FROM beliefs b {join}WHERE b.status IN ({_LIVE_MARKS}) AND {tx_sql} ORDER BY b.row_id", args).fetchall()

    def get_meta(self, key: str) -> str | None:
        r = self.one("SELECT value FROM meta WHERE key = ?", (key,))
        return r["value"] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.exec("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def refresh_value_norms(self, normalize: Callable[[str, str], str], keep: str) -> int:
        changed = 0
        for r in self.exec("SELECT row_id, value, subject_norm, attribute_norm, value_norm, context FROM beliefs WHERE value != ?", (keep,)).fetchall():
            if (new := normalize(r["value"], r["attribute_norm"])) != r["value_norm"]:
                self.exec("UPDATE beliefs SET value_norm = ? WHERE row_id = ?", (new, r["row_id"]))
                self._reindex(dict(r), new)
                changed += 1
        return changed

    def list_sources(self) -> list[dict]:
        return self.dicts("SELECT * FROM sources ORDER BY trust DESC, name")

    def aliases(self, kind: str) -> dict[str, str]:
        return {r["alias"]: r["canonical"] for r in self.exec("SELECT alias, canonical FROM aliases WHERE kind = ?", (kind,))}

    def is_multi_valued(self, attribute_norm: str) -> bool:
        r = self.one("SELECT multi_valued FROM attributes WHERE attribute_norm = ?", (attribute_norm,))
        return bool(r and r["multi_valued"])

    def active_row(self, belief_id: str) -> Belief | None:
        return self.row_at(belief_id, None)

    def row_at(self, belief_id: str, at: str | None) -> Belief | None:
        tx_sql, tx_args = _tx_cond(at)
        r = self.one(f"SELECT * FROM beliefs WHERE belief_id = ? AND {tx_sql}", (belief_id, *tx_args))
        return Belief.from_row(r) if r else None

    def names(self, column: str) -> list[str]:
        if column not in ("subject_norm", "attribute_norm"):
            raise ValueError(column)
        return [r[0] for r in self.exec(f"WITH RECURSIVE n(x) AS (SELECT min({column}) FROM beliefs UNION ALL "
                                        f"SELECT (SELECT min({column}) FROM beliefs WHERE {column} > n.x) FROM n WHERE n.x IS NOT NULL) SELECT x FROM n WHERE x IS NOT NULL")]

    def live_values(self, project: str, attribute_norm: str | None = None, subject_norm: str | None = None,
                    other_than: str | None = None, limit: int | None = None) -> list[sqlite3.Row]:
        conds, args = ["retired_at IS NULL", f"status IN ({_LIVE_MARKS})"], list(_LIVE_VALS)
        for col, op, val in (("attribute_norm", "=", attribute_norm), ("subject_norm", "=", subject_norm), ("subject_norm", "!=", other_than)):
            if val is not None:
                conds.append(f"{col} {op} ?")
                args.append(val)
        conds.append("(instr(subject_norm, '/') = 0 OR substr(subject_norm, 1, ?) = ?)" if project else "instr(subject_norm, '/') = 0")
        if project:
            args += [len(project) + 1, project + "/"]
        sql = f"SELECT subject_norm, attribute_norm, value FROM beliefs WHERE {' AND '.join(conds)} ORDER BY row_id" + (" LIMIT ?" if limit is not None else "")
        return self.exec(sql, args + ([limit] if limit is not None else [])).fetchall()

    def rows_for_slot_all_versions(self, s: str, a: str) -> list[Belief]:
        return self.beliefs("SELECT * FROM beliefs WHERE subject_norm = ? AND attribute_norm = ? ORDER BY +row_id", (s, a))

    def all_rows(self) -> list[Belief]:
        return self.beliefs("SELECT * FROM beliefs ORDER BY row_id")

    def versions(self, belief_id: str) -> list[Belief]:
        return self.beliefs("SELECT * FROM beliefs WHERE belief_id = ? ORDER BY version", (belief_id,))

    def rows_at(self, at: str | None, subject_norm: str | None = None, attribute_norm: str | None = None) -> list[Belief]:
        tx_sql, args = _tx_cond(at)
        conds = [tx_sql]
        for col, val in (("subject_norm", subject_norm), ("attribute_norm", attribute_norm)):
            if val is not None:
                conds.append(f"{col} = ?")
                args.append(val)
        order = "+row_id" if subject_norm is not None and attribute_norm is not None else "row_id"
        return self.beliefs(f"SELECT * FROM beliefs WHERE {' AND '.join(conds)} ORDER BY {order}", args)

    def insert_row(self, **f) -> int:
        vals = [json.dumps(f[c]) if c == "sources" else f[c] for c in _BELIEF_COLS]
        cur = self.exec(f"INSERT INTO beliefs ({', '.join(_BELIEF_COLS)}, retired_at) VALUES ({','.join('?' * len(_BELIEF_COLS))}, NULL)", vals)
        if self.fts:
            self.exec(FTS_INSERT, _fts_fields({**f, "row_id": cur.lastrowid}))
        return cur.lastrowid

    def subjects(self) -> list[str]:
        return [r[0] for r in self.exec("SELECT DISTINCT subject_norm FROM beliefs ORDER BY 1")]

    def links_for(self, belief_ids: Iterable[str], at: str | None = None) -> list[dict]:
        ids = list(belief_ids)
        if not ids:
            return []
        m, extra = ",".join("?" * len(ids)), ((" AND created_at <= ?", [at]) if at is not None else ("", []))
        return self.dicts(f"SELECT * FROM links WHERE (from_belief IN ({m}) OR to_belief IN ({m})){extra[0]} ORDER BY id", ids + ids + extra[1])

    def all_links(self) -> list[dict]:
        return self.dicts("SELECT * FROM links ORDER BY id")

    def dependents_of(self, s: str, a: str, ctx: str, at: str | None = None) -> list[str]:
        extra = (" AND created_at <= ?", [at]) if at is not None else ("", [])
        return [r[0] for r in self.exec(f"SELECT dependent_belief FROM dependencies WHERE on_subject_norm = ? AND on_attribute_norm = ? AND on_context = ?{extra[0]} ORDER BY rowid", [s, a, ctx, *extra[1]])]

    def all_dependencies(self, at: str | None = None) -> list[dict]:
        return self.dicts("SELECT * FROM dependencies" + (" WHERE created_at <= ?" if at is not None else ""), (at,) if at is not None else ())

    def list_questions(self, status: str | None = None) -> list[dict]:
        rows = self.exec("SELECT * FROM questions" + (" WHERE status = ?" if status else "") + " ORDER BY id", (status,) if status else ())
        return [{**dict(r), "belief_ids": json.loads(r["belief_ids"])} for r in rows]

    def purge_text(self, rows: Iterable[Belief], marker: str, scrub: Callable[[str], str], obs_ids: set[int]) -> None:
        self.exec("PRAGMA secure_delete = ON")
        for r in rows:
            info = {"row_id": r.row_id, "subject_norm": r.subject_norm, "attribute_norm": r.attribute_norm, "value_norm": r.value_norm, "context": r.context}
            srcs = [{**x, "quote": marker} if x.get("quote") else x for x in r.sources]
            self.exec("UPDATE beliefs SET value = ?, value_norm = ?, sources = ?, reason = ? WHERE row_id = ?",
                      (marker, marker, json.dumps(_scrub_json(srcs, scrub)), scrub(r.reason), r.row_id))
            self._reindex(info, marker)
        for r in self.exec("SELECT row_id, reason, sources FROM beliefs").fetchall():
            new = (scrub(r["reason"]), json.dumps(_scrub_json(json.loads(r["sources"]), scrub)))
            if new != (r["reason"], r["sources"]):
                self.exec("UPDATE beliefs SET reason = ?, sources = ? WHERE row_id = ?", (*new, r["row_id"]))
        for r in self.exec("SELECT id, payload, reason FROM observations").fetchall():
            payload = json.loads(r["payload"])
            if r["id"] in obs_ids:
                payload.update({k: marker for k in ("value", "quote") if payload.get(k)})
            new = (json.dumps(_scrub_json(payload, scrub)), scrub(r["reason"]) if r["reason"] else r["reason"])
            if new != (r["payload"], r["reason"]):
                self.exec("UPDATE observations SET payload = ?, reason = ? WHERE id = ?", (*new, r["id"]))
        for table, cols in (("links", ("reason",)), ("questions", ("question", "resolution"))):
            for r in self.exec(f"SELECT id, {', '.join(cols)} FROM {table}").fetchall():
                new = [scrub(r[c]) if r[c] else r[c] for c in cols]
                if new != [r[c] for c in cols]:
                    self.exec(f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?", (*new, r["id"]))

    def compact(self) -> bool:
        if self.fts:
            self.exec("INSERT INTO beliefs_fts (beliefs_fts) VALUES ('optimize')")
            self.commit()
        self.exec("VACUUM")
        busy = self.one("PRAGMA wal_checkpoint(TRUNCATE)")
        return not busy or busy[0] == 0

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()
