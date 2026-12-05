"""The conflict engine: decides what a new observation does to memory.

``decide()`` is a *pure function*. It takes the new observation and the
beliefs already in the same (subject, attribute) slot, and returns a
``Decision``: a description of which beliefs to version, with which status,
which links to write, and why. It does no I/O, which keeps every rule
unit-testable and lets the memory apply decisions atomically.

Rules, in the order they are checked
------------------------------------
1. ``op == "retract"``                       -> RETRACT (and restore what it had superseded;
   a value other sources still back only loses this source's support, and a dispute
   left with one value settles on it)
2. no belief in the same context             -> ADD, or COEXIST if other contexts exist
3. the claim is about a closed past period   -> HISTORICAL (or reinforce/contest that history)
4. same value as a live belief               -> REINFORCE (may re-validate STALE, may settle a DISPUTE)
5. a less specific form of a live value      -> REINFORCE (consistent, keep the detail)
6. a more specific form of a live value      -> MODIFY
   (more detail of the same kind, like "3.12" -> "3.12.4"; a qualifier such as
   "3.12 (rolled back)" is a different value, see ``normalize.refines``)
   the attribute holds several values at once -> ADD alongside the others
   (and a closed period ending one of them -> that value becomes HISTORICAL)
7. live beliefs are already disputed         -> join the DISPUTE / REJECT / settle by authority
8. a different value. Is it a *change* or a *contradiction*?
   change if: the source states a later valid_from, or says the value changed
   (``kind="change"``), or the existing belief is STALE
       -> REPLACE (old -> historical)  unless the new source is much weaker -> DISPUTE
   correction if the source says the old value was wrong (``kind="correction"``),
   and otherwise both describe the same time, so trust decides:
       new much stronger -> REPLACE as correction (old -> rejected, it was never true)
       new much weaker   -> REJECT
       close             -> DISPUTE and open a question
   When the source says neither and the existing belief has not been confirmed
   for the attribute's freshness window (``freshness_window``), it may have
   changed or been wrong all along. A much
   stronger source replaces it as a change; a close one opens a question that
   asks which it was, rather than assuming.

"Much stronger/weaker" means a confidence gap of at least ``trust_margin``.
Confidence = source trust x the source's own certainty; repeated independent
confirmations combine with noisy-OR (see ``noisy_or``). Claims from one source,
or copied from one origin, count once (see ``combined_confidence``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .models import (LIVE_STATUSES, Action, Belief, LinkKind, Observation, Status,
                     days_between)
from .normalize import refines

NEW = "__new__"  # placeholder for the belief the decision creates


@dataclass
class EngineConfig:
    trust_margin: float = 0.25   # confidence gap needed to overrule instead of dispute
    freshness_days: float = 14   # older unconfirmed beliefs are assumed to have changed


def freshness_window(obs: Observation, cfg: EngineConfig) -> float:
    """Days after which an unconfirmed value may have changed: the attribute's own
    window when it has one, else the configured default."""
    return cfg.freshness_days if obs.freshness_days is None else obs.freshness_days


@dataclass
class NewBelief:
    status: Status
    valid_from: Optional[str]
    valid_to: Optional[str]


@dataclass
class VersionChange:
    """Write a new version of an existing belief. ``None`` fields are carried over."""
    belief_id: str
    reason: str
    status: Optional[Status] = None
    value: Optional[str] = None
    value_norm: Optional[str] = None
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    clear_valid_to: bool = False
    add_source: bool = False     # append this observation to the belief's sources
    drop_source: Optional[str] = None  # remove this source's entries (it withdrew its claim)


@dataclass
class Decision:
    action: Action
    reason: str
    new_belief: Optional[NewBelief] = None
    changes: list[VersionChange] = field(default_factory=list)
    # (kind, from_belief, to_belief, reason); NEW stands for the created belief.
    links: list[tuple[LinkKind, str, str, str]] = field(default_factory=list)
    open_question: Optional[str] = None      # text of the question to ask
    close_question: Optional[str] = None     # resolution text, if this settles a dispute
    # (belief ids left, new text) when the open question loses options but stays open
    restate_question: Optional[tuple[list[str], str]] = None
    slot_changed: bool = False               # the slot's answer changed -> cascade to dependents
    target: Optional[str] = None             # main existing belief acted on


def noisy_or(*confidences: float) -> float:
    """Combine independent confirmations: 1 - prod(1 - c).

    Two 0.5 sources give 0.75. Agreement raises confidence, but never past 1,
    and a single weak source cannot reach the level of a strong one.
    """
    p = 1.0
    for c in confidences:
        p *= (1.0 - max(0.0, min(1.0, c)))
    return round(1.0 - p, 4)


COPY_QUOTE_WORDS = 5  # identical quotes at least this long are treated as one origin


def origin_of(entry: dict) -> str:
    """What a source entry was copied from, if anything: its stated origin, or a long quote."""
    if entry.get("derived_from"):
        words = re.findall(r"[a-z0-9]+", entry["derived_from"].lower())
        return "from:" + " ".join(w for w in words if w not in ("the", "a", "an"))
    words = re.findall(r"[a-z0-9]+", (entry.get("quote") or "").lower())
    return "quote:" + " ".join(words) if len(words) >= COPY_QUOTE_WORDS else ""


def combined_confidence(sources: list[dict]) -> float:
    """Noisy-OR over *independent* claims.

    Entries from the same source, or with the same origin (an explicit
    ``derived_from`` or an identical quote of five or more words), form one
    group, and each group counts once, at its strongest. Five wiki pages
    repeating one sentence are one witness, not five.
    """
    parent = list(range(len(sources)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, s in enumerate(sources):
        for key in ("source:" + s["source"], origin_of(s)):
            if key == "":
                continue
            if key in first:
                parent[find(i)] = find(first[key])
            else:
                first[key] = i
    best: dict[int, float] = {}
    for i, s in enumerate(sources):
        c = s.get("trust", 0.5) * s.get("certainty", 1.0)
        g = find(i)
        best[g] = max(best.get(g, 0.0), c)
    return noisy_or(*best.values())


def source_entry(obs: Observation) -> dict:
    """How an observation is recorded among a belief's sources."""
    entry = {"source": obs.source, "trust": obs.trust, "certainty": obs.certainty,
             "learned_at": obs.learned_at, "observation_id": obs.observation_id,
             "quote": obs.quote}
    if obs.derived_from:
        entry["derived_from"] = obs.derived_from
    if obs.origin:
        entry["origin"] = obs.origin
    if obs.from_file:
        entry["file"], entry["file_sha256"] = obs.from_file, obs.file_sha256
    return entry


