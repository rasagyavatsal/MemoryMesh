"""SQLite persistence for MemoryMesh.

The store is deliberately dumb: it knows how to read and write rows, not how
to decide anything. All reasoning lives in ``engine.py`` (pure decisions) and
``memory.py`` (applying them).

Append-only discipline: the ``beliefs`` table is only ever INSERTed into,
plus one permitted UPDATE - closing a row's ``retired_at`` when a newer
version replaces it. No other column of an existing row is ever changed, so
the full history of what the memory believed, and when, is preserved. The
exception is ``value_norm``, the form a value is compared in: it is derived
from the stated value, so when the comparison rules improve it is worked out
again (``refresh_value_norms``) while the value as stated stays untouched.

The one exception is a purge (``MemoryMesh.purge``): when a person asks for a
value to be removed, such as a password stored by mistake, its text is
overwritten wherever it is kept. The rows stay, so the timeline keeps its
shape, but the value is gone from them.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Callable, Iterable, Optional

from .models import LIVE_STATUSES, Belief

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Per-source trust in [0, 1]. Drives reject / dispute decisions. ``trust`` is
-- learned from the anchor (the value a person set, or the starting trust) and the
-- weighted outcomes since then (``good``, ``bad``); see trust.py.
CREATE TABLE IF NOT EXISTS sources (
    name        TEXT PRIMARY KEY,
    trust       REAL NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    anchor      REAL,
    anchored_by TEXT NOT NULL DEFAULT 'set',   -- 'set' by a person, or 'start'
    anchored_at TEXT,
    good        REAL NOT NULL DEFAULT 0,
    bad         REAL NOT NULL DEFAULT 0
);

-- Why each source's trust changed: one row per outcome counted, and per anchor set.
CREATE TABLE IF NOT EXISTS trust_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source          TEXT NOT NULL,
    at              TEXT NOT NULL,
    event           TEXT NOT NULL,      -- an outcome of trust.OUTCOMES, or 'set' / 'start'
    weight          REAL NOT NULL,
    belief_id       TEXT,
    observation_id  INTEGER,
    trust_before    REAL,
    trust_after     REAL NOT NULL,
    reason          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trust_events ON trust_events (source, id);

-- Runtime aliases: kind is 'subject' or 'attribute'.
CREATE TABLE IF NOT EXISTS aliases (
    kind      TEXT NOT NULL,
    alias     TEXT NOT NULL,
    canonical TEXT NOT NULL,
    PRIMARY KEY (kind, alias)
);

-- Attributes that hold several values at once ("runs": nginx and redis), and
-- attributes with their own freshness window (NULL: the engine's default).
CREATE TABLE IF NOT EXISTS attributes (
    attribute_norm  TEXT PRIMARY KEY,
    multi_valued    INTEGER NOT NULL DEFAULT 0,
    freshness_days  REAL
);

-- Cached embeddings of fact descriptions, for optional recall by meaning.
CREATE TABLE IF NOT EXISTS embeddings (
    model   TEXT NOT NULL,
    text    TEXT NOT NULL,
    vector  TEXT NOT NULL,              -- JSON list of floats
    PRIMARY KEY (model, text)
);

-- Every claim the memory was ever told, and what it decided (provenance log).
CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    payload     TEXT NOT NULL,          -- the observation as JSON
    source      TEXT NOT NULL,
    learned_at  TEXT NOT NULL,
    action      TEXT,
    reason      TEXT,
    belief_id   TEXT,                   -- the belief this observation created or touched
    affected    TEXT                    -- JSON list of other beliefs changed (incl. stale cascade)
);

-- One row per belief *version*. belief_id is stable across versions.
CREATE TABLE IF NOT EXISTS beliefs (
    row_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    belief_id       TEXT NOT NULL,
    version         INTEGER NOT NULL,
    subject         TEXT NOT NULL,
    attribute       TEXT NOT NULL,
    value           TEXT NOT NULL,
    subject_norm    TEXT NOT NULL,
    attribute_norm  TEXT NOT NULL,
    value_norm      TEXT NOT NULL,
    context         TEXT NOT NULL DEFAULT '',
    valid_from      TEXT,               -- valid time: when it became true (NULL = unknown/always)
    valid_to        TEXT,               -- valid time: when it stopped being true (NULL = still true)
    recorded_at     TEXT NOT NULL,      -- transaction time: when this version was written
    retired_at      TEXT,               -- transaction time: when it was replaced (NULL = active)
    status          TEXT NOT NULL,
    confidence      REAL NOT NULL,
    sources         TEXT NOT NULL,      -- JSON list of {source, trust, certainty, learned_at, observation_id, quote}
    reason          TEXT NOT NULL,
    action          TEXT NOT NULL,      -- the engine action that produced this version
    observation_id  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_beliefs_slot   ON beliefs (subject_norm, attribute_norm, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_id     ON beliefs (belief_id, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_tx     ON beliefs (recorded_at, retired_at);
CREATE INDEX IF NOT EXISTS idx_beliefs_subj   ON beliefs (subject_norm);
CREATE INDEX IF NOT EXISTS idx_beliefs_attr   ON beliefs (attribute_norm, retired_at);

-- Typed edges between beliefs (supersedes, refines, contradicts, coexists).
CREATE TABLE IF NOT EXISTS links (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL,
    from_belief     TEXT NOT NULL,
    from_version    INTEGER,
    to_belief       TEXT NOT NULL,
    to_version      INTEGER,
    created_at      TEXT NOT NULL,
    observation_id  INTEGER,
    reason          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_links_from ON links (from_belief);
CREATE INDEX IF NOT EXISTS idx_links_to   ON links (to_belief);

-- "belief X depends on whatever is true in slot (subject, attribute, context)".
-- Dependencies point at slots, not at specific beliefs, so that when the slot's
-- value changes (a new belief replaces the old one) the dependent is still found.
CREATE TABLE IF NOT EXISTS dependencies (
    dependent_belief   TEXT NOT NULL,
    on_subject_norm    TEXT NOT NULL,
    on_attribute_norm  TEXT NOT NULL,
    on_context         TEXT NOT NULL DEFAULT '',
    on_subject         TEXT NOT NULL,
    on_attribute       TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    PRIMARY KEY (dependent_belief, on_subject_norm, on_attribute_norm, on_context)
);
CREATE INDEX IF NOT EXISTS idx_deps_slot ON dependencies (on_subject_norm, on_attribute_norm, on_context);

-- Open questions raised by disputes. The memory asks instead of guessing.
CREATE TABLE IF NOT EXISTS questions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_norm    TEXT NOT NULL,
    attribute_norm  TEXT NOT NULL,
    context         TEXT NOT NULL DEFAULT '',
    belief_ids      TEXT NOT NULL,      -- JSON list of competing beliefs
    question        TEXT NOT NULL,
    status          TEXT NOT NULL,      -- 'open' | 'resolved'
    created_at      TEXT NOT NULL,
    resolved_at     TEXT,
    resolution      TEXT
);
"""

