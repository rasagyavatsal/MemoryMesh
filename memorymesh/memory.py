"""MemoryMesh public facade: conflict-aware, bitemporal long-term memory."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import logging
import re
import threading
from collections import defaultdict
from collections.abc import Callable

from . import normalize as nm
from . import paths, sensitive
from . import trust as tr
from .embeddings import Embedder, cosine, fuse
from .engine import NEW, Decision, EngineConfig, VersionChange, combined_confidence, decide, source_entry
from .models import (
    LIVE_STATUSES,
    ORIGINS,
    Action,
    Belief,
    LinkKind,
    Observation,
    Status,
    days_between,
    is_day_only,
    now_ts,
    to_ts,
)
from .store import Store

log = logging.getLogger(__name__)
DEFAULT_TRUST, PROFILE_SIZE, REVIEW_AFTER_DAYS, PURGE_BARE_MIN = 0.5, 6, 90, 6
STARTING_TRUST = {"tool": 0.7, "user": 0.7, "inferred": 0.4}
PURGED, VALUE_NORM_RULES, _PLURAL = "[purged]", "2", re.compile(r"[a-z]{2,}[^su]s$")
_STATUS_RANK = {Status.CURRENT: 0, Status.STALE: 1, Status.DISPUTED: 2, Status.HISTORICAL: 3, Status.REJECTED: 4}
_RECALL_STOP = set("what is the of a an does do which on in for run runs use uses who how are s now currently".split())


_contains = lambda b, w: (b.valid_from is None or b.valid_from <= w) and (b.valid_to is None or w < b.valid_to)


def _in_force(live: list[Belief], held: list[Belief], at: str) -> tuple[list[Belief], list[Belief]]:
    if not (scheduled := [r for r in live if r.valid_from and r.valid_from > at]):
        return live, []
    later, starts = {r.row_id for r in scheduled}, {r.valid_from for r in scheduled}
    sup = [dataclasses.replace(r, status=Status.CURRENT) for r in held if r.status == Status.HISTORICAL and r.valid_to in starts and _contains(r, at)]
    return [r for r in live if r.row_id not in later] + sup, scheduled


def _compact(ans: dict) -> dict:
    out = {"subject": nm.split_scope(ans["subject_norm"])[1], "attribute": ans["attribute_norm"], "value": ans["value"],
           "status": ans["status"], "context": ans["beliefs"][0]["context"] if ans["beliefs"] else None, "project": ans["project"]}
    return {**out, "values": ans["values"]} if ans["value"] is None and ans["values"] else out


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class MemoryMesh:
    def __init__(self, path: str = ":memory:", config: EngineConfig | None = None, learn_trust: bool = True,
                 embedder: Embedder | None = None, decider: Callable[[Observation, list[Belief], EngineConfig], Decision] | None = None):
        self.store, self.config, self.decide = Store(path), config or EngineConfig(), decider or decide
        self.embedder, self.learn_trust, self._lock = embedder, learn_trust, threading.RLock()
        if self.store.get_meta("value_norm_rules") != VALUE_NORM_RULES:
            self.store.refresh_value_norms(nm.normalize_value, keep=PURGED)
            self.store.set_meta("value_norm_rules", VALUE_NORM_RULES)
            self.store.commit()

    @contextlib.contextmanager
    def _tx(self):
        with self._lock:
            try:
                yield
                self.store.commit()
            except Exception:
                self.store.rollback()
                raise

    _clock = lambda self, at=None: max(to_ts(at) or now_ts(), self.store.get_meta("clock") or "")
    _open_q = lambda self, s, a, ctx: self.store.one("SELECT * FROM questions WHERE subject_norm=? AND attribute_norm=? AND context=? AND status='open' ORDER BY id DESC", (s, a, ctx))
    _close_q = lambda self, qid, at, res: self.store.exec("UPDATE questions SET status='resolved', resolved_at=?, resolution=? WHERE id=?", (at, res, qid))
    _freshness = lambda self, a: (r["freshness_days"] if (r := self.store.one("SELECT freshness_days FROM attributes WHERE attribute_norm=?", (a,))) else None)
    _insert_obs = lambda self, payload, source, at: self.store.exec("INSERT INTO observations (payload, source, learned_at) VALUES (?,?,?)", (json.dumps(payload), source, at)).lastrowid
    _finish_obs = lambda self, oid, action, reason, bid, affected: self.store.exec("UPDATE observations SET action=?, reason=?, belief_id=?, affected=? WHERE id=?", (action, reason, bid, json.dumps(affected), oid))
    _trust_event = lambda self, *args: self.store.exec("INSERT INTO trust_events (source, at, event, weight, belief_id, observation_id, trust_before, trust_after, reason) VALUES (?,?,?,?,?,?,?,?,?)", args)

    def _set_source(self, name: str, trust: float, desc: str, by: str, at: str) -> None:
        self.store.exec(
            "INSERT INTO sources (name, trust, description, anchor, anchored_by, anchored_at, good, bad) VALUES (?, ?, ?, ?, ?, ?, 0, 0) "
            "ON CONFLICT(name) DO UPDATE SET trust=excluded.trust, anchor=excluded.anchor, anchored_by=excluded.anchored_by, "
            "anchored_at=excluded.anchored_at, good=0, bad=0, description=CASE WHEN excluded.description='' THEN sources.description ELSE excluded.description END",
            (name, trust, desc, trust, by, at))

    def set_trust(self, source: str, trust: float, description: str = "") -> None:
        if not 0.0 <= trust <= 1.0:
            raise ValueError("trust must be in [0, 1]")
        with self._tx():
            T, row = self._clock(), self.store.one("SELECT trust FROM sources WHERE name=?", (source,))
            self._set_source(source, trust, description, "set", T)
            self._trust_event(source, T, "set", 0.0, None, None, row["trust"] if row else None, trust, "set by the user")

    def trust_of(self, source: str, origin: str = "", at: str | None = None) -> float:
        if row := self.store.one("SELECT trust FROM sources WHERE name=?", (source,)):
            return row["trust"]
        val, why = (STARTING_TRUST[origin], f"auto-registered: its first claim was {ORIGINS[origin]}") if origin in STARTING_TRUST else (DEFAULT_TRUST, "auto-registered (default trust)")
        T = at or self._clock()
        self._set_source(source, val, why, "start", T)
        self._trust_event(source, T, "start", 0.0, None, None, None, val, why.replace("auto-registered", "first seen", 1))
        return val

    def _learn(self, source: str, outcome: str, bid: str | None, T: str, oid: int | None, why: str) -> None:
        row = self.store.one("SELECT * FROM sources WHERE name=?", (source,))
        if row is None or not self.learn_trust or (outcome == "confirmed" and bid and self.store.one("SELECT 1 FROM trust_events WHERE source=? AND event=? AND belief_id=? LIMIT 1", (source, outcome, bid))):
            return
        w, fav = tr.OUTCOMES[outcome]
        good, bad = row["good"] + w * fav, row["bad"] + w * (not fav)
        val = tr.learned(row["trust"] if row["anchor"] is None else row["anchor"], tr.prior_weight(row["anchored_by"]), good, bad)
        self.store.exec("UPDATE sources SET trust=?, good=?, bad=? WHERE name=?", (val, good, bad, source))
        self._trust_event(source, T, outcome, w, bid, oid, row["trust"], val, why)

    def add_alias(self, kind: str, alias: str, canonical: str) -> dict:
        if kind not in ("subject", "attribute"):
            raise ValueError("kind must be 'subject' or 'attribute'")
        norm = nm.normalize_subject if kind == "subject" else nm.normalize_attribute
        old, new = norm(alias), norm(canonical)
        with self._tx():
            self.store.exec("INSERT OR REPLACE INTO aliases (kind, alias, canonical) VALUES (?,?,?)", (kind, old, new))
            moved, decisions = self._move_alias_rows(kind, old, new) if old != new else ([], [])
        disputed = [b for b in dict.fromkeys(i for d in decisions for i in d["involved"]) if (r := self.store.active_row(b)) and r.status == Status.DISPUTED]
        return {"moved": moved, "disputed": disputed, "decisions": [{k: v for k, v in d.items() if k != "involved"} for d in decisions]}

    def _move_alias_rows(self, kind: str, old: str, new: str) -> tuple[list[str], list[dict]]:
        rows = (self.store.beliefs("SELECT * FROM beliefs WHERE (subject_norm=? OR subject_norm LIKE ?) AND retired_at IS NULL ORDER BY row_id", (old, "%/" + old))
                if kind == "subject" else self.store.beliefs("SELECT * FROM beliefs WHERE attribute_norm=? AND retired_at IS NULL ORDER BY row_id", (old,)))
        for tbl, col in (("dependencies", f"on_{kind}_norm"), ("questions", f"{kind}_norm")):
            self.store.exec(f"UPDATE {tbl} SET {col}=? WHERE {col}=?", (new, old))
            if kind == "subject":
                self.store.exec(f"UPDATE {tbl} SET {col}=substr({col},1,length({col})-?)||? WHERE {col} LIKE ?", (len(old), new, "%/" + old))
        if not rows:
            return [], []
        T, slots = self._clock(), set()
        for r in rows:
            s, a = (nm.scoped(new, r.project) if kind == "subject" else r.subject_norm), (new if kind == "attribute" else r.attribute_norm)
            self.store.exec("UPDATE beliefs SET retired_at=? WHERE row_id=? AND retired_at IS NULL", (T, r.row_id))
            self.store.insert_row(belief_id=r.belief_id, version=r.version + 1, subject=r.subject, attribute=r.attribute, value=r.value,
                                  subject_norm=s, attribute_norm=a, value_norm=nm.normalize_value(r.value, a) if kind == "attribute" else r.value_norm,
                                  context=r.context, valid_from=r.valid_from, valid_to=r.valid_to, recorded_at=T, status=r.status.value,
                                  confidence=r.confidence, sources=r.sources, reason=f"Moved from '{old}' to '{new}': {kind} alias.", action=Action.RENAME.value, observation_id=None)
            slots.add((s, a))
        moved_set, decisions = {r.belief_id for r in rows}, []
        for s, a in sorted(slots):
            for ctx in sorted({r.context for r in self.store.rows_at(None, s, a) if r.belief_id in moved_set}):
                for _ in range(len(self.store.rows_at(None, s, a)) + 1):
                    slot_rows = self.store.rows_at(None, s, a)
                    cur = [r for r in slot_rows if r.context == ctx and r.status == Status.CURRENT]
                    if len({r.value_norm for r in cur}) < 2:
                        break
                    newest = max(cur, key=lambda r: (r.last_confirmed, r.belief_id in moved_set))
                    oids = [src.get("observation_id") for src in newest.sources if src.get("observation_id") is not None]
                    payloads = [json.loads(x["payload"]) for x in self.store.exec(f"SELECT payload FROM observations WHERE id IN ({','.join('?' * len(oids))})", oids)] if oids else []
                    obs = Observation(subject=s, attribute=a, value=newest.value, source=", ".join(dict.fromkeys(x["source"] for x in newest.sources)) or "merge",
                                      learned_at=newest.last_confirmed, valid_from=newest.valid_from, valid_to=newest.valid_to, context=newest.context,
                                      subject_norm=s, attribute_norm=a, value_norm=newest.value_norm, trust=newest.confidence,
                                      valid_from_explicit=any(p.get("valid_from") for p in payloads), kind=([p["kind"] for p in payloads if p.get("kind")] or [""])[-1],
                                      multi_valued=self.store.is_multi_valued(a), freshness_days=self._freshness(a))
                    cands = [r for r in slot_rows if r.belief_id != newest.belief_id]
                    d = self.decide(obs, cands, self.config)
                    d.reason = f"Merged under {s}.{a}: {d.reason}"
                    res = self._apply(obs, d, cands, merged=newest, at=T)
                    decisions.append({**{k: res[k] for k in ("action", "reason", "belief_id", "question_id")}, "involved": [newest.belief_id] + res["affected"]})
        self.store.set_meta("clock", T)
        return [r.belief_id for r in rows], decisions

    def set_multi_valued(self, attribute: str, multi_valued: bool = True, at: str | None = None) -> dict:
        a = nm.normalize_attribute(attribute, self.store.aliases("attribute"))
        with self._tx():
            self.store.exec("INSERT INTO attributes (attribute_norm, multi_valued) VALUES (?,?) ON CONFLICT(attribute_norm) DO UPDATE SET multi_valued=excluded.multi_valued", (a, int(multi_valued)))
            settled, closed = [], []
            if multi_valued:
                T, rows = self._clock(at), self.store.rows_at(None, attribute_norm=a)
                for r in rows:
                    if r.status == Status.DISPUTED:
                        self._write_version(VersionChange(r.belief_id, f"'{r.attribute}' holds several values at once.", status=Status.CURRENT), T, None, Action.RESOLVE.value, None)
                        settled.append(r.belief_id)
                for s_norm, ctx in sorted({(r.subject_norm, r.context) for r in rows}):
                    if q := self._open_q(s_norm, a, ctx):
                        self._close_q(q["id"], T, "attribute holds several values")
                        closed.append(q["id"])
                if settled:
                    self.store.set_meta("clock", T)
        return {"attribute": a, "multi_valued": multi_valued, "settled": settled, "closed_questions": closed}

    def set_freshness(self, attribute: str, days: float | None) -> dict:
        if days is not None and not (0 < float(days) < float("inf")):
            raise ValueError("days must be a positive number of days, or None for the default")
        a, val = nm.normalize_attribute(attribute, self.store.aliases("attribute")), (None if days is None else float(days))
        with self._tx():
            self.store.exec("INSERT INTO attributes (attribute_norm, freshness_days) VALUES (?,?) ON CONFLICT(attribute_norm) DO UPDATE SET freshness_days=excluded.freshness_days", (a, val))
        return {"attribute": a, "freshness_days": self.config.freshness_days if val is None else val, "default": val is None}

    @_locked
    def freshness_windows(self) -> dict:
        return {"default": self.config.freshness_days, "attributes": {r["attribute_norm"]: r["freshness_days"] for r in self.store.exec("SELECT attribute_norm, freshness_days FROM attributes WHERE freshness_days IS NOT NULL ORDER BY attribute_norm")}}

    def _norm_slot(self, subject: str, attribute: str | None, project: str = "") -> tuple[str, str | None]:
        return (nm.scoped(nm.normalize_subject(subject, self.store.aliases("subject")), nm.normalize_project(project)),
                nm.normalize_attribute(attribute, self.store.aliases("attribute")) if attribute else None)

    _has_slot = lambda self, s, a: (self.store.one("SELECT row_id FROM beliefs WHERE subject_norm=? LIMIT 1", (s,)) is not None if a is None else bool(self.store.rows_for_slot_all_versions(s, a)))

    def _resolve(self, subject: str, attribute: str | None, project: str | None) -> tuple[str, str | None, str]:
        g, a = self._norm_slot(subject, attribute)
        if p := nm.normalize_project(project):
            return (s if self._has_slot(s := nm.scoped(g, p), a) else g), a, ""
        if self._has_slot(g, a):
            return g, a, ""
        found = [x for x in self.store.subjects() if nm.split_scope(x)[1] == g and x != g and self._has_slot(x, a)]
        return (found[0], a, "") if len(found) == 1 else (g, a, f"'{subject}' is known in several projects ({', '.join(nm.split_scope(x)[0] for x in found)}); pass a project." if found else "")

    projects = lambda self: sorted({nm.split_scope(s)[0] for s in self.store.subjects()} - {""})
    ingest_many = lambda self, items: [self.ingest(i) for i in items]
    retract = lambda self, subject, attribute, value, source, learned_at=None, context="": self.ingest({"subject": subject, "attribute": attribute, "value": value, "source": source, "learned_at": learned_at, "context": context, "op": "retract"})

    def ingest(self, item: dict | Observation) -> dict:
        with self._tx():
            return self._ingest(Observation.from_dict(item) if isinstance(item, dict) else item)

    def _ingest(self, obs: Observation) -> dict:
        learned_at = to_ts(obs.learned_at) or now_ts()
        if (clock := self.store.get_meta("clock")) and learned_at < clock:
            raise ValueError(f"observations must arrive in time order: learned_at {learned_at} < clock {clock}")
        if obs.op not in ("assert", "retract"):
            raise ValueError("op must be 'assert' or 'retract'")
        if obs.op == "assert" and (obs.value is None or str(obs.value).strip() == ""):
            raise ValueError("an assert needs a value")
        obs.kind, obs.origin = ("" if obs.kind in (None, "unknown") else obs.kind), ("" if obs.origin in (None, "unknown") else obs.origin)
        if obs.kind not in ("", "change", "correction"):
            raise ValueError("kind must be 'change', 'correction' or 'unknown'")
        if obs.origin and obs.origin not in ORIGINS:
            raise ValueError(f"origin must be one of {', '.join(map(repr, ORIGINS))} or 'unknown'")
        sensitive.check(obs.value, obs.attribute, obs.quote, obs.derived_from)
        obs.origin, obs.learned_at, obs.project = obs.origin or ("tool" if obs.from_file else ""), learned_at, nm.normalize_project(obs.project)
        obs.subject_norm, obs.attribute_norm = self._norm_slot(obs.subject, obs.attribute, obs.project)
        obs.context, obs.value_norm = nm.normalize_context(obs.context), (nm.normalize_value(obs.value, obs.attribute_norm) if obs.value is not None else "")
        obs.valid_from_explicit, obs.valid_from_day_only = bool(obs.valid_from), bool(obs.valid_from) and is_day_only(obs.valid_from)
        obs.valid_to, obs.valid_from = to_ts(obs.valid_to), to_ts(obs.valid_from) or (None if obs.valid_to else learned_at)
        obs.trust, asked_multi = self.trust_of(obs.source, obs.origin, learned_at), obs.multi_valued and obs.op == "assert"
        if asked_multi and not self.store.one("SELECT 1 FROM attributes WHERE attribute_norm=? AND (multi_valued=1 OR freshness_days IS NULL) UNION ALL SELECT 1 FROM beliefs WHERE attribute_norm=? LIMIT 1", (obs.attribute_norm, obs.attribute_norm)):
            self.store.exec("INSERT INTO attributes (attribute_norm, multi_valued) VALUES (?, 1) ON CONFLICT(attribute_norm) DO UPDATE SET multi_valued=1", (obs.attribute_norm,))
        obs.multi_valued, obs.freshness_days = self.store.is_multi_valued(obs.attribute_norm), self._freshness(obs.attribute_norm)
        if obs.from_file:
            obs.from_file = paths.resolve(obs.from_file)
            obs.file_sha256 = paths.fingerprint(obs.from_file) or ""
            if not obs.file_sha256:
                raise ValueError(f"from_file: can't read {obs.from_file}")
        payload = {k: v for k, v in {
            **{k: getattr(obs, k) for k in ("subject", "attribute", "value", "context", "project", "source", "learned_at", "valid_to", "certainty", "op", "quote", "kind", "derived_from", "origin", "from_file", "file_sha256")},
            "valid_from": obs.valid_from if obs.valid_from_explicit else None, "multi_valued": asked_multi or None,
            "depends_on": [{k: v for k, v in vars(d).items() if v is not None} for d in obs.depends_on],
        }.items() if v not in (None, "", [])}
        obs.observation_id = self._insert_obs(payload, obs.source, learned_at)
        candidates = self.store.rows_at(None, obs.subject_norm, obs.attribute_norm)
        sim_a, sim_s = self._similar_names(obs) if obs.op == "assert" and not candidates else ([], [])
        res = self._apply(obs, self.decide(obs, candidates, self.config), candidates)
        for key, val in (("similar_attributes", sim_a), ("similar_subjects", sim_s), ("note", f"'{obs.attribute}' already holds one value; call set_multi_valued if the user confirms." if asked_multi and not obs.multi_valued else "")):
            if val:
                res[key] = val
        self.store.set_meta("clock", learned_at)
        return res

    def _similar_names(self, obs: Observation) -> tuple[list[dict], list[dict]]:
        project, subject = nm.split_scope(obs.subject_norm)
        own = self.store.rows_at(None, obs.subject_norm)
        here: dict[str, list[str]] = defaultdict(list)
        for r in own:
            if r.status in LIVE_STATUSES and r.value not in here[r.attribute_norm]:
                here[r.attribute_norm].append(r.value)
        attrs = [{"attribute": a, "values": here[a]} for a in nm.similar_attributes(obs.attribute_norm, obs.value, here)]
        if len(attrs) < 3 and not self.store.live_values(project, attribute_norm=obs.attribute_norm, other_than=obs.subject_norm, limit=1):
            names = set(self.store.names("attribute_norm")) - {s["attribute"] for s in attrs}
            others, users = defaultdict(list), defaultdict(list)
            for a in nm.similar_attributes(obs.attribute_norm, obs.value, names, limit=len(names)):
                for r in self.store.live_values(project, attribute_norm=a, other_than=obs.subject_norm):
                    if r["value"] not in others[a]:
                        others[a].append(r["value"])
                    if (n := nm.split_scope(r["subject_norm"])[1]) not in users[a]:
                        users[a].append(n)
            attrs += [{"attribute": a, "values": others[a][:3], "subjects": users[a][:3]} for a in nm.similar_attributes(obs.attribute_norm, obs.value, set(others), limit=3 - len(attrs), elsewhere=others)]
        found: list[dict] = []
        if not own:
            projs: dict[str, list[str]] = defaultdict(list)
            for s_norm in self.store.names("subject_norm"):
                p, name = nm.split_scope(s_norm)
                if p in (project, "") and name != subject:
                    projs[name].append(p)
            matched = 0
            for name in nm.similar_subjects(subject, projs, limit=len(projs)):
                held = []
                for p in sorted(projs[name], key=lambda p: p != project):
                    facts: dict[str, list[str]] = {}
                    for r in self.store.live_values(project, subject_norm=nm.scoped(name, p)):
                        if r["value"] not in (vs := facts.setdefault(r["attribute_norm"], [])):
                            vs.append(r["value"])
                    if facts:
                        held.append({"subject": name, "project": p, "attributes": dict(list(facts.items())[:5])})
                found += held
                if (matched := matched + bool(held)) == 3:
                    break
        return attrs, found[:3]

    def _apply(self, obs: Observation, d: Decision, candidates: list[Belief], merged: Belief | None = None, at: str | None = None) -> dict:
        T, oid, src, before, new_id = at or obs.learned_at, obs.observation_id, merged.sources if merged else source_entry(obs), {c.belief_id: c for c in candidates}, None
        if d.new_belief and merged:
            new_id, nb = merged.belief_id, d.new_belief
            self._write_version(VersionChange(new_id, d.reason, status=nb.status, valid_from=nb.valid_from, valid_to=nb.valid_to, clear_valid_to=nb.valid_to is None), T, oid, d.action.value, None)
        elif merged and d.target and d.target != merged.belief_id:
            if row := self.store.active_row(merged.belief_id):
                self.store.exec("UPDATE beliefs SET retired_at=? WHERE row_id=? AND retired_at IS NULL", (T, row.row_id))
            d.links.append((LinkKind.SUPERSEDES, d.target, merged.belief_id, "same fact under another name"))
        elif d.new_belief:
            n = int(self.store.get_meta("belief_seq") or 0) + 1
            self.store.set_meta("belief_seq", str(n))
            new_id = f"b{n}"
            self.store.insert_row(belief_id=new_id, version=1, subject=obs.subject, attribute=obs.attribute, value=obs.value, subject_norm=obs.subject_norm,
                                  attribute_norm=obs.attribute_norm, value_norm=obs.value_norm, context=obs.context, valid_from=d.new_belief.valid_from,
                                  valid_to=d.new_belief.valid_to, recorded_at=T, status=d.new_belief.status.value, confidence=obs.confidence, sources=[src],
                                  reason=d.reason, action=d.action.value, observation_id=oid)
        for ch in d.changes:
            self._write_version(ch, T, oid, d.action.value, src)
        for kind, frm, to, why in d.links:
            fi, ti = (new_id if frm == NEW else frm), (new_id if to == NEW else to)
            fv, tv = (before[fi].version + 1, before[fi].version) if kind == LinkKind.REFINES and fi in before else (None, None)
            self.store.exec("INSERT INTO links (kind, from_belief, from_version, to_belief, to_version, created_at, observation_id, reason) VALUES (?,?,?,?,?,?,?,?)", (kind.value, fi, fv, ti, tv, T, oid, why))
        if (home := new_id or (d.target if d.action in (Action.REINFORCE, Action.MODIFY, Action.RESOLVE) else None)) and obs.depends_on:
            proj = nm.split_scope(obs.subject_norm)[0]
            for dep in obs.depends_on:
                g, da = self._norm_slot(dep.subject, dep.attribute, dep.project or "")
                ds = g if dep.project is not None else (s if proj and self._has_slot(s := nm.scoped(g, proj), da) else g)
                self.store.exec("INSERT OR IGNORE INTO dependencies (dependent_belief, on_subject_norm, on_attribute_norm, on_context, on_subject, on_attribute, created_at) VALUES (?,?,?,?,?,?,?)",
                                (home, ds, da, nm.normalize_context(dep.context), dep.subject, dep.attribute, T))
        question, slot = None, (obs.subject_norm, obs.attribute_norm, obs.context)
        if d.open_question:
            ids = [new_id] + [to for kind, _, to, _ in d.links if kind == LinkKind.CONTRADICTS and to != NEW]
            if ex := self._open_q(*slot):
                self.store.exec("UPDATE questions SET belief_ids=?, question=? WHERE id=?", (json.dumps(list(dict.fromkeys(json.loads(ex["belief_ids"]) + ids))), d.open_question, ex["id"]))
                question = ex["id"]
            else:
                question = self.store.exec("INSERT INTO questions (subject_norm, attribute_norm, context, belief_ids, question, status, created_at) VALUES (?,?,?,?,?,'open',?)", (*slot, json.dumps(ids), d.open_question, T)).lastrowid
        if d.restate_question and (q := self._open_q(*slot)):
            self.store.exec("UPDATE questions SET belief_ids=?, question=? WHERE id=?", (json.dumps(d.restate_question[0]), d.restate_question[1], q["id"]))
            question = q["id"]
        if d.close_question and (q := self._open_q(*slot)):
            self._close_q(q["id"], T, d.close_question)
            question = q["id"]
        old = before.get(d.target) if d.target else None
        stale = (self._cascade(*slot, T, oid, f"{obs.subject}.{obs.attribute}: {d.action.value}" + (f" '{old.value}' -> '{obs.value}'" if old and old.value != obs.value else ""),
                               set(filter(None, [new_id, d.target]))) if d.slot_changed else [])
        if merged is None:
            for source, outcome, bid, why in tr.outcomes(obs, d, before, new_id):
                self._learn(source, outcome, bid, T, oid, why)
        affected, bid = list(dict.fromkeys([c.belief_id for c in d.changes] + stale)), (new_id or d.target)
        if oid is not None:
            self._finish_obs(oid, d.action.value, d.reason, bid, affected)
        row = self.store.active_row(bid) if bid else None
        return {"observation_id": oid, "action": d.action.value, "reason": d.reason, "belief_id": bid, "belief": row.to_dict() if row else None, "affected": affected, "stale": stale, "question_id": question}

    def _write_version(self, ch: VersionChange, T: str, oid: int | None, action: str, src: dict | list[dict] | None) -> Belief | None:
        if (old := self.store.active_row(ch.belief_id)) is None:
            return None
        srcs = old.sources + ((src if isinstance(src, list) else [src]) if ch.add_source and src else [])
        srcs = [s for s in srcs if s.get("source") != ch.drop_source] if ch.drop_source else srcs
        self.store.exec("UPDATE beliefs SET retired_at=? WHERE row_id=? AND retired_at IS NULL", (T, old.row_id))
        self.store.insert_row(belief_id=old.belief_id, version=old.version + 1, subject=old.subject, attribute=old.attribute,
                              value=ch.value if ch.value is not None else old.value, subject_norm=old.subject_norm, attribute_norm=old.attribute_norm,
                              value_norm=ch.value_norm if ch.value_norm is not None else old.value_norm, context=old.context, valid_from=ch.valid_from or old.valid_from,
                              valid_to=None if ch.clear_valid_to else (ch.valid_to or old.valid_to), recorded_at=T, status=(ch.status or old.status).value,
                              confidence=combined_confidence(srcs) if ch.add_source or ch.drop_source else old.confidence, sources=srcs, reason=ch.reason, action=action, observation_id=oid)
        return old

    def _cascade(self, s: str, a: str, ctx: str, T: str, oid: int | None, cause: str, visited: set) -> list[str]:
        out: list[str] = []
        for dep_id in self.store.dependents_of(s, a, ctx):
            if dep_id not in visited:
                visited.add(dep_id)
                if (row := self.store.active_row(dep_id)) and row.status == Status.CURRENT:
                    self._write_version(VersionChange(dep_id, f"Stale: depends on {s}.{a}{'@' + ctx if ctx else ''}, which changed ({cause}). Needs re-confirmation.", status=Status.STALE), T, oid, "stale", None)
                    out += [dep_id, *self._cascade(row.subject_norm, row.attribute_norm, row.context, T, oid, f"{row.subject}.{row.attribute} became stale", visited)]
        return out

    def check_files(self, project: str | None = None) -> list[dict]:
        p = nm.normalize_project(project) if project is not None else None
        with self._tx():
            hashes, changed = {}, []
            for r in self.store.rows_at(None):
                if r.status == Status.CURRENT and (p is None or r.project in (p, "")):
                    if path := next((k for k, rec in paths.latest_reads(r.sources).items() if hashes.setdefault(k, paths.fingerprint(k)) != rec), None):
                        changed.append((r, path))
            if not changed:
                return []
            T, out = self._clock(), []
            for r, path in changed:
                if (row := self.store.active_row(r.belief_id)) and row.status == Status.CURRENT:
                    reason = f"Stale: it was read from {path}, which {'has changed' if hashes[path] else 'can no longer be read'} since. Needs re-confirmation."
                    self._write_version(VersionChange(r.belief_id, reason, status=Status.STALE), T, None, "stale", None)
                    stale = self._cascade(r.subject_norm, r.attribute_norm, r.context, T, None, f"{r.subject}.{r.attribute} became stale", {r.belief_id})
                    out.append({"belief_id": r.belief_id, "subject": r.subject, "attribute": r.attribute, "context": r.context, "project": r.project, "value": r.value, "file": path, "reason": reason, "stale": stale})
            if out:
                self.store.set_meta("clock", T)
            return out

    def purge(self, subject: str, attribute: str, value: str | None = None, context: str | None = None,
              project: str | None = None, dry_run: bool = False, at: str | None = None) -> dict:
        with self._lock:
            s, a, note = self._resolve(subject, attribute, project)
            if note:
                raise ValueError(note)
            rows = self.store.rows_for_slot_all_versions(s, a)
            if context is not None:
                rows = [r for r in rows if r.context == nm.normalize_context(context)]
            if value is not None:
                vn = nm.normalize_value(value, a)
                rows = [r for r in rows if r.value == value or r.value_norm == vn]
            versions = [v for b in dict.fromkeys(r.belief_id for r in rows) for vs in [self.store.versions(b)] if any(x.value != PURGED for x in vs) for v in vs]
            ids, (proj, bare) = list(dict.fromkeys(v.belief_id for v in versions)), nm.split_scope(s)
            if not versions:
                raise ValueError(f"Nothing to purge: no value of {bare}.{a}{f' in project {proj!r}' if proj else ''}{f' holding {sensitive.mask(value)!r}' if value else ''}{f' in context {context!r}' if context else ''}.")
            latest = {v.belief_id: v for v in versions}
            res = {"subject": bare, "attribute": a, "project": proj, "versions": len(versions), "dry_run": dry_run,
                   "beliefs": [{"belief_id": b, "context": latest[b].context, "status": latest[b].status.value, "versions": sum(v.belief_id == b for v in versions), "value": sensitive.mask(latest[b].value)} for b in ids]}
            if dry_run:
                return res
            with self._tx():
                T, purged = self._clock(at), set(ids)
                values = {v.value for v in versions} - {PURGED}
                texts = sorted(values | ({x["quote"] for v in versions for x in v.sources if x.get("quote")} - {PURGED}), key=len, reverse=True)
                obs_about = {r[0] for r in self.store.exec(f"SELECT id FROM observations WHERE belief_id IN ({','.join('?' * len(ids))})", ids)}
                told = ({v.observation_id for v in versions} | {x.get("observation_id") for v in versions for x in v.sources} | obs_about) - {None}
                live = [r for b in ids if (r := self.store.active_row(b)) and r.status in LIVE_STATUSES]

                def scrub(text: str) -> str:
                    for t in texts:
                        text = text.replace(f"'{t}'", f"'{PURGED}'")
                        if len(t) >= PURGE_BARE_MIN:
                            text = text.replace(t, PURGED)
                    return text

                oid = self._insert_obs({"purge": {"subject": bare, "attribute": a, "project": proj, "contexts": sorted({v.context for v in versions if v.subject_norm == s}), "beliefs": ids}}, "user", T)
                self.store.purge_text(versions, PURGED, scrub, told)
                for t in values:
                    self.store.exec("DELETE FROM embeddings WHERE instr(text, ?) > 0", (t,))
                for r in live:
                    self._write_version(VersionChange(r.belief_id, "Purged on request.", status=Status.REJECTED), T, oid, Action.PURGE.value, None)
                settled = []
                for q in self.store.list_questions("open"):
                    if purged & set(q["belief_ids"]):
                        rest = [b for b in q["belief_ids"] if b not in purged and (r := self.store.active_row(b)) and r.status in LIVE_STATUSES]
                        if len(rest) >= 2:
                            self.store.exec("UPDATE questions SET belief_ids=? WHERE id=?", (json.dumps(rest), q["id"]))
                        else:
                            self._close_q(q["id"], T, "the other option was purged")
                            for b in rest:
                                if self.store.active_row(b).status == Status.DISPUTED:
                                    self._write_version(VersionChange(b, "Competing value was purged.", status=Status.CURRENT), T, oid, Action.RESOLVE.value, None)
                                    settled.append(b)
                stale = [d for r in live if r.status == Status.CURRENT for d in self._cascade(r.subject_norm, r.attribute_norm, r.context, T, oid, f"{r.subject}.{r.attribute} was purged", set(purged))]
                self._finish_obs(oid, Action.PURGE.value, f"Purged {len(ids)} belief(s) of {bare}.{a} ({len(versions)} versions).", None, list(dict.fromkeys(ids + settled + stale)))
                self.store.set_meta("clock", T)
                res.update(observation_id=oid, purged_at=T, settled=settled, stale=stale)
            res["compacted"] = self.store.compact()
            if not res["compacted"]:
                res["note"] = "Another program has the memory open, so the WAL may still hold old text until it closes."
            return res

    @_locked
    def questions(self, status: str | None = None, project: str | None = None) -> list[dict]:
        out = [{**q, "project": nm.split_scope(q["subject_norm"])[0], "subject": nm.split_scope(q["subject_norm"])[1],
                "options": [r.to_dict() for b in q["belief_ids"] if (r := self.store.active_row(b))]} for q in self.store.list_questions(status)]
        if project is None:
            return out
        p = nm.normalize_project(project)
        return sorted((q for q in out if q["project"] in (p, "")), key=lambda q: q["project"] != p)

    @_locked
    def attention(self, project: str | None = None) -> dict:
        p = nm.normalize_project(project) if project is not None else None
        stale = sorted(({"subject": r.subject, "attribute": r.attribute, "value": r.value, "context": r.context, "project": r.project, "reason": r.reason}
                        for r in self.store.rows_at(None) if r.status == Status.STALE and (p is None or r.project in (p, ""))), key=lambda x: x["project"] != p)
        return {"project": p, "questions": self.questions("open", project), "stale": stale}

    @_locked
    def review(self, project: str | None = None, unconfirmed_days: float = REVIEW_AFTER_DAYS) -> dict:
        p = nm.normalize_project(project) if project is not None else None
        rows = [r for r in self.store.rows_at(None) if p is None or r.project in (p, "")]
        declined, questions, now, hashes = set(json.loads(self.store.get_meta("review_declined") or "[]")), sorted(self.questions("open", project), key=lambda q: (q["created_at"], q["id"])), self._clock(), {}
        unchanged = lambda r: bool(reads := paths.latest_reads(r.sources)) and all(hashes.setdefault(k, paths.fingerprint(k)) == h for k, h in reads.items())
        fact = lambda r: {"belief_id": r.belief_id, "subject": nm.split_scope(r.subject_norm)[1], "attribute": r.attribute_norm, "value": r.value, "context": r.context,
                          "project": r.project, "reason": r.reason, "last_confirmed": r.last_confirmed,
                          "sources": [{"source": s, "origin": o} for s, o in dict.fromkeys((x["source"], x.get("origin", "")) for x in r.sources)], "files": list(paths.latest_reads(r.sources))}
        stale = sorted((fact(r) for r in rows if r.status == Status.STALE), key=lambda f: f["last_confirmed"])
        old = sorted((fact(r) for r in rows if r.status == Status.CURRENT and days_between(r.last_confirmed, now) > unconfirmed_days and not unchanged(r)), key=lambda f: f["last_confirmed"])
        trust = [{"key": k, **s} for s in self.sources() if s.get("drifted") and (k := f"trust:{s['name']}:{s['trust']:.1f}") not in declined]
        mv: dict[str, dict] = {}
        for q in questions:
            a = q["attribute_norm"]
            if not self.store.is_multi_valued(a) and f"multi_valued:{a}" not in declined and _PLURAL.search(a.rsplit("_", 1)[-1]):
                mv.setdefault(a, {"key": f"multi_valued:{a}", "attribute": a, "questions": []})["questions"].append({"id": q["id"], "subject": q["subject"], "project": q["project"], "values": [o["value"] for o in q["options"]]})
        return {"project": p, "subject_aliases": self._subject_alias_suggestions(rows, declined), "aliases": self._alias_suggestions(rows, declined),
                "multi_valued": list(mv.values()), "questions": questions, "stale": stale, "unconfirmed": old, "trust": trust, "unconfirmed_days": unconfirmed_days}

    def decline_review(self, key: str) -> None:
        with self._tx():
            if key not in (declined := json.loads(self.store.get_meta("review_declined") or "[]")):
                self.store.set_meta("review_declined", json.dumps(declined + [key]))

    @staticmethod
    def _first_told(rows: list[Belief], key) -> dict:
        first: dict = {}
        for r in rows:
            told, k = min((x["learned_at"] for x in r.sources if x.get("learned_at")), default=r.recorded_at), key(r)
            first[k] = min(first.get(k, told), told)
        return first

    def _alias_suggestions(self, rows: list[Belief], declined: set[str]) -> list[dict]:
        live: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        first, values = self._first_told(rows, lambda r: r.attribute_norm), defaultdict(list)
        for r in rows:
            if r.status in LIVE_STATUSES and r.value not in live[r.subject_norm][r.attribute_norm]:
                live[r.subject_norm][r.attribute_norm].append(r.value)
        together = {(a, b) for attrs in live.values() for a in attrs for b in attrs}
        for attrs in live.values():
            for a, vs in attrs.items():
                values[a] += [v for v in vs if v not in values[a]]
        order = lambda pair: tuple(sorted(pair, key=lambda x: (first[x], x)))
        pairs = ({order((a, b)) for attrs in live.values() for a, vs in attrs.items() for v in vs for b in nm.similar_attributes(a, v, attrs)}
                 | {order((a, b)) for a, vs in values.items() for v in vs for b in nm.similar_attributes(a, v, {k for k in values if (a, k) not in together}, elsewhere=values)})
        return [{"key": f"alias:{al}:{ca}", "alias": al, "canonical": ca,
                 "subjects": [{"subject": nm.split_scope(s)[1], "project": nm.split_scope(s)[0], "alias_values": attrs.get(al, []), "canonical_values": attrs.get(ca, [])} for s, attrs in sorted(live.items()) if al in attrs or ca in attrs]}
                for ca, al in sorted(pairs, key=lambda x: (first[x[1]], x)) if f"alias:{al}:{ca}" not in declined and f"alias:{ca}:{al}" not in declined]

    def _subject_alias_suggestions(self, rows: list[Belief], declined: set[str]) -> list[dict]:
        first, live, found = self._first_told(rows, lambda r: nm.split_scope(r.subject_norm)[1]), defaultdict(lambda: defaultdict(dict)), defaultdict(set)
        for r in rows:
            if r.status in LIVE_STATUSES:
                p, name = nm.split_scope(r.subject_norm)
                if r.value not in (vals := live[p][name].setdefault(r.attribute_norm, [])):
                    vals.append(r.value)
        for proj, names in live.items():
            reach = set(names) | set(live.get("", {}))
            for name in names:
                for other in nm.similar_subjects(name, reach):
                    ca, al = sorted((name, other), key=lambda x: (first[x], x))
                    found[(al, ca)] |= {(proj, name)} | {(p, other) for p in (proj, "") if other in live.get(p, {})}
        return [{"key": f"subject_alias:{al}:{ca}", "alias": al, "canonical": ca,
                 "subjects": [{"subject": n, "project": p, "attributes": dict(list(live[p][n].items())[:5])} for p, n in sorted(places, key=lambda x: (x[1] != al, x[0], x[1]))]}
                for (al, ca), places in sorted(found.items(), key=lambda x: (first[x[0][0]], x[0])) if f"subject_alias:{al}:{ca}" not in declined and f"subject_alias:{ca}:{al}" not in declined]

    def resolve_question(self, qid: int, belief_id: str, mode: str = "correct", at: str | None = None, note: str = "") -> dict:
        if mode not in ("correct", "changed"):
            raise ValueError("mode must be 'correct' or 'changed'")
        with self._tx():
            q = self.store.one("SELECT * FROM questions WHERE id=?", (qid,))
            if q is None or q["status"] != "open":
                raise ValueError(f"question {qid} is not open")
            ids = json.loads(q["belief_ids"])
            if belief_id not in ids:
                raise ValueError(f"{belief_id} is not an option of question {qid}")
            T = self._clock(at)
            oid, winner = self._insert_obs({"resolve_question": qid, "chosen": belief_id, "mode": mode, "note": note}, "user", T), self.store.active_row(belief_id)
            self._write_version(VersionChange(belief_id, f"Chosen by user when resolving question #{qid}. {note}".strip(), status=Status.HISTORICAL if winner.status == Status.HISTORICAL else Status.CURRENT), T, oid, "resolve", None)
            losers = []
            for other in ids:
                if other != belief_id and (row := self.store.active_row(other)) and row.status != Status.REJECTED:
                    ch = (VersionChange(other, f"User resolution #{qid}: was true before '{winner.value}'.", status=Status.HISTORICAL, valid_to=winner.valid_from)
                          if mode == "changed" else VersionChange(other, f"User resolution #{qid}: '{winner.value}' is correct.", status=Status.REJECTED))
                    self._write_version(ch, T, oid, "resolve", None)
                    losers.append(row)
            for s in tr.own_claims(winner.sources):
                self._learn(s, "answer_won", belief_id, T, oid, f"the user chose its {winner.subject}.{winner.attribute} claim ({belief_id}) in question #{qid}")
            for row in (losers if mode == "correct" else ()):
                for s in tr.own_claims(row.sources):
                    self._learn(s, "answer_lost", row.belief_id, T, oid, f"the user turned down its {row.subject}.{row.attribute} claim ({row.belief_id}) in question #{qid}")
            self._close_q(qid, T, f"user chose {belief_id} ({mode})")
            reason = f"Question #{qid} resolved by user: '{winner.value}' ({mode})."
            self._finish_obs(oid, Action.RESOLVE.value, reason, belief_id, [r.belief_id for r in losers])
            self.store.set_meta("clock", T)
            return {"question_id": qid, "action": "resolve", "reason": reason, "belief": self.store.active_row(belief_id).to_dict()}

    def _pick_context(self, rows: list[Belief], context: str | None) -> tuple[list[Belief], str, list[Belief]]:
        if context is not None:
            ctx = nm.normalize_context(context)
            exact, others = [r for r in rows if r.context == ctx], [r for r in rows if r.context != ctx]
            if exact or not ctx:
                return exact, "", others
            return (glob, f"No value specific to '{ctx}'; using the global value.", others) if (glob := [r for r in rows if r.context == ""]) else ([], f"No value for context '{ctx}'.", others)
        glob, others = [r for r in rows if r.context == ""], [r for r in rows if r.context != ""]
        return (glob, "", others) if glob else ((rows, "", []) if len({r.context for r in rows}) == 1 else ([], "", rows))

    def _answer(self, subject: str, attribute: str, rows: list[Belief], context: str | None, mode: str, s_norm: str, a_norm: str, extra: dict | None = None, scheduled: list[Belief] | None = None, note: str = "") -> dict:
        chosen, ctx_note, others = self._pick_context(rows, context)
        note, upcoming = " ".join(x for x in (note, ctx_note) if x), sorted(self._pick_context(scheduled or [], context)[0], key=lambda b: b.valid_from)
        if upcoming:
            note = f"{note} Scheduled to change {'; '.join(f'''to '{b.value}' on {b.valid_from[:10]} ({', '.join(x['source'] for x in b.sources)})''' for b in upcoming)}.".strip()
        ans = {"subject": subject, "attribute": attribute, "project": nm.split_scope(s_norm)[0], "subject_norm": s_norm, "attribute_norm": a_norm, "context": context, "mode": mode, "note": note, **(extra or {}),
               "scheduled": [{"belief_id": b.belief_id, "value": b.value, "valid_from": b.valid_from, "confidence": b.confidence, "sources": [x["source"] for x in b.sources]} for b in upcoming]}
        if not chosen and others:
            return {**ans, "status": "context_dependent", "value": None, "values": sorted({r.value for r in others}), "note": note or "The value depends on context; specify one.", "beliefs": [], "alternatives": [r.to_dict() for r in others], "question": None}
        chosen.sort(key=lambda b: (_STATUS_RANK[b.status], -b.confidence))
        values, multi = list(dict.fromkeys(b.value for b in chosen)), self.store.is_multi_valued(a_norm)
        status = "none" if not chosen else ("disputed" if any(b.status == Status.DISPUTED for b in chosen) or (len({b.value_norm for b in chosen}) > 1 and not multi) else chosen[0].status.value)
        q_row = self._open_q(s_norm, a_norm, chosen[0].context) if status == "disputed" and mode == "current" else None
        ans.update(status=status, multi_valued=multi, value=None if status in ("none", "disputed") else (", ".join(values) if multi else chosen[0].value),
                   values=values, confidence=chosen[0].confidence if chosen else None, beliefs=[b.to_dict() for b in chosen],
                   alternatives=[r.to_dict() for r in others if r.status in LIVE_STATUSES], question={"id": q_row["id"], "question": q_row["question"]} if q_row else None)
        if status == "stale":
            ans["note"] = f"{note} A dependency changed; re-confirm before relying on this.".strip()
        return ans

    @_locked
    def current(self, subject: str, attribute: str, context: str | None = None, project: str | None = None) -> dict:
        s, a, note = self._resolve(subject, attribute, project)
        return self._current_at(s, a, subject, attribute, context, note)

    def _current_at(self, s: str, a: str, subject: str, attribute: str, context: str | None, note: str = "", history: bool = True) -> dict:
        held = self.store.rows_at(None, s, a)
        rows, scheduled = _in_force([r for r in held if r.status in LIVE_STATUSES], held, self._clock())
        ans = self._answer(subject, attribute, rows, context, "current", s, a, scheduled=scheduled, note=note)
        if history:
            latest = {r.belief_id: r for r in self.store.rows_for_slot_all_versions(s, a)}
            ans["history"] = [{"belief_id": b.belief_id, "value": b.value, "context": b.context, "status": b.status.value, "valid_from": b.valid_from, "valid_to": b.valid_to, "confidence": b.confidence, "sources": [x["source"] for x in b.sources], "reason": b.reason} for b in latest.values()]
        return ans

    @_locked
    def as_of(self, subject: str, attribute: str, when: str, context: str | None = None, project: str | None = None) -> dict:
        s, a, note = self._resolve(subject, attribute, project)
        w = to_ts(when)
        return self._answer(subject, attribute, [r for r in self.store.rows_at(None, s, a) if r.status != Status.REJECTED and _contains(r, w)], context, "as_of", s, a, {"as_of": w}, note=note)

    @_locked
    def believed_at(self, subject: str, attribute: str, at: str, context: str | None = None, valid_at: str | None = None, project: str | None = None) -> dict:
        s, a, note = self._resolve(subject, attribute, project)
        return self._believed_at(s, a, subject, attribute, at, context, valid_at, note)

    def _believed_at(self, s: str, a: str, subject: str, attribute: str, at: str, context: str | None, valid_at: str | None = None, note: str = "") -> dict:
        t, held = to_ts(at), self.store.rows_at(to_ts(at), s, a)
        rows, scheduled = ([r for r in held if r.status != Status.REJECTED and _contains(r, to_ts(valid_at))], []) if valid_at else _in_force([r for r in held if r.status in LIVE_STATUSES], held, t)
        return self._answer(subject, attribute, rows, context, "believed_at", s, a, {"at": t, "valid_at": to_ts(valid_at)}, scheduled=scheduled, note=note)

    @_locked
    def subject(self, subject: str, context: str | None = None, project: str | None = None) -> list[dict]:
        g, _ = self._norm_slot(subject, None)
        p, (s, _, _) = nm.normalize_project(project), self._resolve(subject, None, project)
        attrs: dict[str, tuple[str, str]] = {}
        for slot in dict.fromkeys([nm.scoped(g, p), g] if p else [s]):
            for r in self.store.rows_at(None, slot):
                attrs.setdefault(r.attribute_norm, (slot, r.attribute))
        own = {(slot, a) for a, (slot, _) in attrs.items()}
        return [{**ans, **({"dependents": deps} if (deps := self._dependents(ans, None, skip=own)) else {})} for a, (slot, attr) in attrs.items() for ans in [self._current_at(slot, a, subject, attr, context)]]

    @_locked
    def recall(self, query: str, context: str | None = None, at: str | None = None, limit: int = 5, project: str | None = None) -> list[dict]:
        q = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in _RECALL_STOP}
        ctx, here, t, slots, names = (nm.normalize_context(context) if context else None), (nm.normalize_project(project) if project else None), (to_ts(at) if at else None), {}, {}
        for r in self.store.search(q, t):
            proj, bare = nm.split_scope(r["subject_norm"])
            score = 2.0 * len(q & set(bare.split("-"))) + 1.5 * len(q & set(r["attribute_norm"].split("_"))) + len(q & set(r["value_norm"].split())) + len(q & set(proj.split("-")) - {""})
            if score == 0:
                continue
            score += (1.0 if r["context"] == ctx else -0.5 if r["context"] else 0.0) if ctx is not None else 0.0
            score += (1.5 if proj == here else 0.0 if not proj else -1.5) if here is not None else 0.0
            if score > slots.get(key := (r["subject_norm"], r["attribute_norm"]), 0):
                slots[key], names[key] = score, (r["subject"], r["attribute"])
        ranked = sorted(slots, key=lambda k: -slots[k])
        if self.embedder:
            live, values = {}, defaultdict(list)
            for r in self.store.rows_at(t):
                if r.status in LIVE_STATUSES:
                    live.setdefault(k := (r.subject_norm, r.attribute_norm), (r.subject, r.attribute))
                    if r.value not in values[k]:
                        values[k].append(r.value)
            if sim := self._similarity(query, live, values):
                names, ranked = {**live, **names}, fuse(ranked, sorted(sim, key=lambda k: -sim[k])[:max(limit * 2, 10)])
        found = set(ranked[:limit])
        return [{**_compact(ans), **({"dependents": deps} if (deps := self._dependents(ans, t, skip=found)) else {})} for sn, an in ranked[:limit]
                for ans in [self._believed_at(sn, an, *names[(sn, an)], at, context) if at else self._current_at(sn, an, *names[(sn, an)], context, history=False)]]

    def _dependents(self, ans: dict, at: str | None, skip: set = frozenset()) -> list[dict]:
        out, seen = [], set()
        for ctx in dict.fromkeys(b["context"] for b in (ans["beliefs"] or ans.get("alternatives") or [])):
            for dep_id in self.store.dependents_of(ans["subject_norm"], ans["attribute_norm"], ctx, at):
                if dep_id not in seen:
                    seen.add(dep_id)
                    if (row := self.store.row_at(dep_id, at)) and row.status in LIVE_STATUSES and (row.subject_norm, row.attribute_norm) not in skip:
                        proj, bare = nm.split_scope(row.subject_norm)
                        out.append({"subject": bare, "attribute": row.attribute_norm, "value": row.value, "status": row.status.value, "context": row.context, "project": proj})
        return out

    @_locked
    def profile(self, project: str | None = None, limit: int = PROFILE_SIZE, flagged: bool = True) -> list[dict]:
        p, latest, names = (nm.normalize_project(project) if project else ""), {}, {}
        for r in self.store.rows_at(None):
            if r.status in LIVE_STATUSES and r.project in (p, ""):
                k = (r.subject_norm, r.attribute_norm, r.context)
                latest[k] = max(latest.get(k, ""), r.last_confirmed)
                names.setdefault(k, (r.subject, r.attribute))
        own = {(nm.split_scope(k[0])[1], k[1], k[2]) for k in latest if nm.split_scope(k[0])[0]}
        pick = lambda keys: [ans for s, a, ctx in sorted(keys, key=lambda k: latest[k], reverse=True)
                             if (ans := _compact(self._current_at(s, a, *names[(s, a, ctx)], ctx, history=False)))["status"] not in ("none", "context_dependent")
                             and (flagged or ans["status"] not in ("stale", "disputed"))][:limit]
        mine = pick([k for k in latest if nm.split_scope(k[0])[0]])
        everyone = pick([k for k in latest if not nm.split_scope(k[0])[0] and k not in own])[:max(limit // 2, limit - len(mine))]
        return mine[:limit - len(everyone)] + everyone

    def _similarity(self, query: str, names: dict, values: dict) -> dict[tuple, float]:
        model, text = self.embedder.name, {k: f"{s} {a.replace('_', ' ')}: {', '.join(values[k])}" for k, (s, a) in names.items()}
        try:
            uniq, cached = list(dict.fromkeys(text.values())), {}
            for i in range(0, len(uniq), 500):
                ch = uniq[i:i + 500]
                cached.update({r["text"]: json.loads(r["vector"]) for r in self.store.exec(f"SELECT text, vector FROM embeddings WHERE model=? AND text IN ({','.join('?' * len(ch))})", (model, *ch))})
            if missing := [t for t in uniq if t not in cached]:
                fresh = dict(zip(missing, self.embedder.embed(missing, "document")))
                self.store.conn.executemany("INSERT OR REPLACE INTO embeddings (model, text, vector) VALUES (?,?,?)", [(model, t, json.dumps(v)) for t, v in fresh.items()])
                self.store.commit()
                cached.update(fresh)
            qv = self.embedder.embed([query], "query")[0]
        except Exception as e:
            log.warning("embedding failed, using keyword recall only: %s", e)
            self.store.rollback()
            return {}
        return {k: cosine(qv, cached[t]) for k, t in text.items()}

    @_locked
    def slot_versions(self, subject: str, attribute: str, project: str | None = None) -> dict:
        s, a, _ = self._resolve(subject, attribute, project)
        rows = self.store.rows_for_slot_all_versions(s, a)
        return {"subject": subject, "attribute": attribute, "project": nm.split_scope(s)[0], "subject_norm": s, "attribute_norm": a,
                "versions": [r.to_dict() for r in rows], "links": self.store.links_for({r.belief_id for r in rows}),
                "questions": [q for q in self.store.list_questions() if q["subject_norm"] == s and q["attribute_norm"] == a]}

    @_locked
    def belief(self, belief_id: str) -> dict:
        if not (vs := self.store.versions(belief_id)):
            raise KeyError(belief_id)
        last = vs[-1]
        return {"belief_id": belief_id, "versions": [v.to_dict() for v in vs], "links": self.store.links_for([belief_id]),
                "depends_on": self.store.dicts("SELECT * FROM dependencies WHERE dependent_belief=?", (belief_id,)),
                "dependents": [d for d in self.store.all_dependencies() if (d["on_subject_norm"], d["on_attribute_norm"], d["on_context"]) == (last.subject_norm, last.attribute_norm, last.context)]}

    @_locked
    def snapshot(self, at: str | None = None) -> dict:
        t = to_ts(at) if at else None
        rows = self.store.rows_at(t)
        ids, nodes, edges, seen, by_slot, counts = {r.belief_id for r in rows}, [], [], set(), defaultdict(list), defaultdict(int)
        for r in rows:
            counts[r.status.value] += 1
            by_slot[(r.subject_norm, r.attribute_norm, r.context)].append(r)
            if r.subject_norm not in seen:
                seen.add(r.subject_norm)
                nodes.append({"id": "s:" + r.subject_norm, "type": "subject", "label": f"{r.subject} ({r.project})" if r.project else r.subject, "project": r.project})
            nodes.append({"id": r.belief_id, "type": "belief", "parent": "s:" + r.subject_norm, "label": f"{r.attribute}{'@' + r.context if r.context else ''}: {r.value}",
                          "subject": r.subject, "attribute": r.attribute, "value": r.value, "project": r.project, "context": r.context, "status": r.status.value,
                          "confidence": r.confidence, "version": r.version, "valid_from": r.valid_from, "valid_to": r.valid_to, "recorded_at": r.recorded_at, "reason": r.reason, "sources": [x["source"] for x in r.sources]})
            edges.append({"source": "s:" + r.subject_norm, "target": r.belief_id, "kind": "has"})
        edges += [{"source": k["from_belief"], "target": k["to_belief"], "kind": k["kind"], "reason": k["reason"]} for k in self.store.links_for(ids, t) if k["from_belief"] in ids and k["to_belief"] in ids and k["from_belief"] != k["to_belief"]]
        for d in self.store.all_dependencies(t):
            if d["dependent_belief"] in ids:
                targets = by_slot.get((d["on_subject_norm"], d["on_attribute_norm"], d["on_context"]), [])
                edges += [{"source": d["dependent_belief"], "target": b.belief_id, "kind": "depends_on"} for b in ([b for b in targets if b.status in LIVE_STATUSES] or targets[-1:])]
        questions = [{**q, "project": nm.split_scope(q["subject_norm"])[0], "subject": nm.split_scope(q["subject_norm"])[1], **({"status": "open"} if t is not None and q["resolved_at"] and q["resolved_at"] > t else {})}
                     for q in self.store.list_questions() if t is None or q["created_at"] <= t]
        return {"at": t, "nodes": nodes, "edges": edges, "counts": dict(counts), "questions": questions, "projects": sorted({r.project for r in rows} - {""})}

    @_locked
    def log(self, limit: int = 500) -> list[dict]:
        return [{**dict(r), "payload": json.loads(r["payload"]), "affected": json.loads(r["affected"] or "[]")} for r in self.store.exec("SELECT * FROM observations ORDER BY id LIMIT ?", (limit,))]

    @_locked
    def timeline(self) -> list[str]:
        return [r[0] for r in self.store.exec("SELECT DISTINCT learned_at FROM observations ORDER BY 1")]

    @_locked
    def sources(self) -> list[dict]:
        records: dict[str, dict[str, int]] = {}
        for r in self.store.exec("SELECT source, event, count(*) AS n FROM trust_events t WHERE event NOT IN ('set','start') AND id > (SELECT coalesce(max(id),0) FROM trust_events a WHERE a.source=t.source AND a.event IN ('set','start')) GROUP BY source, event"):
            records.setdefault(r["source"], {})[r["event"]] = r["n"]
        return [{**item, **({"drifted": tr.drift_note(item)} if abs(item["drift"]) >= tr.DRIFT_NOTICE else {})}
                for s in self.store.list_sources() for anchor in [s["trust"] if s["anchor"] is None else s["anchor"]]
                for item in [{"name": s["name"], "trust": s["trust"], "description": s["description"], "anchor": anchor,
                              "anchored_by": s["anchored_by"], "anchored_at": s["anchored_at"], "drift": round(s["trust"] - anchor, 4), "record": records.get(s["name"], {})}]]

    @_locked
    def source(self, name: str) -> dict:
        if (item := next((s for s in self.sources() if s["name"] == name), None)) is None:
            raise ValueError(f"no source named '{name}'")
        keep = ("at", "event", "weight", "belief_id", "trust_before", "trust_after", "reason")
        return {**item, "history": [{k: e[k] for k in keep} for e in self.store.dicts("SELECT * FROM trust_events WHERE source=? ORDER BY id", (name,))]}