def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    """Do half-open valid-time intervals [from, to) overlap? None = unbounded."""
    lo_ok = a_to is None or b_from is None or b_from < a_to
    hi_ok = b_to is None or a_from is None or a_from < b_to
    return lo_ok and hi_ok


def _label(b: Belief) -> str:
    return f"'{b.value}' ({b.belief_id}, conf {b.confidence:.2f})"


def decide(obs: Observation, candidates: list[Belief], cfg: EngineConfig = EngineConfig()) -> Decision:
    """Decide what ``obs`` does, given the active beliefs in its (subject, attribute) slot."""
    if obs.op == "retract":
        return _retract(obs, candidates, cfg)

    same_ctx = [c for c in candidates if c.context == obs.context and c.status != Status.REJECTED]
    other_ctx = [c for c in candidates if c.context != obs.context and c.status in LIVE_STATUSES]

    # Rule 2: nothing to conflict with in this context.
    if not same_ctx:
        nb = NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to)
        if obs.valid_to and obs.valid_to <= obs.learned_at:
            nb.status = Status.HISTORICAL
        if other_ctx:
            ctxs = ", ".join(sorted({c.context or "global" for c in other_ctx}))
            return Decision(
                Action.COEXIST,
                f"Different context '{obs.context or 'global'}' from existing values ({ctxs}); "
                f"both hold, each in its own context.",
                new_belief=nb,
                links=[(LinkKind.COEXISTS, NEW, c.belief_id, "different context") for c in other_ctx[:4]])
        return Decision(Action.ADD, "First claim for this subject/attribute/context.", new_belief=nb)

    live = [c for c in same_ctx if c.status in LIVE_STATUSES]
    past = [c for c in same_ctx if c.status == Status.HISTORICAL]
    _place_day_only_start(obs, live)

    # Rule 3: the observation describes an earlier period.
    if obs.multi_valued and obs.valid_to and obs.valid_to <= obs.learned_at:
        return _multi_closed(obs, live, past, cfg)
    if not obs.multi_valued and _is_about_past(obs, live):
        return _historical(obs, live, past, cfg)

    # Only history is known: this is the new current value.
    if not live:
        latest = max(past, key=lambda b: b.valid_to or "", default=None)
        links = ([(LinkKind.SUPERSEDES, NEW, latest.belief_id, "follows historical value")]
                 if latest and not obs.multi_valued else [])
        return Decision(Action.ADD, "Only historical values were known; this becomes the current value.",
                        new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
                        links=links, slot_changed=True)

    # Rule 4: same value -> reinforce.
    match = next((c for c in live if c.value_norm == obs.value_norm), None)
    if match:
        return _reinforce(obs, match, live, cfg)

    # Rule 5: less specific than what we know ("3.12" when we hold "3.12.4"): consistent.
    finer = next((c for c in live if refines(c.value_norm, obs.value_norm)), None)
    if finer:
        d = _reinforce(obs, finer, live, cfg)
        d.reason = (f"'{obs.value}' is a less specific form of {_label(finer)}; consistent, "
                    f"so it is kept and gains a source. " + d.reason)
        return d

    # Rule 6: more specific ("3.12.4" when we hold "3.12") -> modify.
    coarser = next((c for c in live if refines(obs.value_norm, c.value_norm)
                    and c.status != Status.DISPUTED), None)
    if coarser:
        return Decision(
            Action.MODIFY,
            f"'{obs.value}' is a more specific form of {_label(coarser)}; same fact, more detail, "
            f"so a new version of the belief carries the refined value.",
            changes=[VersionChange(coarser.belief_id, f"Refined from '{coarser.value}' to '{obs.value}'.",
                                   status=Status.CURRENT, value=obs.value, value_norm=obs.value_norm,
                                   add_source=True)],
            links=[(LinkKind.REFINES, coarser.belief_id, coarser.belief_id,
                    f"v{coarser.version + 1} refines v{coarser.version}")],
            target=coarser.belief_id)

    # Several values can hold at once: a new one joins the others.
    if obs.multi_valued:
        others = ", ".join(f"'{c.value}'" for c in live)
        return Decision(Action.ADD,
                        f"{obs.attribute} holds several values at once, so '{obs.value}' is added "
                        f"alongside {others} instead of conflicting with them.",
                        new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to))

    # Rule 7: there is already an open dispute in this slot.
    disputed = [c for c in live if c.status == Status.DISPUTED]
    if disputed:
        return _join_dispute(obs, disputed, cfg)

    # Rule 8: a different value. Change over time, or contradiction?
    top = max(live, key=lambda b: b.confidence)
    return _conflict(obs, top, cfg)


