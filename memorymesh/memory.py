"""MemoryMesh: the public facade.

Ties the pieces together:

    observation --normalise--> engine.decide() --apply--> SQLite (new versions, links,
                                                           questions, stale cascade)

and answers questions against the two timelines:

    current(...)      what is true now (with context fallback, disputes and staleness flagged)
    as_of(...)        what was true on a date (valid time, using everything known today)
    believed_at(...)  what the agent believed at a past moment (transaction time replay)
    recall(...)       keyword search over the memory, context-aware
    profile(...)      the few facts most likely to matter when work starts
    review(...)       housekeeping waiting for a person, gathered into one list

and, for a value that should never have been stored, ``purge(...)`` removes it
from history as well.

One memory spans all of a person's projects. Reads take an optional
``project`` and look at that project's facts first, then at global facts
(about the person: their preferences, their machine).

Every write happens inside one SQLite transaction per observation, so a
decision and its side effects (links, questions, stale cascade) land together
or not at all.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import re
import threading
from collections import defaultdict
from typing import Callable, Iterable, Optional, Union

from . import files, sensitive
from . import trust as track_record
from .embeddings import Embedder, cosine, fuse
from .engine import (NEW, Decision, EngineConfig, VersionChange, combined_confidence, decide,
                     source_entry)
from .models import (LIVE_STATUSES, ORIGINS, Action, Belief, LinkKind, Observation, Status,
                     days_between, is_day_only, now_ts, to_ts)
from .normalize import (normalize_attribute, normalize_context, normalize_project,
                        normalize_subject, normalize_value, scoped, similar_attributes,
                        similar_subjects, split_scope)
from .store import Store

log = logging.getLogger(__name__)

DEFAULT_TRUST = 0.5
# Where a source the memory hasn't seen starts, by how its first claim was obtained.
# A value read from a command or a file and one the user stated start equally high,
# so if they disagree the memory asks. An inference starts low enough that either
# of them overrules it (the gap is at least the engine's trust margin of 0.25).
# This is only a starting point: trust then moves with the source's track record
# (trust.py), and set_trust sets a new anchor for it.
STARTING_TRUST = {"tool": 0.7, "user": 0.7, "inferred": 0.4}

# Facts in the profile handed to a session when it starts: a handful, so it stays a glance.
PROFILE_SIZE = 6

# A current fact nobody has confirmed for this long comes up in a review. Far longer than
# the engine's freshness window (14 days unless the attribute sets its own), which only
# decides how to read a conflict: here a person is asked to look, so it should come up
# rarely enough to answer in one sitting. It stays one number for every attribute, so a
# short window for a fast-moving attribute doesn't fill the review with its facts.
REVIEW_AFTER_DAYS = 90

# What a purged value reads as, in every version, log entry and quote it was in.
PURGED = "[purged]"
# A purged value is also blanked inside other text (reasons, quotes) where it appears in
# quotes as the engine writes values ('3.12'), and, from this many characters on, anywhere.
# Shorter values are left alone outside quotes, so purging '16' doesn't blank dates.
PURGE_BARE_MIN = 6

# Raise this when ``normalize_value`` starts comparing stored values differently, so a
# memory written by an older MemoryMesh works out its comparison forms again when opened.
# 2: quantities compare by amount ("16GB" == "16384 MB").
VALUE_NORM_RULES = "2"

# Attribute names that read as a collection ("services", "members") may hold several values.
_PLURAL = re.compile(r"[a-z]{2,}[^su]s$")

# When several beliefs answer a query, prefer them in this order, then by confidence.
_STATUS_RANK = {Status.CURRENT: 0, Status.STALE: 1, Status.DISPUTED: 2, Status.HISTORICAL: 3,
                Status.REJECTED: 4}


def _contains(b: Belief, when: str) -> bool:
    """Is ``when`` inside the belief's valid-time interval [valid_from, valid_to)?"""
    return (b.valid_from is None or b.valid_from <= when) and (b.valid_to is None or when < b.valid_to)


def _in_force(live: list[Belief], held: list[Belief], at: str) -> tuple[list[Belief], list[Belief]]:
    """Split live beliefs into those in force at ``at`` and those scheduled for later.

    A source can announce a change before it happens ("upgrade to 16 on 1 Aug").
    The engine stores the new value as current from 1 Aug and closes the old one
    on that date, so until then the old value still holds. ``held`` is every row
    the memory held at the time; the old value is found there and reported as
    current, since it is the one in force at ``at``.
    """
    scheduled = [r for r in live if r.valid_from and r.valid_from > at]
    if not scheduled:
        return live, []
    later = {r.row_id for r in scheduled}
    starts = {r.valid_from for r in scheduled}
    superseded = [dataclasses.replace(r, status=Status.CURRENT) for r in held
                  if r.status == Status.HISTORICAL and r.valid_to in starts and _contains(r, at)]
    return [r for r in live if r.row_id not in later] + superseded, scheduled


def _compact(ans: dict) -> dict:
    """The short form of an answer that recall returns: which fact, its value and status.

    Subject and attribute are the names the memory files the fact under, to
    pass on to current_value or describe_subject. ``context`` is the context of
    the value found ("" when it holds everywhere). When there is no single value
    (sources disagree, or it depends on context), ``value`` is None and
    ``values`` lists the candidates.
    """
    found = ans["beliefs"][0]["context"] if ans["beliefs"] else None
    out = {"subject": split_scope(ans["subject_norm"])[1], "attribute": ans["attribute_norm"],
           "value": ans["value"],
           "status": ans["status"], "context": found, "project": ans["project"]}
    if ans["value"] is None and ans["values"]:
        out["values"] = ans["values"]
    return out