# Words of each belief version, for finding candidate facts without reading every row.
# Contentless: it holds only the index, keyed by beliefs.row_id. Beliefs rows are never
# deleted, and only a purge changes these columns (it replaces the row's entry here).
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS beliefs_fts USING fts5(
    subject, attribute, value, context, project, content='', tokenize='unicode61'
)
"""
FTS_INSERT = ("INSERT INTO beliefs_fts (rowid, subject, attribute, value, context, project) "
              "VALUES (?, ?, ?, ?, ?, ?)")
# A contentless index forgets a row when told exactly what it indexed for it.
FTS_DELETE = ("INSERT INTO beliefs_fts (beliefs_fts, rowid, subject, attribute, value, context, "
              "project) VALUES ('delete', ?, ?, ?, ?, ?, ?)")


def _scrub_json(obj, scrub: Callable[[str], str]):
    """``obj`` with ``scrub`` applied to every string in it."""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, list):
        return [_scrub_json(x, scrub) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub_json(v, scrub) for k, v in obj.items()}
    return obj


def _fts_fields(r) -> tuple:
    project, _, subject = r["subject_norm"].rpartition("/")
    return (r["row_id"], subject, r["attribute_norm"], r["value_norm"], r["context"], project)


class Store:
    def __init__(self, path: str = ":memory:"):
        # check_same_thread=False: a caller may use one MemoryMesh from several
        # threads. MemoryMesh serialises access with a lock, so this is safe.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._add_missing_columns()
        self.fts = self._open_fts()

    def _add_missing_columns(self) -> None:
        """Bring a database written by an older MemoryMesh up to the current tables."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(attributes)")}
        if "freshness_days" not in cols:
            self.conn.execute("ALTER TABLE attributes ADD COLUMN freshness_days REAL")
            self.conn.commit()
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(sources)")}
        if "anchor" not in cols:
            # Trust from before it was learned is where learning starts. A source the
            # memory registered by itself keeps learning from a starting value.
            for ddl in ("anchor REAL", "anchored_by TEXT NOT NULL DEFAULT 'set'", "anchored_at TEXT",
                        "good REAL NOT NULL DEFAULT 0", "bad REAL NOT NULL DEFAULT 0"):
                self.conn.execute(f"ALTER TABLE sources ADD COLUMN {ddl}")
            self.conn.execute("UPDATE sources SET anchor = trust, anchored_by = CASE WHEN "
                              "description LIKE 'auto-registered%' THEN 'start' ELSE 'set' END")
            self.conn.commit()

    # -- full-text index -----------------------------------------------------
    def _open_fts(self) -> bool:
        """Create the full-text index of beliefs if needed and add any rows it lacks.

        Every version of every belief is indexed, so a search can replay a past
        moment too. Rows are only ever appended, so the index is behind exactly
        by the rows above the highest one it holds: a database from before the
        index, or one written by an older MemoryMesh, catches up here. Without
        FTS5 in the SQLite build, searches fall back to reading every row.
        """
        try:
            self.conn.execute(FTS_SCHEMA)
        except sqlite3.OperationalError:
            return False
        done = self.conn.execute("SELECT coalesce(max(rowid), 0) FROM beliefs_fts").fetchone()[0]
        rows = self.conn.execute(
            "SELECT row_id, subject_norm, attribute_norm, value_norm, context FROM beliefs "
            "WHERE row_id > ? ORDER BY row_id", (done,))
        self.conn.executemany(FTS_INSERT, (_fts_fields(r) for r in rows))
        self.conn.commit()
        return True

    def search(self, words: Iterable[str], at: Optional[str] = None) -> list[sqlite3.Row]:
        """Live facts held at transaction time ``at`` (None = now) that contain any of ``words``.

        A word matches a whole token of the subject, attribute, value, context
        or project ('server-a' holds 'server' and 'a'). Only what callers need
        to score a match is read: row_id, subject, attribute, subject_norm,
        attribute_norm, value_norm, context and status. Callers score the rows
        themselves; this only narrows which rows they look at.
        """
        terms = sorted({w for w in words if w and w.isalnum()})
        if not terms:
            return []
        sql = ("SELECT b.row_id, b.subject, b.attribute, b.subject_norm, b.attribute_norm, "
               "b.value_norm, b.context, b.status FROM beliefs b ")
        args: list = []
        if self.fts:
            sql += ("JOIN (SELECT rowid FROM beliefs_fts WHERE beliefs_fts MATCH ?) f "
                    "ON f.rowid = b.row_id ")
            args.append(" OR ".join(f'"{t}"' for t in terms))
        sql += f"WHERE b.status IN ({','.join('?' * len(LIVE_STATUSES))}) "
        args += [s.value for s in LIVE_STATUSES]
        if at is None:
            sql += "AND b.retired_at IS NULL"
        else:
            sql += "AND b.recorded_at <= ? AND (b.retired_at IS NULL OR b.retired_at > ?)"
            args += [at, at]
        return self.conn.execute(sql + " ORDER BY b.row_id", args).fetchall()

    # -- meta / clock --------------------------------------------------------
    def get_meta(self, key: str) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def refresh_value_norms(self, normalize: Callable[[str, str], str], keep: str) -> int:
        """Work out every row's comparison form again with ``normalize(value, attribute_norm)``.

        Rows whose value is ``keep`` (a purged value) are left as they are. Returns
        how many rows changed; their full-text entries are replaced too.
        """
        rows = self.conn.execute(
            "SELECT row_id, value, subject_norm, attribute_norm, value_norm, context FROM beliefs "
            "WHERE value != ?", (keep,)).fetchall()
        changed = 0
        for r in rows:
            new = normalize(r["value"], r["attribute_norm"])
            if new == r["value_norm"]:
                continue
            self.conn.execute("UPDATE beliefs SET value_norm = ? WHERE row_id = ?", (new, r["row_id"]))
            if self.fts:
                self.conn.execute(FTS_DELETE, _fts_fields(r))
                self.conn.execute(FTS_INSERT, _fts_fields({**dict(r), "value_norm": new}))
            changed += 1
        return changed

    def next_belief_id(self) -> str:
        n = int(self.get_meta("belief_seq") or 0) + 1
        self.set_meta("belief_seq", str(n))
        return f"b{n}"

    # -- sources & aliases ---------------------------------------------------
    def set_source(self, name: str, trust: float, description: str = "", anchored_by: str = "set",
                   at: Optional[str] = None) -> None:
        """Anchor a source's trust at ``trust``: learning starts over from there."""
        self.conn.execute(
            "INSERT INTO sources (name, trust, description, anchor, anchored_by, anchored_at, good, bad) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, 0) "
            "ON CONFLICT(name) DO UPDATE SET trust = excluded.trust, anchor = excluded.anchor, "
            "anchored_by = excluded.anchored_by, anchored_at = excluded.anchored_at, good = 0, bad = 0, "
            "description = CASE WHEN excluded.description = '' THEN sources.description "
            "ELSE excluded.description END",
            (name, trust, description, trust, anchored_by, at))

    def learn_source(self, name: str, trust: float, good: float, bad: float) -> None:
        """Store a source's learned trust and the record it was learned from."""
        self.conn.execute("UPDATE sources SET trust = ?, good = ?, bad = ? WHERE name = ?",
                          (trust, good, bad, name))

    def get_source(self, name: str):
        return self.conn.execute("SELECT * FROM sources WHERE name = ?", (name,)).fetchone()

    def list_sources(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM sources ORDER BY trust DESC, name")]

    def add_trust_event(self, source: str, at: str, event: str, weight: float,
                        belief_id: Optional[str], obs_id: Optional[int], before: Optional[float],
                        after: float, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO trust_events (source, at, event, weight, belief_id, observation_id, "
            "trust_before, trust_after, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source, at, event, weight, belief_id, obs_id, before, after, reason))

    def trust_events(self, source: Optional[str] = None) -> list[dict]:
        """Why trust changed, oldest first: every source's, or one source's."""
        sql, args = "SELECT * FROM trust_events", ()
        if source is not None:
            sql, args = sql + " WHERE source = ?", (source,)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY id", args)]

    def trust_records(self) -> dict[str, dict[str, int]]:
        """Each source's outcomes since its trust was last anchored, counted by kind."""
        rows = self.conn.execute(
            "SELECT source, event, count(*) AS n FROM trust_events t WHERE event NOT IN ('set', 'start') "
            "AND id > (SELECT coalesce(max(id), 0) FROM trust_events a WHERE a.source = t.source "
            "AND a.event IN ('set', 'start')) GROUP BY source, event")
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["source"], {})[r["event"]] = r["n"]
        return out

    def has_trust_event(self, source: str, event: str, belief_id: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM trust_events WHERE source = ? AND event = ? AND belief_id = ? LIMIT 1",
            (source, event, belief_id)).fetchone() is not None

    def set_alias(self, kind: str, alias: str, canonical: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO aliases (kind, alias, canonical) VALUES (?, ?, ?)",
            (kind, alias, canonical))

    def aliases(self, kind: str) -> dict[str, str]:
        rows = self.conn.execute("SELECT alias, canonical FROM aliases WHERE kind = ?", (kind,))
        return {r["alias"]: r["canonical"] for r in rows}

    def set_multi_valued(self, attribute_norm: str, multi: bool) -> None:
        self.conn.execute(
            "INSERT INTO attributes (attribute_norm, multi_valued) VALUES (?, ?) "
            "ON CONFLICT(attribute_norm) DO UPDATE SET multi_valued = excluded.multi_valued",
            (attribute_norm, int(multi)))

    def is_multi_valued(self, attribute_norm: str) -> bool:
        row = self.conn.execute("SELECT multi_valued FROM attributes WHERE attribute_norm = ?",
                                (attribute_norm,)).fetchone()
        return bool(row and row["multi_valued"])

    def set_freshness(self, attribute_norm: str, days: Optional[float]) -> None:
        """Give an attribute its own freshness window; None returns it to the default."""
        self.conn.execute(
            "INSERT INTO attributes (attribute_norm, freshness_days) VALUES (?, ?) "
            "ON CONFLICT(attribute_norm) DO UPDATE SET freshness_days = excluded.freshness_days",
            (attribute_norm, days))

    def freshness_days(self, attribute_norm: str) -> Optional[float]:
        row = self.conn.execute("SELECT freshness_days FROM attributes WHERE attribute_norm = ?",
                                (attribute_norm,)).fetchone()
        return row["freshness_days"] if row else None

    def freshness_windows(self) -> dict[str, float]:
        """Every attribute that has its own freshness window."""
        rows = self.conn.execute("SELECT attribute_norm, freshness_days FROM attributes "
                                 "WHERE freshness_days IS NOT NULL ORDER BY attribute_norm")
        return {r["attribute_norm"]: r["freshness_days"] for r in rows}

    def attribute_known(self, attribute_norm: str) -> bool:
        """Has the attribute been marked as holding one or several values, or used by any belief?

        A freshness window alone doesn't count: it says nothing about how many values
        the attribute holds, so the first claim can still declare it multi-valued.
        """
        return self.conn.execute(
            "SELECT 1 FROM attributes WHERE attribute_norm = ? "
            "AND (multi_valued = 1 OR freshness_days IS NULL) UNION ALL "
            "SELECT 1 FROM beliefs WHERE attribute_norm = ? LIMIT 1",
            (attribute_norm, attribute_norm)).fetchone() is not None

    def embeddings(self, model: str, texts: Iterable[str]) -> dict[str, list[float]]:
        texts = list(dict.fromkeys(texts))
        out: dict[str, list[float]] = {}
        for i in range(0, len(texts), 500):
            chunk = texts[i:i + 500]
            rows = self.conn.execute(
                f"SELECT text, vector FROM embeddings WHERE model = ? AND text IN "
                f"({','.join('?' * len(chunk))})", (model, *chunk))
            out.update({r["text"]: json.loads(r["vector"]) for r in rows})
        return out

    def put_embeddings(self, model: str, vectors: dict[str, list[float]]) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO embeddings (model, text, vector) VALUES (?, ?, ?)",
            [(model, t, json.dumps(v)) for t, v in vectors.items()])

    # -- observations --------------------------------------------------------
    def insert_observation(self, payload: dict, source: str, learned_at: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO observations (payload, source, learned_at) VALUES (?, ?, ?)",
            (json.dumps(payload), source, learned_at))
        return cur.lastrowid

    def finish_observation(self, obs_id: int, action: str, reason: str,
                           belief_id: Optional[str], affected: list) -> None:
        self.conn.execute(
            "UPDATE observations SET action = ?, reason = ?, belief_id = ?, affected = ? WHERE id = ?",
            (action, reason, belief_id, json.dumps(affected), obs_id))

    def observation_payloads(self, ids: Iterable[Optional[int]]) -> list[dict]:
        wanted = [i for i in ids if i is not None]
        if not wanted:
            return []
        marks = ",".join("?" * len(wanted))
        rows = self.conn.execute(f"SELECT payload FROM observations WHERE id IN ({marks})", wanted)
        return [json.loads(r["payload"]) for r in rows]

    def list_observations(self, limit: int = 500) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM observations ORDER BY id LIMIT ?", (limit,))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            d["affected"] = json.loads(d["affected"] or "[]")
            out.append(d)
        return out

    # -- beliefs -------------------------------------------------------------
    def active_rows_for_slot(self, subject_norm: str, attribute_norm: str) -> list[Belief]:
        rows = self.conn.execute(
            "SELECT * FROM beliefs WHERE subject_norm = ? AND attribute_norm = ? "
            "AND retired_at IS NULL ORDER BY row_id", (subject_norm, attribute_norm))
        return [Belief.from_row(r) for r in rows]

    def active_rows_named(self, kind: str, name_norm: str) -> list[Belief]:
        """Active rows whose subject (kind='subject') or attribute (kind='attribute') is ``name_norm``.

        A subject matches in every project too ('client-api/api' for 'api').
        """
        if kind == "subject":
            rows = self.conn.execute(
                "SELECT * FROM beliefs WHERE (subject_norm = ? OR subject_norm LIKE ?) "
                "AND retired_at IS NULL ORDER BY row_id", (name_norm, "%/" + name_norm))
        else:
            rows = self.conn.execute(
                "SELECT * FROM beliefs WHERE attribute_norm = ? AND retired_at IS NULL ORDER BY row_id",
                (name_norm,))
        return [Belief.from_row(r) for r in rows]

    def rename_references(self, kind: str, old_norm: str, new_norm: str) -> None:
        """Point dependencies and questions that name ``old_norm`` at ``new_norm``."""
        dep_col = {"subject": "on_subject_norm", "attribute": "on_attribute_norm"}[kind]
        q_col = {"subject": "subject_norm", "attribute": "attribute_norm"}[kind]
        for table, col in (("dependencies", dep_col), ("questions", q_col)):
            self.conn.execute(f"UPDATE {table} SET {col} = ? WHERE {col} = ?", (new_norm, old_norm))
            if kind == "subject":  # the same subject inside projects: 'proj/old' -> 'proj/new'
                self.conn.execute(
                    f"UPDATE {table} SET {col} = substr({col}, 1, length({col}) - ?) || ? "
                    f"WHERE {col} LIKE ?", (len(old_norm), new_norm, "%/" + old_norm))

    def active_row(self, belief_id: str) -> Optional[Belief]:
        r = self.conn.execute(
            "SELECT * FROM beliefs WHERE belief_id = ? AND retired_at IS NULL", (belief_id,)).fetchone()
        return Belief.from_row(r) if r else None

    def row_at(self, belief_id: str, at: Optional[str]) -> Optional[Belief]:
        """The version of a belief the memory held at transaction time ``at`` (None = now)."""
        if at is None:
            return self.active_row(belief_id)
        r = self.conn.execute(
            "SELECT * FROM beliefs WHERE belief_id = ? AND recorded_at <= ? "
            "AND (retired_at IS NULL OR retired_at > ?)", (belief_id, at, at)).fetchone()
        return Belief.from_row(r) if r else None

    def names(self, column: str) -> list[str]:
        """Every subject_norm or attribute_norm a belief row has, in order.

        Read off the column's index one name at a time, so it costs the number
        of names, not of rows.
        """
        if column not in ("subject_norm", "attribute_norm"):
            raise ValueError(column)
        return [r[0] for r in self.conn.execute(
            f"WITH RECURSIVE n(x) AS (SELECT min({column}) FROM beliefs UNION ALL "
            f"SELECT (SELECT min({column}) FROM beliefs WHERE {column} > n.x) FROM n "
            f"WHERE n.x IS NOT NULL) SELECT x FROM n WHERE x IS NOT NULL")]

    def live_values(self, project: str, attribute_norm: Optional[str] = None,
                    subject_norm: Optional[str] = None, other_than: Optional[str] = None,
                    limit: Optional[int] = None) -> list[sqlite3.Row]:
        """subject_norm, attribute_norm and value of live facts in reach of ``project``, oldest first.

        In reach are the project's own facts and global ones. Narrowed to one
        attribute or one subject, and leaving out the subject ``other_than``.
        """
        sql = (f"SELECT subject_norm, attribute_norm, value FROM beliefs WHERE retired_at IS NULL "
               f"AND status IN ({','.join('?' * len(LIVE_STATUSES))})")
        args: list = [s.value for s in LIVE_STATUSES]
        if attribute_norm is not None:
            sql += " AND attribute_norm = ?"
            args.append(attribute_norm)
        if subject_norm is not None:
            sql += " AND subject_norm = ?"
            args.append(subject_norm)
        if other_than is not None:
            sql += " AND subject_norm != ?"
            args.append(other_than)
        sql += " AND (instr(subject_norm, '/') = 0"
        if project:
            sql += " OR substr(subject_norm, 1, ?) = ?"
            args += [len(project) + 1, project + "/"]
        sql += ") ORDER BY row_id"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def rows_for_slot_all_versions(self, subject_norm: str, attribute_norm: str) -> list[Belief]:
        # '+row_id': see rows_at.
        rows = self.conn.execute(
            "SELECT * FROM beliefs WHERE subject_norm = ? AND attribute_norm = ? ORDER BY +row_id",
            (subject_norm, attribute_norm))
        return [Belief.from_row(r) for r in rows]

    def rows_for_subject_any(self, subject_norm: str) -> list:
        return self.conn.execute("SELECT row_id FROM beliefs WHERE subject_norm = ? LIMIT 1",
                                 (subject_norm,)).fetchall()

    def all_rows(self) -> list[Belief]:
        """Every version of every belief, retired ones included, in the order they were written."""
        return [Belief.from_row(r) for r in self.conn.execute("SELECT * FROM beliefs ORDER BY row_id")]

    def versions(self, belief_id: str) -> list[Belief]:
        rows = self.conn.execute(
            "SELECT * FROM beliefs WHERE belief_id = ? ORDER BY version", (belief_id,))
        return [Belief.from_row(r) for r in rows]

    def rows_at(self, at: Optional[str], subject_norm: Optional[str] = None,
                attribute_norm: Optional[str] = None) -> list[Belief]:
        """Rows the memory held at transaction time ``at`` (None = now)."""
        sql = "SELECT * FROM beliefs WHERE 1=1"
        args: list = []
        if at is None:
            sql += " AND retired_at IS NULL"
        else:
            sql += " AND recorded_at <= ? AND (retired_at IS NULL OR retired_at > ?)"
            args += [at, at]
        if subject_norm is not None:
            sql += " AND subject_norm = ?"
            args.append(subject_norm)
        if attribute_norm is not None:
            sql += " AND attribute_norm = ?"
            args.append(attribute_norm)
        # For one slot, '+row_id' keeps SQLite from reading the subject's rows in row
        # order to save a sort, and has it use the slot's own index instead.
        one_slot = subject_norm is not None and attribute_norm is not None
        sql += " ORDER BY +row_id" if one_slot else " ORDER BY row_id"
        return [Belief.from_row(r) for r in self.conn.execute(sql, args)]

    def retire_row(self, row_id: int, at: str) -> None:
        # The single permitted UPDATE on beliefs: close the transaction-time interval.
        self.conn.execute("UPDATE beliefs SET retired_at = ? WHERE row_id = ? AND retired_at IS NULL",
                          (at, row_id))

    def insert_row(self, **f) -> int:
        cur = self.conn.execute(
            "INSERT INTO beliefs (belief_id, version, subject, attribute, value, subject_norm, "
            "attribute_norm, value_norm, context, valid_from, valid_to, recorded_at, retired_at, "
            "status, confidence, sources, reason, action, observation_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)",
            (f["belief_id"], f["version"], f["subject"], f["attribute"], f["value"],
             f["subject_norm"], f["attribute_norm"], f["value_norm"], f["context"],
             f["valid_from"], f["valid_to"], f["recorded_at"], f["status"], f["confidence"],
             json.dumps(f["sources"]), f["reason"], f["action"], f["observation_id"]))
        if self.fts:  # in the same transaction, so a rollback drops both
            self.conn.execute(FTS_INSERT, _fts_fields({**f, "row_id": cur.lastrowid}))
        return cur.lastrowid

    def subjects(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT subject_norm FROM beliefs ORDER BY 1")]

    def transaction_times(self) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT learned_at FROM observations ORDER BY 1")]

    # -- links & dependencies -----------------------------------------------
    def add_link(self, kind: str, from_belief: str, to_belief: str, at: str, obs_id: Optional[int],
                 reason: str = "", from_version: Optional[int] = None,
                 to_version: Optional[int] = None) -> None:
        self.conn.execute(
            "INSERT INTO links (kind, from_belief, from_version, to_belief, to_version, created_at, "
            "observation_id, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, from_belief, from_version, to_belief, to_version, at, obs_id, reason))

    def links_for(self, belief_ids: Iterable[str], at: Optional[str] = None) -> list[dict]:
        ids = list(belief_ids)
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        sql = f"SELECT * FROM links WHERE (from_belief IN ({marks}) OR to_belief IN ({marks}))"
        args: list = ids + ids
        if at is not None:
            sql += " AND created_at <= ?"
            args.append(at)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY id", args)]

    def all_links(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM links ORDER BY id")]

    def add_dependency(self, dependent: str, s_norm: str, a_norm: str, ctx: str,
                       subject: str, attribute: str, at: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO dependencies (dependent_belief, on_subject_norm, on_attribute_norm, "
            "on_context, on_subject, on_attribute, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (dependent, s_norm, a_norm, ctx, subject, attribute, at))

    def dependents_of(self, s_norm: str, a_norm: str, ctx: str,
                      at: Optional[str] = None) -> list[str]:
        """Beliefs that depend on slot (s_norm, a_norm, ctx), as recorded by ``at`` (None = now)."""
        sql = ("SELECT dependent_belief FROM dependencies WHERE on_subject_norm = ? "
               "AND on_attribute_norm = ? AND on_context = ?")
        args: list = [s_norm, a_norm, ctx]
        if at is not None:
            sql += " AND created_at <= ?"
            args.append(at)
        return [r[0] for r in self.conn.execute(sql + " ORDER BY rowid", args)]

    def dependencies_of(self, belief_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM dependencies WHERE dependent_belief = ?", (belief_id,))
        return [dict(r) for r in rows]

    def all_dependencies(self, at: Optional[str] = None) -> list[dict]:
        sql, args = "SELECT * FROM dependencies", []
        if at is not None:
            sql += " WHERE created_at <= ?"
            args.append(at)
        return [dict(r) for r in self.conn.execute(sql, args)]

    # -- questions -----------------------------------------------------------
    def open_question_for(self, s_norm: str, a_norm: str, ctx: str):
        return self.conn.execute(
            "SELECT * FROM questions WHERE subject_norm = ? AND attribute_norm = ? AND context = ? "
            "AND status = 'open' ORDER BY id DESC", (s_norm, a_norm, ctx)).fetchone()

    def create_question(self, s_norm: str, a_norm: str, ctx: str, belief_ids: list[str],
                        question: str, at: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO questions (subject_norm, attribute_norm, context, belief_ids, question, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, 'open', ?)",
            (s_norm, a_norm, ctx, json.dumps(belief_ids), question, at))
        return cur.lastrowid

    def update_question(self, qid: int, belief_ids: list[str], question: str) -> None:
        self.conn.execute("UPDATE questions SET belief_ids = ?, question = ? WHERE id = ?",
                          (json.dumps(belief_ids), question, qid))

    def close_question(self, qid: int, at: str, resolution: str) -> None:
        self.conn.execute(
            "UPDATE questions SET status = 'resolved', resolved_at = ?, resolution = ? WHERE id = ?",
            (at, resolution, qid))

    def get_question(self, qid: int):
        return self.conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()

    def list_questions(self, status: Optional[str] = None) -> list[dict]:
        sql, args = "SELECT * FROM questions", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        out = []
        for r in self.conn.execute(sql + " ORDER BY id", args):
            d = dict(r)
            d["belief_ids"] = json.loads(d["belief_ids"])
            out.append(d)
        return out

    # -- purge ---------------------------------------------------------------
    def overwrite_values(self, rows: Iterable[Belief], marker: str, scrub: Callable[[str], str]) -> None:
        """Replace the value of each version in ``rows`` with ``marker``, everywhere it is kept.

        That is the row's value and normalised value, its entry in the full-text
        index, and the quotes of its sources; ``scrub`` cleans the rest of its text.
        Space the old text took is zeroed when SQLite frees it (``secure_delete``).
        """
        self.conn.execute("PRAGMA secure_delete = ON")
        for r in rows:
            row = {"row_id": r.row_id, "subject_norm": r.subject_norm,
                   "attribute_norm": r.attribute_norm, "value_norm": r.value_norm, "context": r.context}
            sources = [{**x, "quote": marker} if x.get("quote") else x for x in r.sources]
            self.conn.execute(
                "UPDATE beliefs SET value = ?, value_norm = ?, sources = ?, reason = ? WHERE row_id = ?",
                (marker, marker, json.dumps(_scrub_json(sources, scrub)), scrub(r.reason), r.row_id))
            if self.fts:
                self.conn.execute(FTS_DELETE, _fts_fields(row))
                self.conn.execute(FTS_INSERT, _fts_fields({**row, "value_norm": marker}))

    def scrub_text(self, scrub: Callable[[str], str], observation_ids: set[int], marker: str) -> None:
        """Run ``scrub`` over every free-text column that can mention a value.

        Reasons and quotes of every belief version, observation payloads and
        reasons, link reasons, and questions. The observations in
        ``observation_ids`` told the purged value itself, so their value and
        quote are replaced whole.
        """
        for r in self.conn.execute("SELECT row_id, reason, sources FROM beliefs").fetchall():
            reason, sources = scrub(r["reason"]), json.dumps(_scrub_json(json.loads(r["sources"]), scrub))
            if (reason, sources) != (r["reason"], r["sources"]):
                self.conn.execute("UPDATE beliefs SET reason = ?, sources = ? WHERE row_id = ?",
                                  (reason, sources, r["row_id"]))
        for r in self.conn.execute("SELECT id, payload, reason FROM observations").fetchall():
            payload = json.loads(r["payload"])
            if r["id"] in observation_ids:
                payload.update({k: marker for k in ("value", "quote") if payload.get(k)})
            payload = json.dumps(_scrub_json(payload, scrub))
            reason = scrub(r["reason"]) if r["reason"] else r["reason"]
            if (payload, reason) != (r["payload"], r["reason"]):
                self.conn.execute("UPDATE observations SET payload = ?, reason = ? WHERE id = ?",
                                  (payload, reason, r["id"]))
        for table, key, cols in (("links", "id", ("reason",)),
                                 ("questions", "id", ("question", "resolution"))):
            for r in self.conn.execute(f"SELECT {key}, {', '.join(cols)} FROM {table}").fetchall():
                new = [scrub(r[c]) if r[c] else r[c] for c in cols]
                if new != [r[c] for c in cols]:
                    sets = ", ".join(f"{c} = ?" for c in cols)
                    self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", (*new, r[key]))

    def observations_about(self, belief_ids: Iterable[str]) -> set[int]:
        ids = list(belief_ids)
        if not ids:
            return set()
        rows = self.conn.execute(
            f"SELECT id FROM observations WHERE belief_id IN ({','.join('?' * len(ids))})", ids)
        return {r[0] for r in rows}

    def forget_embeddings(self, texts: Iterable[str]) -> None:
        """Drop cached embeddings of descriptions that mention any of ``texts``."""
        for t in texts:
            self.conn.execute("DELETE FROM embeddings WHERE instr(text, ?) > 0", (t,))

    def compact(self) -> bool:
        """Leave no old copy of overwritten text in the database files, after a purge.

        The full-text index is merged, so entries it was told to forget are dropped,
        the database is rebuilt without free pages, and the write-ahead log is
        emptied. Returns False when another connection holds the log open, so it
        could not be emptied yet; SQLite empties it once that connection closes.
        """
        if self.fts:
            self.conn.execute("INSERT INTO beliefs_fts (beliefs_fts) VALUES ('optimize')")
            self.conn.commit()
        self.conn.execute("VACUUM")
        busy = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return not busy or busy[0] == 0

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()