# ---------------------------------------------------------------------------
# Individual rules
# ---------------------------------------------------------------------------

def _place_day_only_start(obs: Observation, live: list[Belief]) -> None:
    """Pin a bare date ("changed on 2 Dec") to a moment that respects what is already known.

    A bare date is stored as midnight, but it names the whole day. If a live
    belief started later that same day, midnight would put this claim before
    it and file it as history, though the source is reporting a change that
    came after. Place it after that start instead: at the moment it was
    learned if that was the same day, otherwise at the end of the day.
    """
    if not (obs.valid_from_day_only and obs.valid_from):
        return
    day = obs.valid_from[:10]
    later_same_day = [c.valid_from for c in live
                      if c.valid_from and c.valid_from[:10] == day and c.valid_from > obs.valid_from]
    if not later_same_day:
        return
    by = obs.learned_at if obs.learned_at and obs.learned_at[:10] == day else f"{day}T23:59:59"
    obs.valid_from = max(max(later_same_day), by)


def _is_about_past(obs: Observation, live: list[Belief]) -> bool:
    if obs.valid_to and obs.valid_to <= obs.learned_at:
        return True  # "until March, X was Y" - a closed period
    if obs.valid_from_explicit and live and obs.valid_from:
        # The source dates the fact *before* every live belief started.
        return all(c.valid_from and obs.valid_from < c.valid_from for c in live)
    return False