def _locked(fn):
    """Serialise a public method on the instance lock.

    One SQLite connection is shared by every thread (FastAPI serves requests
    from a thread pool), and interleaved cursors on one connection corrupt
    each other, so reads take the same lock as writes.
    """
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class MemoryMesh:
    def __init__(self, path: str = ":memory:", config: Optional[EngineConfig] = None,
                 learn_trust: bool = True, embedder: Optional[Embedder] = None,
                 decider: Optional[Callable[[Observation, list[Belief], EngineConfig], Decision]] = None):
        self.store = Store(path)
        self.config = config or EngineConfig()
        # What decides each conflict: the rules in engine.py, unless the eval swaps
        # in another judge (judge.py) to compare against them on equal terms.
        self.decide = decider or decide
        self.embedder = embedder  # optional: recall by meaning as well as by keyword
        # Move each source's trust with its track record (trust.py). Off, trust stays
        # where it was set or started, which the eval uses for comparison.
        self.learn_trust = learn_trust
        self._lock = threading.RLock()
        if self.store.get_meta("value_norm_rules") != VALUE_NORM_RULES:
            self.store.refresh_value_norms(normalize_value, keep=PURGED)
            self.store.set_meta("value_norm_rules", VALUE_NORM_RULES)
            self.store.commit()

    # ------------------------------------------------------------------ setup
    def set_trust(self, source: str, trust: float, description: str = "") -> None:
        """A person sets how much a source is trusted. The value becomes the source's
        anchor: its trust is exactly this now, and learning from its track record
        starts over from here. Decisions already made keep the trust they used."""
        if not 0.0 <= trust <= 1.0:
            raise ValueError("trust must be in [0, 1]")
        with self._lock:
            T = max(now_ts(), self.store.get_meta("clock") or "")
            row = self.store.get_source(source)
            self.store.set_source(source, trust, description, "set", T)
            self.store.add_trust_event(source, T, "set", 0.0, None, None,
                                       row["trust"] if row else None, trust, "set by the user")
            self.store.commit()

    def trust_of(self, source: str, origin: str = "", at: Optional[str] = None) -> float:
        """A source's trust. One seen for the first time is registered with a starting
        trust that depends on how its first claim was obtained (``STARTING_TRUST``)."""
        row = self.store.get_source(source)
        if row is None:
            if origin in STARTING_TRUST:
                value = STARTING_TRUST[origin]
                why = f"auto-registered: its first claim was {ORIGINS[origin]}"
            else:
                value, why = DEFAULT_TRUST, "auto-registered (default trust)"
            T = at or max(now_ts(), self.store.get_meta("clock") or "")
            self.store.set_source(source, value, why, "start", T)
            self.store.add_trust_event(source, T, "start", 0.0, None, None, None, value,
                                       why.replace("auto-registered", "first seen", 1))
            return value
        return row["trust"]

    def _learn(self, source: str, outcome: str, belief_id: Optional[str], T: str,
               oid: Optional[int], why: str) -> None:
        """Count one outcome in a source's record and move its trust (``trust.py``)."""
        row = self.store.get_source(source)
        if row is None or not self.learn_trust:
            return
        if outcome == "confirmed" and belief_id and self.store.has_trust_event(source, outcome, belief_id):
            return  # a claim earns credit for being confirmed once
        weight, in_favour = track_record.OUTCOMES[outcome]
        good, bad = row["good"] + weight * in_favour, row["bad"] + weight * (not in_favour)
        anchor = row["trust"] if row["anchor"] is None else row["anchor"]
        value = track_record.learned(anchor, track_record.prior_weight(row["anchored_by"]), good, bad)
        self.store.learn_source(source, value, good, bad)
        self.store.add_trust_event(source, T, outcome, weight, belief_id, oid, row["trust"], value, why)

    def add_alias(self, kind: str, alias: str, canonical: str) -> dict:
        """Teach the memory that e.g. subject 'srv-a' means 'server-a'.

        Facts already stored under the alias get a new version under the
        canonical name, so they stay reachable. Where that puts two different
        current values in one slot, the conflict rules decide between them as
        if they had been told under the same name: a dated later value
        replaces the older one, a much more trusted one corrects it, and
        equally trusted ones open a question.
        """
        if kind not in ("subject", "attribute"):
            raise ValueError("kind must be 'subject' or 'attribute'")
        norm = normalize_subject if kind == "subject" else normalize_attribute
        old, new = norm(alias), norm(canonical)
        with self._lock:
            try:
                self.store.set_alias(kind, old, new)
                moved, decisions = self._move_alias_rows(kind, old, new) if old != new else ([], [])
                self.store.commit()
            except Exception:
                self.store.rollback()
                raise
        disputed = [b for b in dict.fromkeys(i for d in decisions for i in d["involved"])
                    if (r := self.store.active_row(b)) and r.status == Status.DISPUTED]
        return {"moved": moved, "disputed": disputed,
                "decisions": [{k: v for k, v in d.items() if k != "involved"} for d in decisions]}

    def _move_alias_rows(self, kind: str, old: str, new: str) -> tuple[list[str], list[dict]]:
        rows = self.store.active_rows_named(kind, old)
        self.store.rename_references(kind, old, new)
        if not rows:
            return [], []
        T = max(now_ts(), self.store.get_meta("clock") or "")
        slots: set[tuple[str, str]] = set()
        for r in rows:
            s = scoped(new, r.project) if kind == "subject" else r.subject_norm
            a = new if kind == "attribute" else r.attribute_norm
            # Values are normalised per attribute ("Python 3.12" -> "3 12" for python_version).
            vn = normalize_value(r.value, a) if kind == "attribute" else r.value_norm
            self.store.retire_row(r.row_id, T)
            self.store.insert_row(
                belief_id=r.belief_id, version=r.version + 1, subject=r.subject, attribute=r.attribute,
                value=r.value, subject_norm=s, attribute_norm=a, value_norm=vn,
                context=r.context, valid_from=r.valid_from, valid_to=r.valid_to, recorded_at=T,
                status=r.status.value, confidence=r.confidence, sources=r.sources,
                reason=f"Moved from '{old}' to '{new}': {kind} '{old}' is now an alias of '{new}'.",
                action=Action.RENAME.value, observation_id=None)
            slots.add((s, a))
        moved = {r.belief_id for r in rows}
        decisions: list[dict] = []
        for s, a in sorted(slots):
            decisions += self._reconcile_merged_slot(s, a, moved, T)
        self.store.set_meta("clock", T)
        return [r.belief_id for r in rows], decisions

    def _reconcile_merged_slot(self, s: str, a: str, moved: set[str], T: str) -> list[dict]:
        """After a merge, let the conflict rules settle values that now share one slot.

        In each context where a merged belief meets a different current value,
        the most recently confirmed of them is treated as the newer claim and
        decided against the rest, exactly as if it had been told under the
        canonical name. Repeats until the context holds one current value or
        the rest are in dispute.
        """
        out: list[dict] = []
        contexts = {r.context for r in self.store.active_rows_for_slot(s, a) if r.belief_id in moved}
        for ctx in sorted(contexts):
            for _ in range(len(self.store.active_rows_for_slot(s, a)) + 1):
                rows = self.store.active_rows_for_slot(s, a)
                current = [r for r in rows if r.context == ctx and r.status == Status.CURRENT]
                if len({r.value_norm for r in current}) < 2:
                    break
                newest = max(current, key=lambda r: (r.last_confirmed, r.belief_id in moved))
                obs = self._observation_from_belief(newest, s, a, T)
                candidates = [r for r in rows if r.belief_id != newest.belief_id]
                d = self.decide(obs, candidates, self.config)
                d.reason = f"Merged under {s}.{a}: {d.reason}"
                result = self._apply(obs, d, candidates, merged=newest, at=T)
                out.append({"action": result["action"], "reason": result["reason"],
                            "belief_id": result["belief_id"], "question_id": result["question_id"],
                            "involved": [newest.belief_id] + result["affected"]})
        return out

    def _observation_from_belief(self, b: Belief, s: str, a: str, T: str) -> Observation:
        """Restate a stored belief as a claim, carrying the evidence it was stored with."""
        payloads = self.store.observation_payloads(src.get("observation_id") for src in b.sources)
        dated = [p["valid_from"] for p in payloads if p.get("valid_from")]
        kinds = [p["kind"] for p in payloads if p.get("kind")]
        names = list(dict.fromkeys(src["source"] for src in b.sources)) or ["merge"]
        return Observation(
            subject=s, attribute=a, value=b.value, source=", ".join(names),
            learned_at=b.last_confirmed, valid_from=b.valid_from, valid_to=b.valid_to,
            context=b.context, subject_norm=s, attribute_norm=a, value_norm=b.value_norm,
            # valid_from was already placed within its day when the belief was stored.
            trust=b.confidence, valid_from_explicit=bool(dated), kind=kinds[-1] if kinds else "",
            multi_valued=self.store.is_multi_valued(a), freshness_days=self.store.freshness_days(a))

    def set_multi_valued(self, attribute: str, multi_valued: bool = True,
                         at: Optional[str] = None) -> dict:
        """Mark an attribute as holding several values at once, or one value.

        Marking it settles what it made look like a conflict: values that were
        disputed only because they differ become current, and their questions
        close. Unmarking changes nothing stored; several current values are
        then reported as disputed again.
        """
        a = normalize_attribute(attribute, self.store.aliases("attribute"))
        with self._lock:
            try:
                self.store.set_multi_valued(a, multi_valued)
                settled, closed = [], []
                if multi_valued:
                    T = max(to_ts(at) or now_ts(), self.store.get_meta("clock") or "")
                    rows = [r for r in self.store.rows_at(None) if r.attribute_norm == a]
                    for r in rows:
                        if r.status == Status.DISPUTED:
                            self._write_version(VersionChange(
                                r.belief_id, f"'{r.attribute}' holds several values at once, so "
                                f"'{r.value}' no longer conflicts with the others.",
                                status=Status.CURRENT), T, None, Action.RESOLVE.value, None)
                            settled.append(r.belief_id)
                    for s_norm, ctx in sorted({(r.subject_norm, r.context) for r in rows}):
                        q = self.store.open_question_for(s_norm, a, ctx)
                        if q:
                            self.store.close_question(q["id"], T, "attribute holds several values")
                            closed.append(q["id"])
                    if settled:
                        self.store.set_meta("clock", T)
                self.store.commit()
            except Exception:
                self.store.rollback()
                raise
        return {"attribute": a, "multi_valued": multi_valued, "settled": settled,
                "closed_questions": closed}

    def set_freshness(self, attribute: str, days: Optional[float]) -> dict:
        """Give an attribute its own freshness window, in days; None returns it to the default.

        The window is how long a value may go unconfirmed before a contradiction that
        says neither "changed" nor "was wrong" may be a change rather than a mistake.
        A fast-moving attribute wants a shorter one, a stable one a longer one. It only
        affects claims from now on; nothing stored changes.
        """
        if days is not None and not (0 < float(days) < float("inf")):
            raise ValueError("days must be a positive number of days, or None for the default")
        a = normalize_attribute(attribute, self.store.aliases("attribute"))
        with self._lock:
            self.store.set_freshness(a, None if days is None else float(days))
            self.store.commit()
        return {"attribute": a, "freshness_days": self.config.freshness_days if days is None else float(days),
                "default": days is None}

    def freshness_windows(self) -> dict:
        """The default freshness window and every attribute that has its own."""
        with self._lock:
            return {"default": self.config.freshness_days, "attributes": self.store.freshness_windows()}

    def _norm_slot(self, subject: str, attribute: Optional[str],
                   project: str = "") -> tuple[str, Optional[str]]:
        s = scoped(normalize_subject(subject, self.store.aliases("subject")), normalize_project(project))
        a = normalize_attribute(attribute, self.store.aliases("attribute")) if attribute else None
        return s, a

    def _has_slot(self, s: str, a: Optional[str]) -> bool:
        if a is None:
            return bool(self.store.rows_for_subject_any(s))
        return bool(self.store.rows_for_slot_all_versions(s, a))

    def _resolve(self, subject: str, attribute: Optional[str],
                 project: Optional[str]) -> tuple[str, Optional[str], str]:
        """Find the slot a read means: the project's own first, then the global one.

        Without a project, a name only known inside one project is found there;
        known in several, the answer notes which, so the caller can say.
        Returns (subject_norm, attribute_norm, note).
        """
        g, a = self._norm_slot(subject, attribute)
        p = normalize_project(project)
        if p:
            s = scoped(g, p)
            return (s if self._has_slot(s, a) else g), a, ""
        if self._has_slot(g, a):
            return g, a, ""
        found = [x for x in self.store.subjects() if split_scope(x)[1] == g and x != g
                 and self._has_slot(x, a)]
        if len(found) == 1:
            return found[0], a, ""
        if found:
            names = ", ".join(split_scope(x)[0] for x in found)
            return g, a, f"'{subject}' is known in several projects ({names}); pass a project."
        return g, a, ""

    def _dependency_slot(self, dep, project: str) -> tuple[str, str]:
        """A dependency names a slot in the dependent's project if it exists there, else globally."""
        if dep.project is not None:
            return self._norm_slot(dep.subject, dep.attribute, dep.project)
        g, a = self._norm_slot(dep.subject, dep.attribute)
        if project:
            s = scoped(g, project)
            if self._has_slot(s, a):
                return s, a
        return g, a

    def projects(self) -> list[str]:
        """Projects the memory holds facts about."""
        return sorted({split_scope(s)[0] for s in self.store.subjects()} - {""})

    # ----------------------------------------------------------------- ingest
    def ingest(self, item: Union[dict, Observation]) -> dict:
        """Process one observation and return what the engine decided and why."""
        obs = Observation.from_dict(item) if isinstance(item, dict) else item
        with self._lock:
            try:
                result = self._ingest(obs)
                self.store.commit()
                return result
            except Exception:
                self.store.rollback()
                raise

    def ingest_many(self, items: Iterable[Union[dict, Observation]]) -> list[dict]:
        return [self.ingest(i) for i in items]

    def retract(self, subject: str, attribute: str, value: Optional[str], source: str,
                learned_at: Optional[str] = None, context: str = "") -> dict:
        return self.ingest({"subject": subject, "attribute": attribute, "value": value,
                            "source": source, "learned_at": learned_at, "context": context,
                            "op": "retract"})

    def _ingest(self, obs: Observation) -> dict:
        learned_at = to_ts(obs.learned_at) or now_ts()
        clock = self.store.get_meta("clock")
        if clock and learned_at < clock:
            # Transaction time must only move forward, otherwise "what did we
            # believe at T" would be rewritten after the fact.
            raise ValueError(f"observations must arrive in time order: learned_at {learned_at} "
                             f"is earlier than the memory clock {clock}")
        if obs.op not in ("assert", "retract"):
            raise ValueError("op must be 'assert' or 'retract'")
        if obs.op == "assert" and (obs.value is None or str(obs.value).strip() == ""):
            raise ValueError("an assert needs a value")
        obs.kind = "" if obs.kind in (None, "unknown") else obs.kind
        if obs.kind not in ("", "change", "correction"):
            raise ValueError("kind must be 'change', 'correction' or 'unknown'")
        obs.origin = "" if obs.origin in (None, "unknown") else obs.origin
        if obs.origin and obs.origin not in ORIGINS:
            raise ValueError(f"origin must be one of {', '.join(map(repr, ORIGINS))} or 'unknown'")
        # Before anything is written, so a secret never reaches the log either.
        sensitive.check(obs.value, obs.attribute, obs.quote, obs.derived_from)
        if obs.from_file and not obs.origin:
            obs.origin = "tool"  # a value read from a file was read from tool output

        obs.learned_at = learned_at
        obs.project = normalize_project(obs.project)
        obs.subject_norm, obs.attribute_norm = self._norm_slot(obs.subject, obs.attribute, obs.project)
        obs.context = normalize_context(obs.context)
        obs.value_norm = normalize_value(obs.value, obs.attribute_norm) if obs.value is not None else ""
        obs.valid_from_explicit = bool(obs.valid_from)
        obs.valid_from_day_only = obs.valid_from_explicit and is_day_only(obs.valid_from)
        obs.valid_to = to_ts(obs.valid_to)
        # Design decision: an undated statement is taken to describe the moment it
        # was made, so valid_from defaults to learned_at. A statement that only
        # says when something *ended* has an unknown start (None).
        obs.valid_from = to_ts(obs.valid_from) or (None if obs.valid_to else learned_at)
        obs.trust = self.trust_of(obs.source, obs.origin, learned_at)
        # An attribute can be declared multi-valued the first time it is used;
        # after that only set_multi_valued changes it, so one claim can't flip it.
        asked_multi = obs.multi_valued and obs.op == "assert"
        if asked_multi and not self.store.attribute_known(obs.attribute_norm):
            self.store.set_multi_valued(obs.attribute_norm, True)
        obs.multi_valued = self.store.is_multi_valued(obs.attribute_norm)
        obs.freshness_days = self.store.freshness_days(obs.attribute_norm)
        if obs.from_file:
            obs.from_file = files.resolve(obs.from_file)
            obs.file_sha256 = files.fingerprint(obs.from_file) or ""
            if not obs.file_sha256:
                raise ValueError(f"from_file: can't read {obs.from_file}")

        payload = {k: v for k, v in {
            "subject": obs.subject, "attribute": obs.attribute, "value": obs.value,
            "context": obs.context, "project": obs.project, "source": obs.source,
            "learned_at": learned_at,
            "valid_from": obs.valid_from if obs.valid_from_explicit else None,
            "valid_to": obs.valid_to, "certainty": obs.certainty, "op": obs.op,
            "quote": obs.quote, "kind": obs.kind, "derived_from": obs.derived_from,
            "origin": obs.origin, "multi_valued": asked_multi or None,
            "from_file": obs.from_file, "file_sha256": obs.file_sha256,
            "depends_on": [{k: v for k, v in vars(d).items() if v is not None}
                           for d in obs.depends_on],
        }.items() if v not in (None, "", [])}
        obs.observation_id = self.store.insert_observation(payload, obs.source, learned_at)

        candidates = self.store.active_rows_for_slot(obs.subject_norm, obs.attribute_norm)
        similar, similar_subjects = (self._similar_names(obs) if obs.op == "assert" and not candidates
                                     else ([], []))
        decision = self.decide(obs, candidates, self.config)
        result = self._apply(obs, decision, candidates)
        if similar:
            result["similar_attributes"] = similar
        if similar_subjects:
            result["similar_subjects"] = similar_subjects
        if asked_multi and not obs.multi_valued:
            result["note"] = (f"'{obs.attribute}' is already used as an attribute with one value, so "
                              f"multi_valued was ignored. If the user confirms it holds several "
                              f"values, call set_multi_valued.")
        self.store.set_meta("clock", learned_at)
        return result

    def _similar_names(self, obs: Observation) -> tuple[list[dict], list[dict]]:
        """Names already in memory that may be other names for the ones a new fact uses.

        Asked only when a fact opens a new attribute for its subject, so a synonym
        the memory doesn't know can be caught before its facts drift apart. Looked
        at are the attributes this subject already has ("interpreter" next to
        "python_version"), and, when no subject in reach uses the attribute yet,
        attribute names other subjects use for what may be the same property. When
        the fact also opens a new subject, subjects in reach with a name that may
        mean it ("srv-a" for "server-a") are listed too. In reach means the fact's
        project and global facts. The memory only reports them; an alias is added
        when a person confirms.
        """
        project, subject = split_scope(obs.subject_norm)
        # Each part is read through an index, never by reading every fact: this runs
        # for every fact that opens a slot, so its cost must not grow with the memory.
        own = self.store.rows_at(None, obs.subject_norm)
        here: dict[str, list[str]] = defaultdict(list)
        for r in own:
            if r.status in LIVE_STATUSES and r.value not in here[r.attribute_norm]:
                here[r.attribute_norm].append(r.value)
        attributes = [{"attribute": a, "values": here[a]}
                      for a in similar_attributes(obs.attribute_norm, obs.value, here)]
        if len(attributes) < 3 and not self.store.live_values(
                project, attribute_norm=obs.attribute_norm, other_than=obs.subject_norm, limit=1):
            listed = {s["attribute"] for s in attributes}
            names = set(self.store.names("attribute_norm")) - listed
            # Names alike by their words or spelling, as similar_attributes judges them
            # without values; then which of them other subjects in reach still use.
            others: dict[str, list[str]] = {}
            users: dict[str, list[str]] = {}
            for a in similar_attributes(obs.attribute_norm, obs.value, names, limit=len(names)):
                for r in self.store.live_values(project, attribute_norm=a, other_than=obs.subject_norm):
                    values, who = others.setdefault(a, []), users.setdefault(a, [])
                    name = split_scope(r["subject_norm"])[1]
                    if r["value"] not in values:
                        values.append(r["value"])
                    if name not in who:
                        who.append(name)
            for a in similar_attributes(obs.attribute_norm, obs.value, set(others),
                                        limit=3 - len(attributes), elsewhere=others):
                attributes.append({"attribute": a, "values": others[a][:3], "subjects": users[a][:3]})
        found: list[dict] = []
        if not own:  # the fact opens a new subject too
            projects: dict[str, list[str]] = defaultdict(list)
            for s_norm in self.store.names("subject_norm"):
                p, name = split_scope(s_norm)
                if p in (project, "") and name != subject:
                    projects[name].append(p)
            matched = 0
            for name in similar_subjects(subject, projects, limit=len(projects)):
                held = []
                for p in sorted(projects[name], key=lambda p: p != project):
                    facts: dict[str, list[str]] = {}
                    for r in self.store.live_values(project, subject_norm=scoped(name, p)):
                        values = facts.setdefault(r["attribute_norm"], [])
                        if r["value"] not in values:
                            values.append(r["value"])
                    if facts:
                        held.append({"subject": name, "project": p,
                                     "attributes": dict(list(facts.items())[:5])})
                found += held
                matched += bool(held)
                if matched == 3:
                    break
        return attributes, found[:3]

    def _apply(self, obs: Observation, d: Decision, candidates: list[Belief],
               merged: Optional[Belief] = None, at: Optional[str] = None) -> dict:
        """Write a decision. Normally ``obs`` is a new observation, recorded at its learned_at.

        After an alias merge, ``merged`` is a stored belief restated as ``obs`` and ``at``
        is the merge time: the belief takes the place of the one the decision would
        create, and its sources stand in for the observation's.
        """
        T, oid = at or obs.learned_at, obs.observation_id
        src = merged.sources if merged else source_entry(obs)
        before = {c.belief_id: c for c in candidates}

        new_id = None
        if d.new_belief and merged:
            new_id, nb = merged.belief_id, d.new_belief
            self._write_version(VersionChange(new_id, d.reason, status=nb.status,
                                              valid_from=nb.valid_from, valid_to=nb.valid_to,
                                              clear_valid_to=nb.valid_to is None),
                                T, oid, d.action.value, None)
        elif merged and d.target and d.target != merged.belief_id:
            # Same fact as the target, agreeing or more or less specific: its sources
            # are added there, so it is no longer held as a belief of its own.
            row = self.store.active_row(merged.belief_id)
            if row:
                self.store.retire_row(row.row_id, T)
            d.links.append((LinkKind.SUPERSEDES, d.target, merged.belief_id, "same fact under another name"))
        elif d.new_belief:
            new_id = self.store.next_belief_id()
            self.store.insert_row(
                belief_id=new_id, version=1, subject=obs.subject, attribute=obs.attribute,
                value=obs.value, subject_norm=obs.subject_norm, attribute_norm=obs.attribute_norm,
                value_norm=obs.value_norm, context=obs.context,
                valid_from=d.new_belief.valid_from, valid_to=d.new_belief.valid_to,
                recorded_at=T, status=d.new_belief.status.value, confidence=obs.confidence,
                sources=[src], reason=d.reason, action=d.action.value, observation_id=oid)

        for ch in d.changes:
            self._write_version(ch, T, oid, d.action.value, src)

        for kind, frm, to, why in d.links:
            frm_id = new_id if frm == NEW else frm
            to_id = new_id if to == NEW else to
            fv = tv = None
            if kind == LinkKind.REFINES and frm_id in before:
                fv, tv = before[frm_id].version + 1, before[frm_id].version
            self.store.add_link(kind.value, frm_id, to_id, T, oid, why, fv, tv)

        # The belief this observation ended up supporting gets its dependencies.
        home = new_id or (d.target if d.action in (Action.REINFORCE, Action.MODIFY, Action.RESOLVE) else None)
        if home and obs.depends_on:
            project = split_scope(obs.subject_norm)[0]
            for dep in obs.depends_on:
                ds, da = self._dependency_slot(dep, project)
                self.store.add_dependency(home, ds, da, normalize_context(dep.context),
                                          dep.subject, dep.attribute, T)

        question = None
        slot = (obs.subject_norm, obs.attribute_norm, obs.context)
        if d.open_question:
            rivals = [to for kind, _, to, _ in d.links if kind == LinkKind.CONTRADICTS]
            ids = [new_id] + [r for r in rivals if r != NEW]
            existing = self.store.open_question_for(*slot)
            if existing:
                merged = list(dict.fromkeys(json.loads(existing["belief_ids"]) + ids))
                self.store.update_question(existing["id"], merged, d.open_question)
                question = existing["id"]
            else:
                question = self.store.create_question(*slot, ids, d.open_question, T)
        if d.restate_question:
            q = self.store.open_question_for(*slot)
            if q:
                self.store.update_question(q["id"], *d.restate_question)
                question = q["id"]
        if d.close_question:
            q = self.store.open_question_for(*slot)
            if q:
                self.store.close_question(q["id"], T, d.close_question)
                question = q["id"]

        stale: list[str] = []
        if d.slot_changed:
            old = before.get(d.target) if d.target else None
            cause = f"{obs.subject}.{obs.attribute}: {d.action.value}"
            if old and old.value != obs.value:
                cause += f" '{old.value}' -> '{obs.value}'"
            stale = self._cascade(obs.subject_norm, obs.attribute_norm, obs.context, T, oid, cause,
                                  visited=set(filter(None, [new_id, d.target])))

        if merged is None:
            for source, outcome, bid, why in track_record.outcomes(obs, d, before, new_id):
                self._learn(source, outcome, bid, T, oid, why)

        affected = list(dict.fromkeys([c.belief_id for c in d.changes] + stale))
        if oid is not None:
            self.store.finish_observation(oid, d.action.value, d.reason, new_id or d.target, affected)
        belief_id = new_id or d.target
        row = self.store.active_row(belief_id) if belief_id else None
        return {
            "observation_id": oid,
            "action": d.action.value,
            "reason": d.reason,
            "belief_id": belief_id,
            "belief": row.to_dict() if row else None,
            "affected": affected,
            "stale": stale,
            "question_id": question,
        }

    def _write_version(self, ch: VersionChange, T: str, oid: Optional[int], action: str,
                       src: Optional[Union[dict, list[dict]]]) -> Optional[Belief]:
        """Retire the belief's active row and insert version N+1 with the changes applied."""
        old = self.store.active_row(ch.belief_id)  # always re-read: it may have changed this transaction
        if old is None:
            return None
        extra = (src if isinstance(src, list) else [src]) if ch.add_source and src else []
        sources = old.sources + extra
        if ch.drop_source:
            sources = [s for s in sources if s.get("source") != ch.drop_source]
        confidence = combined_confidence(sources) if ch.add_source or ch.drop_source else old.confidence
        self.store.retire_row(old.row_id, T)
        self.store.insert_row(
            belief_id=old.belief_id, version=old.version + 1, subject=old.subject,
            attribute=old.attribute, value=ch.value if ch.value is not None else old.value,
            subject_norm=old.subject_norm, attribute_norm=old.attribute_norm,
            value_norm=ch.value_norm if ch.value_norm is not None else old.value_norm,
            context=old.context,
            valid_from=ch.valid_from or old.valid_from,
            valid_to=None if ch.clear_valid_to else (ch.valid_to or old.valid_to),
            recorded_at=T, status=(ch.status or old.status).value, confidence=confidence,
            sources=sources, reason=ch.reason, action=action, observation_id=oid)
        return old

    def _cascade(self, s: str, a: str, ctx: str, T: str, oid: Optional[int], cause: str,
                 visited: set) -> list[str]:
        """Mark beliefs that depend on slot (s, a, ctx) as STALE, recursively.

        A stale belief is itself a change in *its* slot, so anything depending on
        it goes stale too. ``visited`` stops cycles (A depends on B depends on A).
        """
        out: list[str] = []
        for dep_id in self.store.dependents_of(s, a, ctx):
            if dep_id in visited:
                continue
            visited.add(dep_id)
            row = self.store.active_row(dep_id)
            if row is None or row.status != Status.CURRENT:
                continue
            reason = f"Stale: depends on {s}.{a}{'@' + ctx if ctx else ''}, which changed ({cause}). Needs re-confirmation."
            self._write_version(VersionChange(dep_id, reason, status=Status.STALE), T, oid, "stale", None)
            out.append(dep_id)
            out += self._cascade(row.subject_norm, row.attribute_norm, row.context, T, oid,
                                 f"{row.subject}.{row.attribute} became stale", visited)
        return out

    def check_files(self, project: Optional[str] = None) -> list[dict]:
        """Mark current facts stale whose file changed since they were read from it.

        A fact stored with ``from_file`` keeps the file's hash (``files.py``). Each
        current fact's files are hashed again; when one differs or is gone, the fact
        goes stale and so does everything that depends on it, as when a dependency
        changes. With a project, only its facts and global ones are checked, so another
        project's folder having moved doesn't flag its facts here.
        """
        p = normalize_project(project) if project is not None else None
        with self._lock:
            hashes: dict[str, Optional[str]] = {}
            changed: list[tuple[Belief, str]] = []
            for r in self.store.rows_at(None):
                if r.status != Status.CURRENT or (p is not None and r.project not in (p, "")):
                    continue
                for path, recorded in files.latest_reads(r.sources).items():
                    if path not in hashes:
                        hashes[path] = files.fingerprint(path)
                    if hashes[path] != recorded:
                        changed.append((r, path))
                        break
            if not changed:
                return []
            # Transaction time only moves forward, so the stale versions are written now
            # or at the memory's clock, whichever is later.
            T = max(now_ts(), self.store.get_meta("clock") or "")
            out = []
            try:
                for r, path in changed:
                    row = self.store.active_row(r.belief_id)
                    if row is None or row.status != Status.CURRENT:
                        continue  # already made stale through a fact it depends on
                    what = "has changed" if hashes[path] else "can no longer be read"
                    reason = (f"Stale: it was read from {path}, which {what} since. "
                              f"Needs re-confirmation.")
                    self._write_version(VersionChange(r.belief_id, reason, status=Status.STALE),
                                        T, None, "stale", None)
                    cascaded = self._cascade(r.subject_norm, r.attribute_norm, r.context, T, None,
                                             f"{r.subject}.{r.attribute} became stale",
                                             {r.belief_id})
                    out.append({"belief_id": r.belief_id, "subject": r.subject,
                                "attribute": r.attribute, "context": r.context,
                                "project": r.project, "value": r.value, "file": path,
                                "reason": reason, "stale": cascaded})
                if out:
                    self.store.set_meta("clock", T)
                self.store.commit()
            except Exception:
                self.store.rollback()
                raise
            return out

    # ------------------------------------------------------------------ purge
    def purge(self, subject: str, attribute: str, value: Optional[str] = None,
              context: Optional[str] = None, project: Optional[str] = None,
              dry_run: bool = False, at: Optional[str] = None) -> dict:
        """Remove a fact's value from everywhere the memory keeps it, history included.

        For a value that should never have been stored, such as a password. Unlike
        a retraction, which keeps the value as history, every version of each
        belief in the slot (only those holding ``value``, or in ``context``, when
        given) has its value replaced with ``PURGED``: in the version rows, their
        sources' quotes, the observations that told it, the search index and the
        embeddings cache. Reasons, questions and links that mention it are blanked
        too. Beliefs that were still live become rejected, so the slot no longer
        answers with them, and the log records that a purge happened, when and on
        which slot, without the value. Afterwards the database is rebuilt so no
        old copy of the text is left in its files.

        With ``dry_run`` nothing changes; the result says what would be purged.
        Results never include the value itself, only a masked hint of it.
        """
        with self._lock:
            s, a, note = self._resolve(subject, attribute, project)
            if note:
                raise ValueError(note)
            versions = self._purge_targets(s, a, value, context)
            ids = list(dict.fromkeys(v.belief_id for v in versions))
            project_name, bare = split_scope(s)
            what = f"{bare}.{a}" + (f" in project '{project_name}'" if project_name else "")
            if not versions:
                which = f" holding '{sensitive.mask(value)}'" if value else ""
                where = f" in context '{context}'" if context else ""
                raise ValueError(f"Nothing to purge: no value of {what}{which}{where}.")
            latest = {v.belief_id: v for v in versions}
            result = {
                "subject": bare, "attribute": a, "project": project_name,
                "beliefs": [{"belief_id": b, "context": latest[b].context,
                             "status": latest[b].status.value,
                             "versions": sum(v.belief_id == b for v in versions),
                             "value": sensitive.mask(latest[b].value)} for b in ids],
                "versions": len(versions), "dry_run": dry_run}
            if dry_run:
                return result
            try:
                result.update(self._purge(s, a, versions, ids, at))
                self.store.commit()
            except Exception:
                self.store.rollback()
                raise
            result["compacted"] = self.store.compact()
            if not result["compacted"]:
                result["note"] = ("Another program has the memory open, so SQLite's write-ahead "
                                  "log may still hold the old value until it closes.")
            return result

    def _purge_targets(self, s: str, a: str, value: Optional[str],
                       context: Optional[str]) -> list[Belief]:
        """Every version of the beliefs to purge: in the slot, holding ``value`` and in
        ``context`` when given, and not purged already. A belief's versions under other
        names (before an alias moved it) are included."""
        rows = self.store.rows_for_slot_all_versions(s, a)
        if context is not None:
            ctx = normalize_context(context)
            rows = [r for r in rows if r.context == ctx]
        if value is not None:
            vn = normalize_value(value, a)
            rows = [r for r in rows if r.value == value or r.value_norm == vn]
        out: list[Belief] = []
        for b in dict.fromkeys(r.belief_id for r in rows):
            versions = self.store.versions(b)
            if any(v.value != PURGED for v in versions):
                out += versions
        return out

    def _purge(self, s: str, a: str, versions: list[Belief], ids: list[str],
               at: Optional[str]) -> dict:
        T = max(to_ts(at) or now_ts(), self.store.get_meta("clock") or "")
        purged = set(ids)
        values = {v.value for v in versions} - {PURGED}
        quotes = {x["quote"] for v in versions for x in v.sources if x.get("quote")} - {PURGED}
        told = ({v.observation_id for v in versions}
                | {x.get("observation_id") for v in versions for x in v.sources}
                | self.store.observations_about(ids)) - {None}
        live = [r for r in (self.store.active_row(b) for b in ids) if r and r.status in LIVE_STATUSES]

        texts = sorted(values | quotes, key=len, reverse=True)

        def scrub(text: str) -> str:
            for t in texts:
                text = text.replace(f"'{t}'", f"'{PURGED}'")
                if len(t) >= PURGE_BARE_MIN:
                    text = text.replace(t, PURGED)
            return text

        project, bare = split_scope(s)
        contexts = sorted({v.context for v in versions if v.subject_norm == s})
        oid = self.store.insert_observation(
            {"purge": {"subject": bare, "attribute": a, "project": project, "contexts": contexts,
                       "beliefs": ids}}, "user", T)
        self.store.overwrite_values(versions, PURGED, scrub)
        self.store.scrub_text(scrub, told, PURGED)
        self.store.forget_embeddings(values)

        reason = "Purged on request: its value was removed from memory, history included."
        for r in live:
            self._write_version(VersionChange(r.belief_id, reason, status=Status.REJECTED),
                                T, oid, Action.PURGE.value, None)
        settled = self._settle_after_purge(purged, T, oid)
        stale: list[str] = []
        for r in live:
            if r.status == Status.CURRENT:
                stale += self._cascade(r.subject_norm, r.attribute_norm, r.context, T, oid,
                                       f"{r.subject}.{r.attribute} was purged", set(purged))
        affected = list(dict.fromkeys(ids + settled + stale))
        self.store.finish_observation(oid, Action.PURGE.value,
                                      f"Purged {len(ids)} belief(s) of {bare}.{a} "
                                      f"({len(versions)} versions).", None, affected)
        self.store.set_meta("clock", T)
        return {"observation_id": oid, "purged_at": T, "settled": settled, "stale": stale}

    def _settle_after_purge(self, purged: set[str], T: str, oid: int) -> list[str]:
        """Take purged beliefs out of open questions. A question left with one option
        closes, and that option, no longer disputed by anything, becomes current."""
        settled: list[str] = []
        for q in self.store.list_questions("open"):
            if not purged & set(q["belief_ids"]):
                continue
            rest = [b for b in q["belief_ids"] if b not in purged
                    and (r := self.store.active_row(b)) and r.status in LIVE_STATUSES]
            if len(rest) >= 2:
                self.store.update_question(q["id"], rest, q["question"])
                continue
            self.store.close_question(q["id"], T, "the other option was purged")
            for b in rest:
                if self.store.active_row(b).status == Status.DISPUTED:
                    self._write_version(VersionChange(
                        b, "The value it was disputed with was purged.", status=Status.CURRENT),
                        T, oid, Action.RESOLVE.value, None)
                    settled.append(b)
        return settled

    # -------------------------------------------------------------- disputes
    @_locked
    def questions(self, status: Optional[str] = None, project: Optional[str] = None) -> list[dict]:
        """Questions, each with its options. With a project: that project's first, then
        global ones; other projects' questions are left out."""
        out = self.store.list_questions(status)
        for q in out:
            q["project"], q["subject"] = split_scope(q["subject_norm"])
            q["options"] = [r.to_dict() for r in (self.store.active_row(b) for b in q["belief_ids"]) if r]
        if project is not None:
            p = normalize_project(project)
            out = sorted((q for q in out if q["project"] in (p, "")), key=lambda q: q["project"] != p)
        return out

    @_locked
    def attention(self, project: Optional[str] = None) -> dict:
        """What needs a person before the memory can be relied on: open questions and
        stale facts, for one project (and global facts) or everywhere."""
        p = normalize_project(project) if project is not None else None
        stale = [{"subject": r.subject, "attribute": r.attribute, "value": r.value,
                  "context": r.context, "project": r.project, "reason": r.reason}
                 for r in self.store.rows_at(None) if r.status == Status.STALE
                 and (p is None or r.project in (p, ""))]
        stale.sort(key=lambda x: x["project"] != p)
        return {"project": p, "questions": self.questions("open", project), "stale": stale}

    @_locked
    def review(self, project: Optional[str] = None,
               unconfirmed_days: float = REVIEW_AFTER_DAYS) -> dict:
        """Housekeeping waiting for a person, gathered so it can be gone through in a sitting.

        It only reads. Each item is answered with the operations an agent uses, and
        only with the person's answer: ``add_alias`` for attributes that look like
        two names for one thing, ``set_multi_valued`` for attributes whose disputes
        look like several values holding at once, ``resolve_question`` for open
        questions (oldest first), and storing a fact again or retracting it for
        stale facts and for current facts nobody has confirmed in
        ``unconfirmed_days``, and ``set_trust`` for sources whose learned trust has
        drifted far from where it was set or started (``trust``): at the learned value
        to keep it, or at the anchor to undo it. A fact read from a file that hasn't
        changed counts as confirmed, since the file still says what it said.
        Suggestions the person turned down (``decline_review``) aren't raised again;
        a source's trust comes up again once it has moved on by another tenth. With a
        project, its own items and global ones; without, everything. Sources belong to
        no project, so they are raised either way.
        """
        p = normalize_project(project) if project is not None else None
        rows = [r for r in self.store.rows_at(None) if p is None or r.project in (p, "")]
        declined = set(json.loads(self.store.get_meta("review_declined") or "[]"))
        questions = sorted(self.questions("open", project), key=lambda q: (q["created_at"], q["id"]))
        now = max(now_ts(), self.store.get_meta("clock") or "")
        hashes: dict[str, Optional[str]] = {}

        def unchanged_file(r: Belief) -> bool:
            reads = files.latest_reads(r.sources)
            for path in reads:
                if path not in hashes:
                    hashes[path] = files.fingerprint(path)
            return bool(reads) and all(hashes[path] == h for path, h in reads.items())

        stale = [self._review_fact(r) for r in rows if r.status == Status.STALE]
        old = [self._review_fact(r) for r in rows if r.status == Status.CURRENT
               and days_between(r.last_confirmed, now) > unconfirmed_days and not unchanged_file(r)]
        for facts in (stale, old):
            facts.sort(key=lambda f: f["last_confirmed"])
        trust = [{"key": f"trust:{s['name']}:{s['trust']:.1f}", **s} for s in self.sources()
                 if s.get("drifted") and f"trust:{s['name']}:{s['trust']:.1f}" not in declined]
        return {"project": p,
                "subject_aliases": self._subject_alias_suggestions(rows, declined),
                "aliases": self._alias_suggestions(rows, declined),
                "multi_valued": self._multi_valued_suggestions(questions, declined),
                "questions": questions, "stale": stale, "unconfirmed": old,
                "trust": trust, "unconfirmed_days": unconfirmed_days}

    def decline_review(self, key: str) -> None:
        """The person turned down a review suggestion (by its ``key``); don't raise it again."""
        with self._lock:
            declined = json.loads(self.store.get_meta("review_declined") or "[]")
            if key not in declined:
                self.store.set_meta("review_declined", json.dumps(declined + [key]))
                self.store.commit()

    @staticmethod
    def _review_fact(r: Belief) -> dict:
        sources = list(dict.fromkeys((x["source"], x.get("origin", "")) for x in r.sources))
        return {"belief_id": r.belief_id, "subject": split_scope(r.subject_norm)[1],
                "attribute": r.attribute_norm, "value": r.value, "context": r.context,
                "project": r.project, "reason": r.reason, "last_confirmed": r.last_confirmed,
                "sources": [{"source": s, "origin": o} for s, o in sources],
                "files": list(files.latest_reads(r.sources))}

    @staticmethod
    def _first_told(rows: list[Belief], key) -> dict:
        """When each name (``key`` of a row) was first told, so the earlier name is the canonical one."""
        first: dict = {}
        for r in rows:
            told = min((x["learned_at"] for x in r.sources if x.get("learned_at")), default=r.recorded_at)
            k = key(r)
            first[k] = min(first.get(k, told), told)
        return first

    def _alias_suggestions(self, rows: list[Belief], declined: set[str]) -> list[dict]:
        """Pairs of attribute names that look like two names for one thing.

        The same likeness as when a fact opens a new attribute (``similar_attributes``),
        checked across everything already stored: between the attributes of one
        subject, and between names no subject has both of, with the stricter test
        for names on other subjects. The name first used is the canonical one, so
        the later name becomes its alias.
        """
        live: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        first = self._first_told(rows, lambda r: r.attribute_norm)
        for r in rows:
            if r.status in LIVE_STATUSES and r.value not in live[r.subject_norm][r.attribute_norm]:
                live[r.subject_norm][r.attribute_norm].append(r.value)
        values: dict[str, list[str]] = defaultdict(list)
        together: set[tuple[str, str]] = set()
        for attrs in live.values():
            together |= {(a, b) for a in attrs for b in attrs}
            for a, vs in attrs.items():
                values[a] += [v for v in vs if v not in values[a]]
        order = lambda pair: tuple(sorted(pair, key=lambda x: (first[x], x)))
        pairs = {order((a, b)) for attrs in live.values() for a, vs in attrs.items() for v in vs
                 for b in similar_attributes(a, v, attrs)}
        pairs |= {order((a, b)) for a, vs in values.items() for v in vs
                  for b in similar_attributes(a, v, {k for k in values if (a, k) not in together},
                                              elsewhere=values)}
        out: list[dict] = []
        for canonical, alias in sorted(pairs, key=lambda x: (first[x[1]], x)):
            key = f"alias:{alias}:{canonical}"
            if key in declined or f"alias:{canonical}:{alias}" in declined:
                continue
            subjects = []
            for s, attrs in sorted(live.items()):
                if alias in attrs or canonical in attrs:
                    project, subject = split_scope(s)
                    subjects.append({"subject": subject, "project": project,
                                     "alias_values": attrs.get(alias, []),
                                     "canonical_values": attrs.get(canonical, [])})
            out.append({"key": key, "alias": alias, "canonical": canonical, "subjects": subjects})
        return out

    def _subject_alias_suggestions(self, rows: list[Belief], declined: set[str]) -> list[dict]:
        """Pairs of subjects that look like two names for one thing (``similar_subjects``).

        Subjects are compared within a project and with global ones, as when a fact
        opens a new subject. The name first used is the canonical one.
        """
        first = self._first_told(rows, lambda r: split_scope(r.subject_norm)[1])
        live: dict[str, dict[str, dict[str, list[str]]]] = defaultdict(lambda: defaultdict(dict))
        for r in rows:
            if r.status in LIVE_STATUSES:
                project, name = split_scope(r.subject_norm)
                facts = live[project][name].setdefault(r.attribute_norm, [])
                if r.value not in facts:
                    facts.append(r.value)
        found: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
        for project, names in live.items():
            reach = set(names) | set(live.get("", {}))
            for name in names:
                for other in similar_subjects(name, reach):
                    canonical, alias = sorted((name, other), key=lambda x: (first[x], x))
                    places = {(project, name)} | {(p, other) for p in (project, "") if other in live.get(p, {})}
                    found[(alias, canonical)] |= places
        out: list[dict] = []
        for (alias, canonical), places in sorted(found.items(), key=lambda x: (first[x[0][0]], x[0])):
            key = f"subject_alias:{alias}:{canonical}"
            if key in declined or f"subject_alias:{canonical}:{alias}" in declined:
                continue
            out.append({"key": key, "alias": alias, "canonical": canonical, "subjects": [
                {"subject": n, "project": p, "attributes": dict(list(live[p][n].items())[:5])}
                for p, n in sorted(places, key=lambda x: (x[1] != alias, x[0], x[1]))]})
        return out

    def _multi_valued_suggestions(self, questions: list[dict], declined: set[str]) -> list[dict]:
        """Attributes in open disputes whose name reads as a list of things ("services",
        "members"), so the disputed values may all hold at once."""
        out: dict[str, dict] = {}
        for q in questions:
            a = q["attribute_norm"]
            if (self.store.is_multi_valued(a) or f"multi_valued:{a}" in declined
                    or not _PLURAL.search(a.rsplit("_", 1)[-1])):
                continue
            item = out.setdefault(a, {"key": f"multi_valued:{a}", "attribute": a, "questions": []})
            item["questions"].append({"id": q["id"], "subject": q["subject"], "project": q["project"],
                                      "values": [o["value"] for o in q["options"]]})
        return list(out.values())

    def resolve_question(self, qid: int, belief_id: str, mode: str = "correct",
                         at: Optional[str] = None, note: str = "") -> dict:
        """A person answers an open question.

        mode="correct": the other values were simply wrong -> rejected.
        mode="changed": the other values were true earlier -> historical.
        """
        if mode not in ("correct", "changed"):
            raise ValueError("mode must be 'correct' or 'changed'")
        with self._lock:
            try:
                q = self.store.get_question(qid)
                if q is None or q["status"] != "open":
                    raise ValueError(f"question {qid} is not open")
                ids = json.loads(q["belief_ids"])
                if belief_id not in ids:
                    raise ValueError(f"{belief_id} is not an option of question {qid}")
                T = max(to_ts(at) or now_ts(), self.store.get_meta("clock") or "")
                oid = self.store.insert_observation(
                    {"resolve_question": qid, "chosen": belief_id, "mode": mode, "note": note},
                    "user", T)
                winner = self.store.active_row(belief_id)
                keep_hist = winner.status == Status.HISTORICAL
                self._write_version(VersionChange(
                    belief_id, f"Chosen by user when resolving question #{qid}. {note}".strip(),
                    status=Status.HISTORICAL if keep_hist else Status.CURRENT), T, oid, "resolve", None)
                losers = []
                for other in ids:
                    if other == belief_id:
                        continue
                    row = self.store.active_row(other)
                    if row is None or row.status == Status.REJECTED:
                        continue
                    if mode == "changed":
                        ch = VersionChange(other, f"User resolution #{qid}: was true before '{winner.value}'.",
                                           status=Status.HISTORICAL, valid_to=winner.valid_from)
                    else:
                        ch = VersionChange(other, f"User resolution #{qid}: '{winner.value}' is correct.",
                                           status=Status.REJECTED)
                    self._write_version(ch, T, oid, "resolve", None)
                    losers.append(row)
                # A person's answer is the strongest evidence of who was right: the
                # chosen value's sources did well, and with "correct" the others' did
                # badly. With "changed" the others were true before, so it is no mark
                # against them.
                for s in track_record.own_claims(winner.sources):
                    self._learn(s, "answer_won", belief_id, T, oid,
                                f"the user chose its {winner.subject}.{winner.attribute} claim "
                                f"({belief_id}) in question #{qid}")
                if mode == "correct":
                    for row in losers:
                        for s in track_record.own_claims(row.sources):
                            self._learn(s, "answer_lost", row.belief_id, T, oid,
                                        f"the user turned down its {row.subject}.{row.attribute} "
                                        f"claim ({row.belief_id}) in question #{qid}")
                self.store.close_question(qid, T, f"user chose {belief_id} ({mode})")
                reason = f"Question #{qid} resolved by user: '{winner.value}' ({mode})."
                self.store.finish_observation(oid, Action.RESOLVE.value, reason, belief_id,
                                              [r.belief_id for r in losers])
                self.store.set_meta("clock", T)
                self.store.commit()
                return {"question_id": qid, "action": "resolve", "reason": reason,
                        "belief": self.store.active_row(belief_id).to_dict()}
            except Exception:
                self.store.rollback()
                raise

    # --------------------------------------------------------------- queries
    def _pick_context(self, rows: list[Belief], context: Optional[str]) -> tuple[list[Belief], str, list[Belief]]:
        """Context-aware selection. Returns (chosen rows, note, rows from other contexts)."""
        if context is not None:
            ctx = normalize_context(context)
            exact = [r for r in rows if r.context == ctx]
            others = [r for r in rows if r.context != ctx]
            if exact or not ctx:
                return exact, "", others
            glob = [r for r in rows if r.context == ""]
            if glob:
                return glob, f"No value specific to '{ctx}'; using the global value.", others
            return [], f"No value for context '{ctx}'.", others
        glob = [r for r in rows if r.context == ""]
        others = [r for r in rows if r.context != ""]
        if glob:
            return glob, "", others
        ctxs = {r.context for r in rows}
        if len(ctxs) == 1:
            return rows, "", []
        return [], "", rows  # value depends on context; caller reports alternatives

    def _answer(self, subject: str, attribute: str, rows: list[Belief], context: Optional[str],
                mode: str, s_norm: str, a_norm: str, extra: Optional[dict] = None,
                scheduled: Optional[list[Belief]] = None, note: str = "") -> dict:
        chosen, ctx_note, others = self._pick_context(rows, context)
        note = " ".join(x for x in (note, ctx_note) if x)
        upcoming = sorted(self._pick_context(scheduled or [], context)[0], key=lambda b: b.valid_from)
        if upcoming:
            when = "; ".join(f"to '{b.value}' on {b.valid_from[:10]} ({', '.join(x['source'] for x in b.sources)})"
                             for b in upcoming)
            note = (note + " " if note else "") + f"Scheduled to change {when}."
        ans = {"subject": subject, "attribute": attribute, "project": split_scope(s_norm)[0],
               "subject_norm": s_norm, "attribute_norm": a_norm, "context": context, "mode": mode,
               "note": note,
               "scheduled": [{"belief_id": b.belief_id, "value": b.value, "valid_from": b.valid_from,
                              "confidence": b.confidence, "sources": [x["source"] for x in b.sources]}
                             for b in upcoming]}
        ans.update(extra or {})
        if not chosen and others:
            ans.update(status="context_dependent", value=None,
                       values=sorted({r.value for r in others}),
                       note=note or "The value depends on context; specify one.",
                       beliefs=[], alternatives=[r.to_dict() for r in others], question=None)
            return ans
        chosen.sort(key=lambda b: (_STATUS_RANK[b.status], -b.confidence))
        values = list(dict.fromkeys(b.value for b in chosen))
        norm_values = {b.value_norm for b in chosen}
        multi = self.store.is_multi_valued(a_norm)
        if not chosen:
            status = "none"
        elif any(b.status == Status.DISPUTED for b in chosen) or (len(norm_values) > 1 and not multi):
            status = "disputed"
        else:
            status = chosen[0].status.value
        q = None
        if status == "disputed" and mode == "current":
            row = self.store.open_question_for(s_norm, a_norm, chosen[0].context)
            q = {"id": row["id"], "question": row["question"]} if row else None
        ans.update(
            status=status, multi_valued=multi,
            # Several values of a multi-valued attribute are all the answer.
            value=None if status in ("none", "disputed") else (
                ", ".join(values) if multi else chosen[0].value),
            values=values,
            confidence=chosen[0].confidence if chosen else None,
            beliefs=[b.to_dict() for b in chosen],
            alternatives=[r.to_dict() for r in others if r.status in LIVE_STATUSES],
            question=q)
        if status == "stale":
            ans["note"] = (note + " " if note else "") + "A dependency changed; re-confirm before relying on this."
        return ans

    @_locked
    def current(self, subject: str, attribute: str, context: Optional[str] = None,
                project: Optional[str] = None) -> dict:
        """What is true now. With a project, its own value first, else the global one."""
        s, a, note = self._resolve(subject, attribute, project)
        return self._current_at(s, a, subject, attribute, context, note)

    def _current_at(self, s: str, a: str, subject: str, attribute: str, context: Optional[str],
                    note: str = "", history: bool = True) -> dict:
        held = self.store.rows_at(None, s, a)
        # Never earlier than the last observation, so data dated ahead of the
        # wall clock (demos, tests) does not all look scheduled.
        now = max(now_ts(), self.store.get_meta("clock") or "")
        rows, scheduled = _in_force([r for r in held if r.status in LIVE_STATUSES], held, now)
        ans = self._answer(subject, attribute, rows, context, "current", s, a,
                           scheduled=scheduled, note=note)
        if history:
            ans["history"] = self._slot_history(s, a)
        return ans

    @_locked
    def as_of(self, subject: str, attribute: str, when: str, context: Optional[str] = None,
              project: Optional[str] = None) -> dict:
        """Valid time: what was true on ``when``, according to everything known now."""
        s, a, note = self._resolve(subject, attribute, project)
        w = to_ts(when)
        rows = [r for r in self.store.rows_at(None, s, a)
                if r.status != Status.REJECTED and _contains(r, w)]
        return self._answer(subject, attribute, rows, context, "as_of", s, a, {"as_of": w}, note=note)

    @_locked
    def believed_at(self, subject: str, attribute: str, at: str, context: Optional[str] = None,
                    valid_at: Optional[str] = None, project: Optional[str] = None) -> dict:
        """Transaction time: what the memory would have answered at moment ``at``.

        With ``valid_at`` it is fully bitemporal: "on ``at``, what did we think
        was true on ``valid_at``?"
        """
        s, a, note = self._resolve(subject, attribute, project)
        return self._believed_at(s, a, subject, attribute, at, context, valid_at, note)

    def _believed_at(self, s: str, a: str, subject: str, attribute: str, at: str,
                     context: Optional[str], valid_at: Optional[str] = None, note: str = "") -> dict:
        t = to_ts(at)
        held = self.store.rows_at(t, s, a)
        scheduled: list[Belief] = []
        if valid_at:
            v = to_ts(valid_at)
            rows = [r for r in held if r.status != Status.REJECTED and _contains(r, v)]
        else:
            rows, scheduled = _in_force([r for r in held if r.status in LIVE_STATUSES], held, t)
        return self._answer(subject, attribute, rows, context, "believed_at", s, a,
                            {"at": t, "valid_at": to_ts(valid_at)}, scheduled=scheduled, note=note)

    @_locked
    def subject(self, subject: str, context: Optional[str] = None,
                project: Optional[str] = None) -> list[dict]:
        """Everything currently known about a subject, one answer per attribute.

        With a project, its own facts come first and global facts fill in the rest.
        A fact that others depend on lists them under ``dependents``, as recall
        does, leaving out the subject's own facts, which are answered here already.
        """
        g, _ = self._norm_slot(subject, None)
        p = normalize_project(project)
        s, _, _ = self._resolve(subject, None, project)
        slots = [scoped(g, p), g] if p else [s]
        attrs: dict[str, tuple[str, str]] = {}
        for slot in dict.fromkeys(slots):
            for r in self.store.rows_at(None, slot):
                attrs.setdefault(r.attribute_norm, (slot, r.attribute))
        own = {(slot, a) for a, (slot, _) in attrs.items()}
        out = []
        for a, (slot, attr) in attrs.items():
            ans = self._current_at(slot, a, subject, attr, context)
            dependents = self._dependents(ans, None, skip=own)
            if dependents:
                ans["dependents"] = dependents
            out.append(ans)
        return out

    @_locked
    def recall(self, query: str, context: Optional[str] = None, at: Optional[str] = None,
               limit: int = 5, project: Optional[str] = None) -> list[dict]:
        """Context-aware retrieval: keyword search, plus search by meaning with an embedder.

        The full-text index finds the facts that share a word with the query;
        each is scored by token overlap (subject words count most) and boosted
        in the requested context. With a project, its facts rank first, global
        facts next and other projects' facts last. With an embedder, every live
        slot is also ranked by how similar its description is to the query, and
        the two rankings are merged.

        Results are compact: what each fact is, its value and status, answered
        as current_value would, or believed_at when replaying a past moment.
        History, sources and reasons are left to current_value and subject.
        A fact that others depend on lists them, one level deep, under
        ``dependents``, unless they are results of their own.
        """
        stop = {"what", "is", "the", "of", "a", "an", "does", "do", "which", "on", "in", "for",
                "run", "runs", "use", "uses", "who", "how", "are", "s", "now", "currently"}
        q = {t for t in re.findall(r"[a-z0-9]+", query.lower()) if t not in stop}
        ctx = normalize_context(context) if context else None
        here = normalize_project(project) if project else None
        t = to_ts(at) if at else None
        slots: dict[tuple, float] = {}
        names: dict[tuple, tuple] = {}
        for r in self.store.search(q, t):
            key = (r["subject_norm"], r["attribute_norm"])
            names.setdefault(key, (r["subject"], r["attribute"]))
            proj, bare = split_scope(r["subject_norm"])
            subj = set(bare.split("-"))
            attr = set(r["attribute_norm"].split("_"))
            val = set(r["value_norm"].split())
            score = (2.0 * len(q & subj) + 1.5 * len(q & attr) + 1.0 * len(q & val)
                     + 1.0 * len(q & set(proj.split("-")) - {""}))
            if score == 0:
                continue
            if ctx is not None:
                score += 1.0 if r["context"] == ctx else (-0.5 if r["context"] else 0.0)
            if here is not None:
                score += 1.5 if proj == here else (0.0 if not proj else -1.5)
            if score > slots.get(key, 0):
                slots[key] = score
                names[key] = (r["subject"], r["attribute"])
        ranked = sorted(slots, key=lambda k: -slots[k])
        if self.embedder:
            live, values = self._live_slots(t)
            similarity = self._similarity(query, live, values)
            if similarity:
                names = {**live, **names}
                by_meaning = sorted(similarity, key=lambda k: -similarity[k])[:max(limit * 2, 10)]
                ranked = fuse(ranked, by_meaning)
        out = []
        found = set(ranked[:limit])
        for key in ranked[:limit]:
            subj, attr = names[key]
            s_norm, a_norm = key
            ans = (self._believed_at(s_norm, a_norm, subj, attr, at, context) if at
                   else self._current_at(s_norm, a_norm, subj, attr, context, history=False))
            fact = _compact(ans)
            dependents = self._dependents(ans, t, skip=found)
            if dependents:
                fact["dependents"] = dependents
            out.append(fact)
        return out

    def _dependents(self, ans: dict, at: Optional[str], skip: set = frozenset()) -> list[dict]:
        """Facts that depend directly on the value an answer gives, as the memory held them at ``at``.

        Dependencies point at a slot in one context, so these are the dependents
        of the contexts the answer's value came from (every context, when the
        value depends on context). Each is compact: which fact, its value and
        status, which is "stale" when what it depends on changed since. Only
        facts still in force are listed, and none whose slot is in ``skip``,
        such as another recall result.
        """
        beliefs = ans["beliefs"] or ans.get("alternatives") or []
        out, seen = [], set()
        for ctx in dict.fromkeys(b["context"] for b in beliefs):
            for dep_id in self.store.dependents_of(ans["subject_norm"], ans["attribute_norm"], ctx, at):
                if dep_id in seen:
                    continue
                seen.add(dep_id)
                row = self.store.row_at(dep_id, at)
                if (row is None or row.status not in LIVE_STATUSES
                        or (row.subject_norm, row.attribute_norm) in skip):
                    continue
                proj, bare = split_scope(row.subject_norm)
                out.append({"subject": bare, "attribute": row.attribute_norm, "value": row.value,
                            "status": row.status.value, "context": row.context, "project": proj})
        return out

    @_locked
    def profile(self, project: Optional[str] = None, limit: int = PROFILE_SIZE,
                flagged: bool = True) -> list[dict]:
        """A short profile of the facts most likely to matter when work starts.

        It holds the project's own facts and the person's global ones (their
        machines, their preferences), each ranked by when a source last
        confirmed it. Neither kind crowds out the other: global facts get half
        the lines, and each kind takes the lines the other leaves unused. A
        global fact that the project holds its own value for is left out, as
        reads would answer with the project's value. Each fact is answered per
        context, in the same compact form as recall, project facts first.
        With ``flagged`` False, stale and disputed facts are left out, for
        callers that list them already, as the session-start hook does.
        """
        p = normalize_project(project) if project else ""
        latest: dict[tuple, str] = {}
        names: dict[tuple, tuple] = {}
        for r in self.store.rows_at(None):
            if r.status not in LIVE_STATUSES or r.project not in (p, ""):
                continue
            key = (r.subject_norm, r.attribute_norm, r.context)
            latest[key] = max(latest.get(key, ""), r.last_confirmed)
            names.setdefault(key, (r.subject, r.attribute))
        own = {(split_scope(k[0])[1], k[1], k[2]) for k in latest if split_scope(k[0])[0]}

        def pick(keys: list[tuple]) -> list[dict]:
            out = []
            for s, a, ctx in sorted(keys, key=lambda k: latest[k], reverse=True):
                if len(out) == limit:
                    break
                ans = _compact(self._current_at(s, a, *names[(s, a, ctx)], ctx, history=False))
                if ans["status"] in ("none", "context_dependent"):
                    continue  # nothing in force yet, such as a change scheduled for later
                if not flagged and ans["status"] in ("stale", "disputed"):
                    continue
                out.append(ans)
            return out

        mine = pick([k for k in latest if split_scope(k[0])[0]])
        everyone = pick([k for k in latest if not split_scope(k[0])[0]
                         and (k[0], k[1], k[2]) not in own])
        everyone = everyone[:max(limit // 2, limit - len(mine))]
        return mine[:limit - len(everyone)] + everyone

    def _live_slots(self, at: Optional[str]) -> tuple[dict, dict]:
        """Names and values of every live slot at ``at``, for ranking by meaning."""
        names: dict[tuple, tuple] = {}
        values: dict[tuple, list[str]] = defaultdict(list)
        for r in self.store.rows_at(at):
            if r.status not in LIVE_STATUSES:
                continue
            key = (r.subject_norm, r.attribute_norm)
            names.setdefault(key, (r.subject, r.attribute))
            if r.value not in values[key]:
                values[key].append(r.value)
        return names, values

    def _similarity(self, query: str, names: dict, values: dict) -> dict[tuple, float]:
        """Cosine similarity of the query to each slot's description, or {} if embedding fails.

        A slot is described as "server-a python version: 3.12". Descriptions are
        embedded once per model and cached, so a fact is only embedded again
        when its value changes.
        """
        model = self.embedder.name
        text = {k: f"{s} {a.replace('_', ' ')}: {', '.join(values[k])}" for k, (s, a) in names.items()}
        try:
            cached = self.store.embeddings(model, text.values())
            missing = [t for t in dict.fromkeys(text.values()) if t not in cached]
            if missing:
                fresh = dict(zip(missing, self.embedder.embed(missing, "document")))
                self.store.put_embeddings(model, fresh)
                self.store.commit()
                cached.update(fresh)
            qv = self.embedder.embed([query], "query")[0]
        except Exception as e:  # a provider outage must not break recall
            log.warning("embedding failed, using keyword recall only: %s", e)
            self.store.rollback()
            return {}
        return {k: cosine(qv, cached[t]) for k, t in text.items()}

    # ------------------------------------------------------ history & graph
    def _slot_history(self, s: str, a: str) -> list[dict]:
        """Latest version of every belief ever held in the slot (incl. rejected), oldest first."""
        latest: dict[str, Belief] = {}
        for r in self.store.rows_for_slot_all_versions(s, a):
            latest[r.belief_id] = r
        return [{"belief_id": b.belief_id, "value": b.value, "context": b.context,
                 "status": b.status.value, "valid_from": b.valid_from, "valid_to": b.valid_to,
                 "confidence": b.confidence, "sources": [x["source"] for x in b.sources],
                 "reason": b.reason} for b in latest.values()]

    @_locked
    def slot_versions(self, subject: str, attribute: str, project: Optional[str] = None) -> dict:
        """Every version of every belief in a slot - the data for the bitemporal timeline."""
        s, a, _ = self._resolve(subject, attribute, project)
        rows = self.store.rows_for_slot_all_versions(s, a)
        ids = {r.belief_id for r in rows}
        return {"subject": subject, "attribute": attribute, "project": split_scope(s)[0],
                "subject_norm": s, "attribute_norm": a,
                "versions": [r.to_dict() for r in rows],
                "links": self.store.links_for(ids),
                "questions": [q for q in self.store.list_questions() if q["subject_norm"] == s
                              and q["attribute_norm"] == a]}

    @_locked
    def belief(self, belief_id: str) -> dict:
        versions = self.store.versions(belief_id)
        if not versions:
            raise KeyError(belief_id)
        return {"belief_id": belief_id, "versions": [v.to_dict() for v in versions],
                "links": self.store.links_for([belief_id]),
                "depends_on": self.store.dependencies_of(belief_id),
                "dependents": [d for d in self.store.all_dependencies()
                               if d["on_subject_norm"] == versions[-1].subject_norm
                               and d["on_attribute_norm"] == versions[-1].attribute_norm
                               and d["on_context"] == versions[-1].context]}

    @_locked
    def snapshot(self, at: Optional[str] = None) -> dict:
        """The memory graph as it stood at transaction time ``at`` (None = now)."""
        t = to_ts(at) if at else None
        rows = self.store.rows_at(t)
        ids = {r.belief_id for r in rows}
        nodes, edges = [], []
        seen_subjects = set()
        by_slot: dict[tuple, list[Belief]] = defaultdict(list)
        for r in rows:
            by_slot[(r.subject_norm, r.attribute_norm, r.context)].append(r)
            if r.subject_norm not in seen_subjects:
                seen_subjects.add(r.subject_norm)
                label = f"{r.subject} ({r.project})" if r.project else r.subject
                nodes.append({"id": "s:" + r.subject_norm, "type": "subject", "label": label,
                              "project": r.project})
            nodes.append({"id": r.belief_id, "type": "belief", "parent": "s:" + r.subject_norm,
                          "label": f"{r.attribute}{'@' + r.context if r.context else ''}: {r.value}",
                          "subject": r.subject, "attribute": r.attribute, "value": r.value,
                          "project": r.project, "context": r.context, "status": r.status.value, "confidence": r.confidence,
                          "version": r.version, "valid_from": r.valid_from, "valid_to": r.valid_to,
                          "recorded_at": r.recorded_at, "reason": r.reason,
                          "sources": [x["source"] for x in r.sources]})
            edges.append({"source": "s:" + r.subject_norm, "target": r.belief_id, "kind": "has"})
        for l in self.store.links_for(ids, t):
            if l["from_belief"] in ids and l["to_belief"] in ids and l["from_belief"] != l["to_belief"]:
                edges.append({"source": l["from_belief"], "target": l["to_belief"], "kind": l["kind"],
                              "reason": l["reason"]})
        for d in self.store.all_dependencies(t):
            if d["dependent_belief"] not in ids:
                continue
            targets = by_slot.get((d["on_subject_norm"], d["on_attribute_norm"], d["on_context"]), [])
            live = [b for b in targets if b.status in LIVE_STATUSES] or targets[-1:]
            for b in live:
                edges.append({"source": d["dependent_belief"], "target": b.belief_id, "kind": "depends_on"})
        counts = defaultdict(int)
        for r in rows:
            counts[r.status.value] += 1
        questions = [q for q in self.store.list_questions()
                     if t is None or q["created_at"] <= t]
        for q in questions:  # show the question state as of `at`
            q["project"], q["subject"] = split_scope(q["subject_norm"])
            if t is not None and q["resolved_at"] and q["resolved_at"] > t:
                q["status"] = "open"
        return {"at": t, "nodes": nodes, "edges": edges, "counts": dict(counts),
                "questions": questions, "projects": sorted({r.project for r in rows} - {""})}

    @_locked
    def log(self, limit: int = 500) -> list[dict]:
        return self.store.list_observations(limit)

    @_locked
    def timeline(self) -> list[str]:
        """Distinct transaction times - the stops of the replay slider."""
        return self.store.transaction_times()

    @_locked
    def sources(self) -> list[dict]:
        """Known sources, most trusted first: the trust each has now, the anchor it learned
        from (``anchored_by`` "set" by the user, or "start" when the memory first saw
        it), how far it has moved since (``drift``), and the outcomes it moved with
        (``record``). A source that has moved at least ``trust.DRIFT_NOTICE`` carries a
        ``drifted`` sentence saying so."""
        records = self.store.trust_records()
        out = []
        for s in self.store.list_sources():
            anchor = s["trust"] if s["anchor"] is None else s["anchor"]
            item = {"name": s["name"], "trust": s["trust"], "description": s["description"],
                    "anchor": anchor, "anchored_by": s["anchored_by"], "anchored_at": s["anchored_at"],
                    "drift": round(s["trust"] - anchor, 4), "record": records.get(s["name"], {})}
            if abs(item["drift"]) >= track_record.DRIFT_NOTICE:
                item["drifted"] = track_record.drift_note(item)
            out.append(item)
        return out

    @_locked
    def source(self, name: str) -> dict:
        """One source as ``sources`` lists it, with ``history``: every change to its trust,
        oldest first, each with the trust before and after and why."""
        item = next((s for s in self.sources() if s["name"] == name), None)
        if item is None:
            raise ValueError(f"no source named '{name}'")
        keep = ("at", "event", "weight", "belief_id", "trust_before", "trust_after", "reason")
        return {**item, "history": [{k: e[k] for k in keep} for e in self.store.trust_events(name)]}
