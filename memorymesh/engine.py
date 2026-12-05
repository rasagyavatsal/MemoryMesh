"""Pure conflict-resolution engine for MemoryMesh."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .models import LIVE_STATUSES, Action, Belief, LinkKind, Observation, Status, days_between
from .normalize import refines

NEW, COPY_QUOTE_WORDS = "__new__", 5


@dataclass
class EngineConfig:
    trust_margin: float = 0.25
    freshness_days: float = 14


@dataclass
class NewBelief:
    status: Status
    valid_from: str | None
    valid_to: str | None


@dataclass
class VersionChange:
    belief_id: str
    reason: str
    status: Status | None = None
    value: str | None = None
    value_norm: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    clear_valid_to: bool = False
    add_source: bool = False
    drop_source: str | None = None


@dataclass
class Decision:
    action: Action
    reason: str
    new_belief: NewBelief | None = None
    changes: list[VersionChange] = field(default_factory=list)
    links: list[tuple[LinkKind, str, str, str]] = field(default_factory=list)
    open_question: str | None = None
    close_question: str | None = None
    restate_question: tuple[list[str], str] | None = None
    slot_changed: bool = False
    target: str | None = None


freshness_window = lambda obs, cfg: cfg.freshness_days if obs.freshness_days is None else obs.freshness_days
noisy_or = lambda *cs: round(1.0 - math.prod(1.0 - max(0.0, min(1.0, c)) for c in cs), 4)
_overlaps = lambda af, at, bf, bt: (at is None or bf is None or bf < at) and (bt is None or af is None or af < bt)
_label = lambda b: f"'{b.value}' ({b.belief_id}, conf {b.confidence:.2f})"
_sources_of = lambda b: ", ".join(s["source"] for s in b.sources)
_reject = lambda obs, target, reason: Decision(Action.REJECT, reason, new_belief=NewBelief(Status.REJECTED, obs.valid_from, obs.valid_to), links=[(LinkKind.CONTRADICTS, NEW, target.belief_id, "outweighed")], target=target.belief_id)
_hist_confirm = lambda same: Decision(Action.REINFORCE, f"Confirms historical {_label(same)}.", changes=[VersionChange(same.belief_id, "Historical value re-confirmed.", add_source=True)], target=same.belief_id)


def origin_of(entry: dict) -> str:
    if entry.get("derived_from"):
        return "from:" + " ".join(w for w in re.findall(r"[a-z0-9]+", entry["derived_from"].lower()) if w not in ("the", "a", "an"))
    words = re.findall(r"[a-z0-9]+", (entry.get("quote") or "").lower())
    return "quote:" + " ".join(words) if len(words) >= COPY_QUOTE_WORDS else ""


def combined_confidence(sources: list[dict]) -> float:
    parent, first, best = list(range(len(sources))), {}, {}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, s in enumerate(sources):
        for key in ("source:" + s["source"], origin_of(s)):
            if key:
                parent[find(i)] = find(first.setdefault(key, i))
    for i, s in enumerate(sources):
        g = find(i)
        best[g] = max(best.get(g, 0.0), s.get("trust", 0.5) * s.get("certainty", 1.0))
    return noisy_or(*best.values())


def source_entry(obs: Observation) -> dict:
    return {"source": obs.source, "trust": obs.trust, "certainty": obs.certainty, "learned_at": obs.learned_at, "observation_id": obs.observation_id, "quote": obs.quote,
            **({"derived_from": obs.derived_from} if obs.derived_from else {}), **({"origin": obs.origin} if obs.origin else {}),
            **({"file": obs.from_file, "file_sha256": obs.file_sha256} if obs.from_file else {})}


def _options_text(obs: Observation, options: list[tuple[str, str]], past: bool = False) -> str:
    return f"What is the {obs.attribute} of {obs.subject}{' in ' + obs.context if obs.context else ''}{' during ' + (obs.valid_from[:10] if obs.valid_from else 'that period') if past else ''}? Sources disagree: {' vs '.join(f'{v!r} ({s})' for v, s in options)}."


def decide(obs: Observation, candidates: list[Belief], cfg: EngineConfig | None = None) -> Decision:
    cfg = cfg or EngineConfig()
    if obs.op == "retract":
        return _retract(obs, candidates, cfg)
    same_ctx = [c for c in candidates if c.context == obs.context and c.status != Status.REJECTED]
    other_ctx = [c for c in candidates if c.context != obs.context and c.status in LIVE_STATUSES]
    if not same_ctx:
        nb = NewBelief(Status.HISTORICAL if obs.valid_to and obs.valid_to <= obs.learned_at else Status.CURRENT, obs.valid_from, obs.valid_to)
        if other_ctx:
            ctxs = ", ".join(sorted({c.context or "global" for c in other_ctx}))
            return Decision(Action.COEXIST, f"Different context '{obs.context or 'global'}' from ({ctxs}); both hold.", new_belief=nb, links=[(LinkKind.COEXISTS, NEW, c.belief_id, "different context") for c in other_ctx[:4]])
        return Decision(Action.ADD, "First claim for this subject/attribute/context.", new_belief=nb)
    live, past = [c for c in same_ctx if c.status in LIVE_STATUSES], [c for c in same_ctx if c.status == Status.HISTORICAL]
    if obs.valid_from_day_only and obs.valid_from:
        day = obs.valid_from[:10]
        if later := [c.valid_from for c in live if c.valid_from and c.valid_from[:10] == day and c.valid_from > obs.valid_from]:
            obs.valid_from = max(max(later), obs.learned_at if obs.learned_at and obs.learned_at[:10] == day else f"{day}T23:59:59")
    closed_past = bool(obs.valid_to and obs.valid_to <= obs.learned_at)
    if obs.multi_valued and closed_past:
        return _multi_closed(obs, live, past)
    if not obs.multi_valued and (closed_past or (obs.valid_from_explicit and live and obs.valid_from and all(c.valid_from and obs.valid_from < c.valid_from for c in live))):
        return _historical(obs, live, past, cfg)
    if not live:
        latest = max(past, key=lambda b: b.valid_to or "", default=None)
        return Decision(Action.ADD, "Only historical values were known; this becomes current.", new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
                        links=[(LinkKind.SUPERSEDES, NEW, latest.belief_id, "follows historical value")] if latest and not obs.multi_valued else [], slot_changed=True)
    if match := next((c for c in live if c.value_norm == obs.value_norm), None):
        return _reinforce(obs, match, live, cfg)
    if finer := next((c for c in live if refines(c.value_norm, obs.value_norm)), None):
        d = _reinforce(obs, finer, live, cfg)
        d.reason = f"'{obs.value}' is less specific than {_label(finer)}; kept. " + d.reason
        return d
    if coarser := next((c for c in live if refines(obs.value_norm, c.value_norm) and c.status != Status.DISPUTED), None):
        return Decision(Action.MODIFY, f"'{obs.value}' refines {_label(coarser)}.",
                        changes=[VersionChange(coarser.belief_id, f"Refined from '{coarser.value}' to '{obs.value}'.", status=Status.CURRENT, value=obs.value, value_norm=obs.value_norm, add_source=True)],
                        links=[(LinkKind.REFINES, coarser.belief_id, coarser.belief_id, f"v{coarser.version + 1} refines v{coarser.version}")], target=coarser.belief_id)
    if obs.multi_valued:
        return Decision(Action.ADD, f"{obs.attribute} holds several values at once; '{obs.value}' added alongside existing values.", new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to))
    if disputed := [c for c in live if c.status == Status.DISPUTED]:
        return _join_dispute(obs, disputed, cfg)
    return _conflict(obs, max(live, key=lambda b: b.confidence), cfg)


def _historical(obs: Observation, live: list[Belief], past: list[Belief], cfg: EngineConfig) -> Decision:
    for c in live:
        if c.value_norm == obs.value_norm and (obs.valid_to is None or (c.valid_from and obs.valid_to >= c.valid_from)):
            d = _reinforce(obs, c, live, cfg)
            d.reason = f"Confirms {_label(c)} from {obs.valid_from}. " + d.reason
            return d
    ov = [h for h in past if _overlaps(h.valid_from, h.valid_to, obs.valid_from, obs.valid_to)]
    if same := next((h for h in ov if h.value_norm == obs.value_norm), None):
        return _hist_confirm(same)
    if clash := next((h for h in ov if h.value_norm != obs.value_norm), None):
        return _same_time_conflict(obs, clash, cfg, about_past=True)
    valid_to, succ = obs.valid_to or min((c.valid_from for c in live if c.valid_from), default=None), min(live, key=lambda c: c.valid_from or "", default=None)
    return Decision(Action.HISTORICAL, f"Earlier period ({obs.valid_from or '?'} to {valid_to or '?'}); stored as history.",
                    new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, valid_to), links=[(LinkKind.SUPERSEDES, succ.belief_id, NEW, "later value")] if succ else [])


def _multi_closed(obs: Observation, live: list[Belief], past: list[Belief]) -> Decision:
    if end := next((c for c in live if c.value_norm == obs.value_norm), None):
        return Decision(Action.REPLACE, f"{obs.source} says '{obs.value}' stopped on {obs.valid_to[:10]}; becomes historical.",
                        changes=[VersionChange(end.belief_id, f"Ended on {obs.valid_to[:10]} per {obs.source}.", status=Status.HISTORICAL, valid_to=obs.valid_to, add_source=True)], slot_changed=True, target=end.belief_id)
    if same := next((h for h in past if h.value_norm == obs.value_norm and _overlaps(h.valid_from, h.valid_to, obs.valid_from, obs.valid_to)), None):
        return _hist_confirm(same)
    return Decision(Action.HISTORICAL, f"Earlier period ({obs.valid_from or '?'} to {obs.valid_to[:10]}); stored as history.", new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, obs.valid_to))


def _reinforce(obs: Observation, c: Belief, live: list[Belief], cfg: EngineConfig) -> Decision:
    new_conf = combined_confidence(c.sources + [source_entry(obs)])
    earlier = obs.valid_from if obs.valid_from_explicit and obs.valid_from and c.valid_from and obs.valid_from < c.valid_from else None
    origin = origin_of(source_entry(obs))
    same_origin = [s["source"] for s in c.sources if origin_of(s) == origin] if origin and obs.source not in {s["source"] for s in c.sources} else []
    suffix = f" Repeats {', '.join(dict.fromkeys(same_origin))} ({f'derived from {obs.derived_from}' if obs.derived_from else 'the same quote'}); not independent, adds no confidence." if same_origin else ""
    ch = VersionChange(c.belief_id, f"Confirmed by {obs.source}; confidence {c.confidence:.2f} -> {new_conf:.2f}.{suffix}", add_source=True, valid_from=earlier)
    if c.status == Status.STALE:
        ch.status, ch.reason = Status.CURRENT, f"Re-confirmed by {obs.source}; no longer stale."
        return Decision(Action.REINFORCE, ch.reason, changes=[ch], target=c.belief_id)
    if c.status == Status.DISPUTED:
        rivals = [d for d in live if d.status == Status.DISPUTED and d.belief_id != c.belief_id]
        best_rival = max((d.confidence for d in rivals), default=0.0)
        if new_conf - best_rival >= cfg.trust_margin:
            ch.status, ch.reason = Status.CURRENT, f"Dispute settled by evidence (conf {new_conf:.2f} vs {best_rival:.2f})."
            return Decision(Action.RESOLVE, f"{obs.source} confirms '{c.value}' (conf {new_conf:.2f} vs {best_rival:.2f}); dispute settled.",
                            changes=[ch, *(VersionChange(r.belief_id, f"Lost dispute to '{c.value}'.", status=Status.REJECTED) for r in rivals)],
                            close_question=f"auto: evidence favoured '{c.value}'", slot_changed=True, target=c.belief_id)
        ch.reason = f"Supports one side of dispute (conf {new_conf:.2f} vs {best_rival:.2f}); unresolved.{suffix}"
        return Decision(Action.REINFORCE, ch.reason, changes=[ch], target=c.belief_id)
    return Decision(Action.REINFORCE, f"Same value as {_label(c)}; added {obs.source}.{suffix}", changes=[ch], target=c.belief_id)


def _conflict(obs: Observation, top: Belief, cfg: EngineConfig) -> Decision:
    if obs.kind == "correction":
        return _same_time_conflict(obs, top, cfg, stated=True)
    dated = bool(obs.valid_from_explicit and obs.valid_from and top.valid_from and obs.valid_from > top.valid_from)
    stated, gap_days, win, stale = (dated or obs.kind == "change"), days_between(top.last_confirmed, obs.learned_at), freshness_window(obs, cfg), top.status == Status.STALE
    inferred = gap_days > win
    if inferred and not (stated or stale) and obs.confidence - top.confidence < cfg.trust_margin:
        return _dispute(obs, [top], f"'{obs.value}' from {obs.source} contradicts {_label(top)} ({gap_days:.0f}d old); unclear if changed or was wrong.")
    if stated or inferred or stale:
        if not stale and top.confidence - obs.confidence >= cfg.trust_margin:
            return _dispute(obs, [top], f"{obs.source} claims a change from {_label(top)}, but is much less trusted; asking.")
        why = (f"{obs.source} states the value changed on {obs.valid_from}" if dated else f"{obs.source} says the value changed" if obs.kind == "change"
               else "existing value was stale (a dependency changed)" if stale else f"unconfirmed {gap_days:.0f}d (> {win:g}-day freshness window) and {obs.source} is much more trusted")
        return Decision(Action.REPLACE, f"Replaces {_label(top)} with '{obs.value}': {why}. Old value kept as historical.",
                        new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
                        changes=[VersionChange(top.belief_id, f"Superseded by '{obs.value}' from {obs.valid_from}.", status=Status.HISTORICAL, valid_to=obs.valid_from)],
                        links=[(LinkKind.SUPERSEDES, NEW, top.belief_id, why)], slot_changed=True, target=top.belief_id)
    return _same_time_conflict(obs, top, cfg)


def _same_time_conflict(obs: Observation, existing: Belief, cfg: EngineConfig, about_past: bool = False, stated: bool = False) -> Decision:
    gap, period = obs.confidence - existing.confidence, ("the same period" if about_past else "what was always true" if stated else "the same time")
    if gap >= cfg.trust_margin:
        return Decision(Action.REPLACE, f"Correction: '{obs.value}' from {obs.source} outweighs {_label(existing)} about {period}; old marked rejected.",
                        new_belief=NewBelief(Status.HISTORICAL if about_past else Status.CURRENT, obs.valid_from if obs.valid_from_explicit else existing.valid_from, obs.valid_to or existing.valid_to),
                        changes=[VersionChange(existing.belief_id, f"Corrected by more trusted {obs.source} ('{obs.value}').", status=Status.REJECTED)],
                        links=[(LinkKind.SUPERSEDES, NEW, existing.belief_id, "correction"), (LinkKind.CONTRADICTS, NEW, existing.belief_id, "same time, different value")],
                        slot_changed=not about_past, target=existing.belief_id)
    if gap <= -cfg.trust_margin:
        return _reject(obs, existing, f"'{obs.value}' from {obs.source} outweighed by {_label(existing)} about {period}; rejected.")
    if about_past:
        return Decision(Action.DISPUTE, f"'{obs.value}' and {_label(existing)} disagree about {period} with similar trust; question raised.",
                        new_belief=NewBelief(Status.HISTORICAL, obs.valid_from, obs.valid_to), links=[(LinkKind.CONTRADICTS, NEW, existing.belief_id, "same period, similar trust")],
                        open_question=_options_text(obs, [(existing.value, _sources_of(existing)), (obs.value, obs.source)], past=True), target=existing.belief_id)
    return _dispute(obs, [existing], f"'{obs.value}' from {obs.source} contradicts {_label(existing)} with similar trust.")


def _dispute(obs: Observation, rivals: list[Belief], reason: str) -> Decision:
    return Decision(Action.DISPUTE, reason + " Marked disputed; question opened.", new_belief=NewBelief(Status.DISPUTED, obs.valid_from, obs.valid_to),
                    changes=[VersionChange(r.belief_id, f"Disputed by {obs.source} ('{obs.value}').", status=Status.DISPUTED) for r in rivals if r.status != Status.DISPUTED],
                    links=[(LinkKind.CONTRADICTS, NEW, r.belief_id, "unresolved") for r in rivals],
                    open_question=_options_text(obs, [(r.value, _sources_of(r)) for r in rivals] + [(obs.value, obs.source)]), slot_changed=True, target=rivals[0].belief_id if rivals else None)


def _join_dispute(obs: Observation, disputed: list[Belief], cfg: EngineConfig) -> Decision:
    strongest = max(disputed, key=lambda b: b.confidence)
    if strongest.confidence - obs.confidence >= cfg.trust_margin:
        return _reject(obs, strongest, f"'{obs.value}' from {obs.source} much weaker than disputed claims; rejected.")
    if obs.confidence - strongest.confidence >= cfg.trust_margin:
        return Decision(Action.RESOLVE, f"{obs.source} settles open dispute with '{obs.value}'.", new_belief=NewBelief(Status.CURRENT, obs.valid_from, obs.valid_to),
                        changes=[VersionChange(d.belief_id, f"Overruled by more trusted {obs.source}.", status=Status.REJECTED) for d in disputed],
                        links=[(LinkKind.SUPERSEDES, NEW, d.belief_id, "settles dispute") for d in disputed], close_question=f"auto: settled by {obs.source}", slot_changed=True)
    return _dispute(obs, disputed, f"'{obs.value}' from {obs.source} joins open dispute.")


def _retract(obs: Observation, candidates: list[Belief], cfg: EngineConfig) -> Decision:
    live = [c for c in candidates if c.context == obs.context and c.status in LIVE_STATUSES]
    targets = [c for c in live if obs.value is None or c.value_norm == obs.value_norm]
    if not targets:
        return Decision(Action.RETRACT, "Nothing matching to retract; no change.")
    allowed = [t for t in targets if any(s.get("source") == obs.source for s in t.sources) or t.confidence - obs.confidence < cfg.trust_margin]
    if not allowed:
        return Decision(Action.REJECT, f"Retraction by {obs.source} refused: much less trusted than {_label(targets[0])}.", target=targets[0].belief_id)
    changes, notes, gone = {}, [], []
    for t in allowed:
        others = [s for s in t.sources if s.get("source") != obs.source]
        if others and len(others) < len(t.sources):
            backers, conf = ", ".join(dict.fromkeys(s["source"] for s in others)), combined_confidence(others)
            changes[t.belief_id] = VersionChange(t.belief_id, f"{obs.source} withdrew; still backed by {backers} (conf {conf:.2f}).", drop_source=obs.source)
            notes.append(f"{obs.source} withdrew from {_label(t)}; still backed by {backers} (conf {conf:.2f}).")
        else:
            changes[t.belief_id] = VersionChange(t.belief_id, f"Retracted by {obs.source}.", status=Status.REJECTED)
            gone.append(t)
    restored = ""
    if len(gone) == 1 and (prev := next((h for h in candidates if h.status == Status.HISTORICAL and h.context == gone[0].context and h.valid_to and h.valid_to == gone[0].valid_from), None)):
        changes[prev.belief_id] = VersionChange(prev.belief_id, f"Restored after '{gone[0].value}' was retracted.", status=Status.CURRENT, clear_valid_to=True)
        restored = " Previous value is current again."
    if gone:
        notes.insert(0, f"{obs.source} retracted {', '.join(_label(t) for t in gone)}; marked rejected.{restored}")
    close = restate = None
    if any(t.status == Status.DISPUTED for t in gone):
        left = [c for c in live if c.status == Status.DISPUTED and c.belief_id not in {t.belief_id for t in gone}]
        if len(left) == 1:
            w = left[0]
            ch = changes.setdefault(w.belief_id, VersionChange(w.belief_id, ""))
            ch.status, ch.reason = Status.CURRENT, f"{ch.reason} Dispute settled: other side retracted by {obs.source}.".strip()
            notes.append(f"{_label(w)} is current again and the question is closed.")
            close = f"auto: settled by retraction ({obs.source} withdrew {', '.join(repr(t.value) for t in gone)})"
        elif not left:
            close = f"auto: every option was retracted by {obs.source}"
        else:
            notes.append(f"{len(left)} values still disputed; question stays open.")
            restate = ([b.belief_id for b in left], _options_text(obs, [(b.value, _sources_of(b)) for b in left]))
    return Decision(Action.RETRACT, " ".join(notes), changes=list(changes.values()), close_question=close, restate_question=restate, slot_changed=bool(gone), target=allowed[0].belief_id)