def _historical(obs: Observation, live: list[Belief], past: list[Belief], cfg: EngineConfig) -> Decision:
    # Same value as a live belief, dated earlier: the live belief simply started earlier.
    for c in live:
        if c.value_norm == obs.value_norm and (obs.valid_to is None or (c.valid_from and obs.valid_to >= c.valid_from)):
            d = _reinforce(obs, c, live, cfg)
            d.reason = f"Confirms {_label(c)} and shows it already held from {obs.valid_from}. " + d.reason
            return d

    overlapping = [h for h in past if _overlaps(h.valid_from, h.valid_to, obs.valid_from, obs.valid_to)]
    same = next((h for h in overlapping if h.value_norm == obs.value_norm), None)
    if same:
        return Decision(Action.REINFORCE, f"Confirms historical belief {_label(same)} for that period.",
                        changes=[VersionChange(same.belief_id, "Historical value re-confirmed.",
                                               add_source=True)],
                        target=same.belief_id)
    clash = next((h for h in overlapping if h.value_norm != obs.value_norm), None)
    if clash:
        return _same_time_conflict(obs, clash, cfg, about_past=True)

    starts = [c.valid_from for c in live if c.valid_from]
    valid_to = obs.valid_to or (min(starts) if starts else None)
    successor = min(live, key=lambda c: c.valid_from or "", default=None)
    links = [(LinkKind.SUPERSEDES, successor.belief_id, NEW, "later value")] if successor else []
    when = f"{obs.valid_from or '?'} to {valid_to or '?'}"
    return Decision(Action.HISTORICAL,
                    f"Describes an earlier period ({when}); stored as history without touching the "
                    f"current value.",
                    new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, valid_to), links=links)


def _multi_closed(obs: Observation, live: list[Belief], past: list[Belief],
                  cfg: EngineConfig) -> Decision:
    """A closed period for one value of a multi-valued attribute ("ran redis until May")."""
    ending = next((c for c in live if c.value_norm == obs.value_norm), None)
    if ending:
        return Decision(
            Action.REPLACE,
            f"{obs.source} says '{obs.value}' stopped on {obs.valid_to[:10]}; it becomes historical "
            f"and the other values of {obs.attribute} are unaffected.",
            changes=[VersionChange(ending.belief_id, f"Ended on {obs.valid_to[:10]} per {obs.source}.",
                                   status=Status.HISTORICAL, valid_to=obs.valid_to, add_source=True)],
            slot_changed=True, target=ending.belief_id)
    same = next((h for h in past if h.value_norm == obs.value_norm
                 and _overlaps(h.valid_from, h.valid_to, obs.valid_from, obs.valid_to)), None)
    if same:
        return Decision(Action.REINFORCE, f"Confirms historical belief {_label(same)} for that period.",
                        changes=[VersionChange(same.belief_id, "Historical value re-confirmed.",
                                               add_source=True)], target=same.belief_id)
    return Decision(Action.HISTORICAL,
                    f"Describes an earlier period ({obs.valid_from or '?'} to {obs.valid_to[:10]}) of one "
                    f"of several values; stored as history.",
                    new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, obs.valid_to))


