"""Learning how much to trust each source from its track record.

A source's trust starts from an anchor: the value a person gave it with
``set_trust``, or, for a source nobody set, the starting trust it got when the
memory first saw it (``memory.STARTING_TRUST``). From there it moves with what
happens to the source's claims. Trust is a Beta-style estimate of how often the
source is right, with the anchor as the prior::

    trust = (weight * anchor + good) / (weight + good + bad)

``good`` and ``bad`` are the weighted outcomes since the anchor was set, and
``weight`` is how many outcomes the anchor is worth. A value a person set is
worth more than a starting value, so it moves half as fast, but neither has a
hard limit: a source that keeps being wrong keeps losing trust. Setting the
trust again moves the anchor there and starts the count afresh, so the person
stays in control of where learning starts.

What counts, and how much:

* A person's answer to a question is the strongest evidence. The sources of the
  value they chose did well, and with ``mode="correct"`` the sources of the
  values they turned down did badly (with ``"changed"`` those were true before,
  so nothing is held against them).
* A claim retracted (by its source or by another one) was wrong.
* Independent agreement, and corrections and rejections the rules decided, are
  weaker: the rules already leaned on trust to decide them, and two sources can
  agree on a mistake. A claim earns credit for being confirmed only once.
* A copy never counts, for or against: an entry that says it was derived from
  something else, or repeats a long quote already counted for the belief, is
  not the source's own claim.

Trust only affects decisions made after it changes. A belief keeps the trust
each of its sources had when it was told, so learning never rewrites what the
memory decided before.
"""

from __future__ import annotations

from typing import Optional

from .engine import Decision, origin_of, source_entry
from .models import Action, Belief, Observation, Status

START_WEIGHT = 8.0   # outcomes a starting trust is worth
SET_WEIGHT = 16.0    # outcomes a trust a person set is worth
# A source whose trust has moved this far from its anchor is shown to the person:
# far enough that it may now win or lose conflicts it wouldn't have before.
DRIFT_NOTICE = 0.15

# Outcome -> (weight, whether it is in the source's favour).
OUTCOMES = {
    "answer_won": (1.0, True),
    "answer_lost": (1.0, False),
    "retracted": (0.5, False),
    "confirmed": (0.25, True),
    "corrected": (0.25, False),
    "rejected": (0.25, False),
    "overruled": (0.25, False),
}


def prior_weight(anchored_by: str) -> float:
    return SET_WEIGHT if anchored_by == "set" else START_WEIGHT


def learned(anchor: float, weight: float, good: float, bad: float) -> float:
    """The trust a record of ``good`` and ``bad`` outcomes gives, starting from ``anchor``."""
    return round((weight * anchor + good) / (weight + good + bad), 4)


def own_claims(entries: list[dict]) -> list[str]:
    """The sources whose own claims an entry list holds, each once, in order.

    An entry derived from something else, or repeating a long quote an earlier
    entry already holds, is a copy and doesn't count.
    """
    seen_origins: set[str] = set()
    out: list[str] = []
    for e in entries:
        if e.get("derived_from"):
            continue
        origin = origin_of(e)
        if origin:
            if origin in seen_origins:
                continue
            seen_origins.add(origin)
        if e.get("source") and e["source"] not in out:
            out.append(e["source"])
    return out


def _independent(obs: Observation, belief: Belief) -> bool:
    """Does ``obs`` confirm ``belief`` as a source of its own, not a repeat or a copy?"""
    if obs.derived_from or obs.source in {s.get("source") for s in belief.sources}:
        return False
    origin = origin_of(source_entry(obs))
    return not origin or all(origin_of(s) != origin for s in belief.sources)


_BY = {"retracted": "retracted by", "corrected": "corrected by more trusted",
       "overruled": "overruled in a dispute, after a claim from"}


def _what(b: Belief) -> str:
    return f"{b.subject}.{b.attribute} claim ({b.belief_id})"


def outcomes(obs: Observation, d: Decision, before: dict[str, Belief],
             new_id: Optional[str]) -> list[tuple[str, str, Optional[str], str]]:
    """What a decision by the rules says about the sources involved.

    Returns (source, outcome, belief_id, why) for each source whose record it
    changes. ``before`` holds the beliefs of the slot as they were, by id, and
    ``new_id`` is the belief the decision created, if any.
    """
    out: list[tuple[str, str, Optional[str], str]] = []
    failed = {Action.RETRACT: "retracted", Action.REPLACE: "corrected", Action.RESOLVE: "overruled"}
    for ch in d.changes:
        b = before.get(ch.belief_id)
        if b is None:
            continue
        if ch.add_source and _independent(obs, b):
            out.append((obs.source, "confirmed", b.belief_id, f"its {_what(b)} agreed with "
                        f"{', '.join(own_claims(b.sources)) or 'an earlier claim'}"))
            out += [(s, "confirmed", b.belief_id, f"its {_what(b)} was confirmed by {obs.source}")
                    for s in own_claims(b.sources)]
        if ch.status == Status.REJECTED and b.status != Status.REJECTED and d.action in failed:
            event = failed[d.action]
            out += [(s, event, b.belief_id, f"its {_what(b)} was {_BY[event]} {obs.source}")
                    for s in own_claims(b.sources)]
    if d.action == Action.REJECT and not obs.derived_from:
        target = before.get(d.target) if d.target else None
        what = "retraction" if obs.op == "retract" else "claim"
        against = f" by the much more trusted {_what(target)}" if target else ""
        out.append((obs.source, "rejected", new_id,
                    f"its {obs.subject}.{obs.attribute} {what} was outweighed{against}"))
    return out


_RECORD = (("answer_won", "chosen by the user {n}"), ("answer_lost", "turned down by the user {n}"),
           ("confirmed", "confirmed by other sources {n}"), ("retracted", "retracted {n}"),
           ("corrected", "corrected {n}"), ("rejected", "rejected {n}"),
           ("overruled", "overruled in a dispute {n}"))


def record_text(record: dict[str, int]) -> str:
    """A source's record in words: "chosen by the user 3 times, corrected once"."""
    times = lambda n: "once" if n == 1 else "twice" if n == 2 else f"{n} times"
    return ", ".join(text.format(n=times(record[k])) for k, text in _RECORD if record.get(k))


def drift_note(src: dict) -> str:
    """Why a source is shown as having drifted from its anchor."""
    where = "where the user set it" if src["anchored_by"] == "set" else "where it started"
    way = "risen" if src["drift"] > 0 else "fallen"
    why = record_text(src["record"])
    return (f"Trust has {way} from {src['anchor']:.2f}, {where}, to {src['trust']:.2f}"
            + (f": its claims were {why}." if why else "."))
