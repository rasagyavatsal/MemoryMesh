"""Learned per-source trust using a Beta-style estimate from an anchor and track record."""

from __future__ import annotations

from .engine import Decision, origin_of, source_entry
from .models import Action, Belief, Observation, Status

START_WEIGHT = 8.0
SET_WEIGHT = 16.0
DRIFT_NOTICE = 0.15

OUTCOMES = {
    "answer_won": (1.0, True), "answer_lost": (1.0, False), "retracted": (0.5, False),
    "confirmed": (0.25, True), "corrected": (0.25, False), "rejected": (0.25, False), "overruled": (0.25, False),
}
_BY = {"retracted": "retracted by", "corrected": "corrected by more trusted",
       "overruled": "overruled in a dispute, after a claim from"}
_RECORD = (("answer_won", "chosen by the user {n}"), ("answer_lost", "turned down by the user {n}"),
           ("confirmed", "confirmed by other sources {n}"), ("retracted", "retracted {n}"),
           ("corrected", "corrected {n}"), ("rejected", "rejected {n}"), ("overruled", "overruled in a dispute {n}"))


def prior_weight(anchored_by: str) -> float:
    return SET_WEIGHT if anchored_by == "set" else START_WEIGHT


def learned(anchor: float, weight: float, good: float, bad: float) -> float:
    return round((weight * anchor + good) / (weight + good + bad), 4)


def own_claims(entries: list[dict]) -> list[str]:
    seen_origins, out = set(), []
    for e in entries:
        if e.get("derived_from"):
            continue
        if origin := origin_of(e):
            if origin in seen_origins:
                continue
            seen_origins.add(origin)
        if e.get("source") and e["source"] not in out:
            out.append(e["source"])
    return out


def _independent(obs: Observation, belief: Belief) -> bool:
    if obs.derived_from or obs.source in {s.get("source") for s in belief.sources}:
        return False
    origin = origin_of(source_entry(obs))
    return not origin or all(origin_of(s) != origin for s in belief.sources)


def outcomes(obs: Observation, d: Decision, before: dict[str, Belief],
             new_id: str | None) -> list[tuple[str, str, str | None, str]]:
    out: list[tuple[str, str, str | None, str]] = []
    failed = {Action.RETRACT: "retracted", Action.REPLACE: "corrected", Action.RESOLVE: "overruled"}
    for ch in d.changes:
        if (b := before.get(ch.belief_id)) is None:
            continue
        what = f"{b.subject}.{b.attribute} claim ({b.belief_id})"
        if ch.add_source and _independent(obs, b):
            peers = ", ".join(own_claims(b.sources)) or "an earlier claim"
            out.append((obs.source, "confirmed", b.belief_id, f"its {what} agreed with {peers}"))
            out += [(s, "confirmed", b.belief_id, f"its {what} was confirmed by {obs.source}") for s in own_claims(b.sources)]
        if ch.status == Status.REJECTED and b.status != Status.REJECTED and d.action in failed:
            ev = failed[d.action]
            out += [(s, ev, b.belief_id, f"its {what} was {_BY[ev]} {obs.source}") for s in own_claims(b.sources)]
    if d.action == Action.REJECT and not obs.derived_from:
        target = before.get(d.target) if d.target else None
        against = f" by the much more trusted {target.subject}.{target.attribute} claim ({target.belief_id})" if target else ""
        out.append((obs.source, "rejected", new_id,
                    f"its {obs.subject}.{obs.attribute} {'retraction' if obs.op == 'retract' else 'claim'} was outweighed{against}"))
    return out


def record_text(record: dict[str, int]) -> str:
    times = lambda n: "once" if n == 1 else "twice" if n == 2 else f"{n} times"
    return ", ".join(text.format(n=times(record[k])) for k, text in _RECORD if record.get(k))


def drift_note(src: dict) -> str:
    where = "where the user set it" if src["anchored_by"] == "set" else "where it started"
    way = "risen" if src["drift"] > 0 else "fallen"
    why = record_text(src["record"])
    return f"Trust has {way} from {src['anchor']:.2f}, {where}, to {src['trust']:.2f}" + (f": its claims were {why}." if why else ".")