def _reinforce(obs: Observation, c: Belief, live: list[Belief], cfg: EngineConfig) -> Decision:
    new_conf = combined_confidence(c.sources + [source_entry(obs)])
    earlier = obs.valid_from if (obs.valid_from_explicit and obs.valid_from and c.valid_from
                                 and obs.valid_from < c.valid_from) else None
    copy = _copied_from(obs, c)
    change = VersionChange(c.belief_id, f"Confirmed by {obs.source}; confidence {c.confidence:.2f} -> {new_conf:.2f}."
                           + (f" {copy}" if copy else ""),
                           add_source=True, valid_from=earlier)

    if c.status == Status.STALE:
        change.status = Status.CURRENT
        change.reason = f"Re-confirmed by {obs.source}; no longer stale."
        return Decision(Action.REINFORCE, change.reason, changes=[change], target=c.belief_id)

    if c.status == Status.DISPUTED:
        rivals = [d for d in live if d.status == Status.DISPUTED and d.belief_id != c.belief_id]
        best_rival = max((d.confidence for d in rivals), default=0.0)
        if new_conf - best_rival >= cfg.trust_margin:
            # Enough independent evidence has accumulated to settle the question.
            change.status = Status.CURRENT
            change.reason = f"Dispute settled by accumulated evidence (conf {new_conf:.2f} vs {best_rival:.2f})."
            changes = [change] + [
                VersionChange(r.belief_id, f"Lost dispute to '{c.value}' ({new_conf:.2f} vs {r.confidence:.2f}).",
                              status=Status.REJECTED) for r in rivals]
            return Decision(Action.RESOLVE,
                            f"{obs.source} confirms '{c.value}'; combined confidence {new_conf:.2f} now beats "
                            f"the alternative ({best_rival:.2f}) by the trust margin, so the dispute is settled.",
                            changes=changes, close_question=f"auto: evidence favoured '{c.value}'",
                            slot_changed=True, target=c.belief_id)
        change.reason = (f"Supports one side of an open dispute (conf {new_conf:.2f} vs {best_rival:.2f}); "
                         f"still unresolved." + (f" {copy}" if copy else ""))
        return Decision(Action.REINFORCE, change.reason, changes=[change], target=c.belief_id)

    return Decision(Action.REINFORCE, f"Same value as {_label(c)}; added {obs.source} as a source."
                    + (f" {copy}" if copy else ""), changes=[change], target=c.belief_id)


def _copied_from(obs: Observation, c: Belief) -> str:
    """Explain why a confirmation adds no independent weight, if it doesn't."""
    origin = origin_of(source_entry(obs))
    if not origin or obs.source in {s["source"] for s in c.sources}:
        return ""
    same = [s["source"] for s in c.sources if origin_of(s) == origin]
    if not same:
        return ""
    how = f"derived from {obs.derived_from}" if obs.derived_from else "the same quote"
    return (f"It repeats a claim already counted from {', '.join(dict.fromkeys(same))} ({how}), "
            f"so it is not independent and adds no confidence.")


def _conflict(obs: Observation, top: Belief, cfg: EngineConfig) -> Decision:
    if obs.kind == "correction":
        return _same_time_conflict(obs, top, cfg, stated=True)
    dated_change = bool(obs.valid_from_explicit and obs.valid_from and top.valid_from
                        and obs.valid_from > top.valid_from)
    stated_change = dated_change or obs.kind == "change"
    gap_days = days_between(top.last_confirmed, obs.learned_at)
    window = freshness_window(obs, cfg)
    inferred_change = gap_days > window
    stale = top.status == Status.STALE

    if inferred_change and not (stated_change or stale):
        # Old and unconfirmed, but nobody said whether the value changed or was
        # wrong. Only a much more trusted source is taken at its word.
        if obs.confidence - top.confidence < cfg.trust_margin:
            if top.confidence - obs.confidence >= cfg.trust_margin:
                return _dispute(obs, [top],
                                f"{obs.source} (conf {obs.confidence:.2f}) contradicts {_label(top)}, "
                                f"but it is much less trusted; asking instead of applying it.")
            return _dispute(obs, [top],
                            f"'{obs.value}' from {obs.source} (conf {obs.confidence:.2f}) contradicts "
                            f"{_label(top)}, last confirmed {gap_days:.0f} days earlier. The source does "
                            f"not say whether the value changed or was wrong, and neither is clearly "
                            f"more trusted, so the memory asks which it was.")

    if stated_change or inferred_change or stale:
        if not stale and top.confidence - obs.confidence >= cfg.trust_margin:
            # A much weaker source claims something changed. Plausible, but not
            # enough to overwrite a well-supported belief on its own: ask.
            return _dispute(obs, [top],
                            f"{obs.source} (conf {obs.confidence:.2f}) claims a change from {_label(top)}, "
                            f"but it is much less trusted; asking instead of applying it.")
        if dated_change:
            why = f"{obs.source} states the value changed on {obs.valid_from}"
        elif obs.kind == "change":
            why = f"{obs.source} says the value changed"
        elif stale:
            why = f"existing value was stale (a dependency changed)"
        else:
            why = (f"existing value was last confirmed {gap_days:.0f} days earlier "
                   f"(> {window:g}-day freshness window) and {obs.source} is much "
                   f"more trusted, so this is treated as a change that happened between "
                   f"{top.last_confirmed[:10]} and {obs.learned_at[:10]}")
        return Decision(
            Action.REPLACE,
            f"Replaces {_label(top)} with '{obs.value}': {why}. The old value is kept as historical.",
            new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
            changes=[VersionChange(top.belief_id, f"Superseded by '{obs.value}' from {obs.valid_from}.",
                                   status=Status.HISTORICAL, valid_to=obs.valid_from)],
            links=[(LinkKind.SUPERSEDES, NEW, top.belief_id, why)],
            slot_changed=True, target=top.belief_id)

    return _same_time_conflict(obs, top, cfg)


def _same_time_conflict(obs: Observation, existing: Belief, cfg: EngineConfig,
                        about_past: bool = False, stated: bool = False) -> Decision:
    """Both claims describe the same time, so they cannot both be true. Trust decides.

    ``stated`` means the source itself said the existing value was wrong, rather
    than the memory concluding that both claims describe the same time.
    """
    gap = obs.confidence - existing.confidence
    period = "the same period" if about_past else ("what was always true" if stated else "the same time")
    if gap >= cfg.trust_margin:
        return Decision(
            Action.REPLACE,
            f"Correction: '{obs.value}' from {obs.source} (conf {obs.confidence:.2f}) contradicts "
            f"{_label(existing)} about {period} and is much more trusted. The old value is marked "
            f"rejected, not historical, because it was never true.",
            # A correction says the old value was never true, so unless the source
            # dates its claim, the corrected value covers the old belief's period.
            new_belief=NewBelief(Status.HISTORICAL if about_past else Status.CURRENT,
                                 obs.valid_from if obs.valid_from_explicit else existing.valid_from,
                                 obs.valid_to or existing.valid_to),
            changes=[VersionChange(existing.belief_id,
                                   f"Corrected by more trusted {obs.source} ('{obs.value}').",
                                   status=Status.REJECTED)],
            links=[(LinkKind.SUPERSEDES, NEW, existing.belief_id, "correction"),
                   (LinkKind.CONTRADICTS, NEW, existing.belief_id, "same time, different value")],
            slot_changed=not about_past, target=existing.belief_id)
    if gap <= -cfg.trust_margin:
        return Decision(
            Action.REJECT,
            f"'{obs.value}' from {obs.source} (conf {obs.confidence:.2f}) contradicts {_label(existing)} "
            f"about {period}, and the existing belief is much more trusted. Stored as rejected "
            f"for provenance.",
            new_belief=NewBelief(Status.REJECTED, obs.valid_from, obs.valid_to),
            links=[(LinkKind.CONTRADICTS, NEW, existing.belief_id, "outweighed")],
            target=existing.belief_id)
    if about_past:
        # Equal-trust disagreement about history: keep both as historical claims,
        # link them as contradicting, and ask. Point-in-time queries will report the conflict.
        return Decision(
            Action.DISPUTE,
            f"'{obs.value}' and {_label(existing)} disagree about {period} with similar trust; both kept, "
            f"question raised.",
            new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, obs.valid_to),
            links=[(LinkKind.CONTRADICTS, NEW, existing.belief_id, "same period, similar trust")],
            open_question=_question_text(obs, [existing], past=True), target=existing.belief_id)
    return _dispute(obs, [existing],
                    f"'{obs.value}' from {obs.source} (conf {obs.confidence:.2f}) contradicts "
                    f"{_label(existing)} about the same time, and neither is clearly more trusted.")


def _dispute(obs: Observation, rivals: list[Belief], reason: str) -> Decision:
    return Decision(
        Action.DISPUTE, reason + " Marked disputed; a question was opened instead of guessing.",
        new_belief=NewBelief(Status.DISPUTED, obs.valid_from, obs.valid_to),
        changes=[VersionChange(r.belief_id, f"Disputed by {obs.source} ('{obs.value}').",
                               status=Status.DISPUTED) for r in rivals if r.status != Status.DISPUTED],
        links=[(LinkKind.CONTRADICTS, NEW, r.belief_id, "unresolved") for r in rivals],
        open_question=_question_text(obs, rivals), slot_changed=True,
        target=rivals[0].belief_id if rivals else None)


def _join_dispute(obs: Observation, disputed: list[Belief], cfg: EngineConfig) -> Decision:
    strongest = max(disputed, key=lambda b: b.confidence)
    if strongest.confidence - obs.confidence >= cfg.trust_margin:
        return Decision(Action.REJECT,
                        f"'{obs.value}' from {obs.source} is much weaker than the claims already in dispute; rejected.",
                        new_belief=NewBelief(Status.REJECTED, obs.valid_from, obs.valid_to),
                        links=[(LinkKind.CONTRADICTS, NEW, strongest.belief_id, "outweighed")],
                        target=strongest.belief_id)
    if obs.confidence - strongest.confidence >= cfg.trust_margin:
        return Decision(
            Action.RESOLVE,
            f"{obs.source} (conf {obs.confidence:.2f}) is much more trusted than every side of the open "
            f"dispute; its value '{obs.value}' settles it and the disputed claims are rejected.",
            new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
            changes=[VersionChange(d.belief_id, f"Overruled by more trusted {obs.source}.",
                                   status=Status.REJECTED) for d in disputed],
            links=[(LinkKind.SUPERSEDES, NEW, d.belief_id, "settles dispute") for d in disputed],
            close_question=f"auto: settled by {obs.source}", slot_changed=True)
    return _dispute(obs, disputed,
                    f"'{obs.value}' from {obs.source} adds a further competing value to an open dispute.")


def _retract(obs: Observation, candidates: list[Belief], cfg: EngineConfig) -> Decision:
    live = [c for c in candidates if c.context == obs.context and c.status in LIVE_STATUSES]
    targets = [c for c in live if obs.value is None or c.value_norm == obs.value_norm]
    if not targets:
        return Decision(Action.RETRACT, "Nothing matching to retract; no change.")

    allowed, refused = [], []
    for t in targets:
        own_claim = any(s.get("source") == obs.source for s in t.sources)
        (allowed if own_claim or t.confidence - obs.confidence < cfg.trust_margin else refused).append(t)
    if not allowed:
        return Decision(Action.REJECT,
                        f"Retraction by {obs.source} refused: it did not make the claim and is much less "
                        f"trusted than {_label(refused[0])}.", target=refused[0].belief_id)

    # A source withdrawing its own claim from a value others also back takes back only
    # its own support: the value stays, on the confidence of the sources still behind it.
    withdrawn, rejected = [], []
    for t in allowed:
        others = [s for s in t.sources if s.get("source") != obs.source]
        (withdrawn if others and len(others) < len(t.sources) else rejected).append((t, others))

    changes: dict[str, VersionChange] = {}
    notes = []
    for t, others in withdrawn:
        conf = combined_confidence(others)
        backers = ", ".join(dict.fromkeys(s["source"] for s in others))
        changes[t.belief_id] = VersionChange(
            t.belief_id, f"{obs.source} withdrew its claim; still backed by {backers} "
            f"(conf {t.confidence:.2f} -> {conf:.2f}).", drop_source=obs.source)
        notes.append(f"{obs.source} withdrew its claim to {_label(t)}; it stays, still backed by {backers} "
                     f"(conf {conf:.2f}).")
    for t, _ in rejected:
        changes[t.belief_id] = VersionChange(t.belief_id, f"Retracted by {obs.source}.", status=Status.REJECTED)
    gone = [t for t, _ in rejected]
    restored = ""
    if len(gone) == 1:
        # Restore what the retracted belief had pushed into history: if
        # "upgraded to 3.12" is retracted, "3.10" becomes current again.
        t = gone[0]
        prev = next((h for h in candidates if h.status == Status.HISTORICAL and h.context == t.context
                     and h.valid_to and h.valid_to == t.valid_from), None)
        if prev:
            changes[prev.belief_id] = VersionChange(
                prev.belief_id, f"Restored: the change that superseded it ('{t.value}') was retracted.",
                status=Status.CURRENT, clear_valid_to=True)
            restored = " The value it had replaced is current again."
    if gone:
        notes.insert(0, f"{obs.source} retracted {', '.join(_label(t) for t in gone)}; marked rejected."
                     + restored)

    # A dispute that loses a side to the retraction settles when one value is left,
    # the way a much more trusted source would settle it; with two or more left it stays open.
    close = restate = None
    if any(t.status == Status.DISPUTED for t in gone):
        left = [c for c in live if c.status == Status.DISPUTED and c.belief_id not in {t.belief_id for t in gone}]
        if len(left) == 1:
            w = left[0]
            ch = changes.setdefault(w.belief_id, VersionChange(w.belief_id, ""))
            ch.status = Status.CURRENT
            ch.reason = (ch.reason + " " if ch.reason else "") + \
                f"Dispute settled: the other side was retracted by {obs.source}."
            notes.append(f"That leaves {_label(w)} alone in the dispute, so it is current again and the "
                         f"question is closed.")
            close = f"auto: settled by retraction ({obs.source} withdrew {', '.join(repr(t.value) for t in gone)})"
        elif not left:
            close = f"auto: every option was retracted by {obs.source}"
        else:
            notes.append(f"{len(left)} values are still disputed; the question stays open without it.")
            restate = ([b.belief_id for b in left], _options_text(obs, [(b.value, _sources_of(b)) for b in left]))

    return Decision(Action.RETRACT, " ".join(notes), changes=list(changes.values()),
                    close_question=close, restate_question=restate, slot_changed=bool(gone),
                    target=allowed[0].belief_id)


def _sources_of(b: Belief) -> str:
    return ", ".join(s["source"] for s in b.sources)


def _question_text(obs: Observation, rivals: list[Belief], past: bool = False) -> str:
    options = [(r.value, _sources_of(r)) for r in rivals] + [(obs.value, obs.source)]
    return _options_text(obs, options, past)


def _options_text(obs: Observation, options: list[tuple[str, str]], past: bool = False) -> str:
    where = f" in {obs.context}" if obs.context else ""
    when = f" during {obs.valid_from[:10] if obs.valid_from else 'that period'}" if past else ""
    listed = " vs ".join(f"'{value}' ({sources})" for value, sources in options)
    return f"What is the {obs.attribute} of {obs.subject}{where}{when}? Sources disagree: {listed}."
