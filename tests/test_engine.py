"""Unit tests for the pure decision function and normalisation."""

from memorymesh.engine import EngineConfig, combined_confidence, decide, noisy_or
from memorymesh.models import Action, Belief, Observation, Status
from memorymesh.normalize import (normalize_attribute, normalize_subject, normalize_value,
                                  refines)


def belief(value, status=Status.CURRENT, conf=0.9, context="", valid_from="2026-06-01T00:00:00",
           valid_to=None, source="cmdb", learned="2026-06-01T00:00:00", bid="b1"):
    return Belief(row_id=1, belief_id=bid, version=1, subject="server-a", attribute="python_version",
                  value=value, subject_norm="server-a", attribute_norm="python_version",
                  value_norm=normalize_value(value, "python_version"), context=context,
                  valid_from=valid_from, valid_to=valid_to, recorded_at=learned, retired_at=None,
                  status=status, confidence=conf,
                  sources=[{"source": source, "trust": conf, "certainty": 1.0, "learned_at": learned}],
                  reason="", action="add", observation_id=1)


def obs(value, trust=0.9, learned="2026-06-03T00:00:00", valid_from=None, valid_to=None,
        context="", op="assert", certainty=1.0, source="other", kind=""):
    o = Observation(subject="server-a", attribute="python_version", value=value, source=source,
                    learned_at=learned, valid_from=valid_from or learned, valid_to=valid_to,
                    context=context, op=op, certainty=certainty, kind=kind)
    o.subject_norm, o.attribute_norm = "server-a", "python_version"
    o.value_norm = normalize_value(value, "python_version") if value else ""
    o.trust = trust
    o.valid_from_explicit = valid_from is not None
    return o


# -- normalisation ---------------------------------------------------------
def test_subject_and_attribute_normalisation():
    assert normalize_subject("Server A") == normalize_subject("server_a") == "server-a"
    assert normalize_attribute("Python") == normalize_attribute("python version") == "python_version"


def test_values_are_tokens_not_floats():
    assert normalize_value("Python 3.12", "python_version") == "3 12"
    assert normalize_value("3.10", "python_version") != normalize_value("3.1", "python_version")
    assert normalize_value("16GB", "memory") == normalize_value("16 gb", "memory")


def test_refines():
    assert refines("3 12 4", "3 12")
    assert not refines("3 12", "3 12")
    assert not refines("3 12", "3 1")
    assert refines("postgres 15", "postgres")


def test_only_detail_of_the_same_kind_refines():
    assert refines("us east 1", "us east")
    assert refines("us east 1 b", "us east 1")
    assert refines("europe lisbon", "europe")
    assert not refines("3 12 rolled back", "3 12")
    assert not refines("3 12 lts", "3 12")
    for qualifier in ["not", "except", "false longer", "reverted", "deprecated", "planned"]:
        assert not refines(f"postgres {qualifier}", "postgres"), qualifier


def test_qualifier_is_a_different_value_not_a_refinement():
    d = decide(obs("3.12 (rolled back)", trust=0.7), [belief("3.12", conf=0.7)])
    assert d.action == Action.DISPUTE
    # Nor does the bare value reinforce the qualified one.
    d2 = decide(obs("3.12", trust=0.7), [belief("3.12 (rolled back)", conf=0.7)])
    assert d2.action == Action.DISPUTE


def test_copies_of_one_claim_count_once():
    quote = "Owned by team-y (from the 2025 org chart)."
    copies = [{"source": f"wiki-{i}", "trust": 0.5, "quote": quote} for i in range(5)]
    assert combined_confidence(copies) == 0.5
    stated = [{"source": "wiki-a", "trust": 0.5, "derived_from": "2025 org chart"},
              {"source": "wiki-b", "trust": 0.6, "derived_from": "The 2025 Org Chart"},
              {"source": "alice", "trust": 0.5}]
    assert combined_confidence(stated) == noisy_or(0.6, 0.5)
    # Short quotes are too common to imply copying.
    assert combined_confidence([{"source": "a", "trust": 0.5, "quote": "port 5432"},
                                {"source": "b", "trust": 0.5, "quote": "port 5432"}]) == 0.75


def test_a_copy_adds_no_confidence_and_says_why():
    b = belief("3.12", conf=0.5, source="wiki-a")
    b.sources[0]["derived_from"] = "release notes"
    o = obs("3.12", trust=0.5, source="wiki-b")
    o.derived_from = "release notes"
    d = decide(o, [b])
    assert d.action == Action.REINFORCE and "not independent" in d.reason


def test_noisy_or():
    assert noisy_or(0.5, 0.5) == 0.75
    assert noisy_or() == 0.0


# -- decisions ---------------------------------------------------------------
def test_add_when_slot_empty():
    assert decide(obs("3.10"), []).action == Action.ADD


def test_reinforce_same_value():
    d = decide(obs("Python 3.10"), [belief("3.10")])
    assert d.action == Action.REINFORCE and d.changes[0].add_source


def test_attribute_freshness_window_overrides_the_default():
    # Ten days old: inside the default 14-day window, a much stronger source is a correction.
    ten_days = "2026-06-11T00:00:00"
    d = decide(obs("3.12", trust=0.95, learned=ten_days), [belief("3.10", conf=0.6)])
    assert d.action == Action.REPLACE and d.changes[0].status == Status.REJECTED
    # An attribute with a 3-day window reads the same claim as a change, keeping history.
    fast = obs("3.12", trust=0.95, learned=ten_days)
    fast.freshness_days = 3
    d2 = decide(fast, [belief("3.10", conf=0.6)])
    assert d2.action == Action.REPLACE and d2.changes[0].status == Status.HISTORICAL
    assert "3-day freshness window" in d2.reason
    # Sixty days old with a 90-day window: a much weaker contradiction is rejected, not asked about.
    slow = obs("3.12", trust=0.3, learned="2026-07-31T00:00:00")
    assert decide(slow, [belief("3.10", conf=0.9)]).action == Action.DISPUTE
    slow.freshness_days = 90
    assert decide(slow, [belief("3.10", conf=0.9)]).action == Action.REJECT


def test_stated_change_replaces_and_keeps_history():
    d = decide(obs("3.12", valid_from="2026-07-12T00:00:00", learned="2026-07-14T00:00:00"), [belief("3.10")])
    assert d.action == Action.REPLACE
    assert d.changes[0].status == Status.HISTORICAL
    assert d.changes[0].valid_to == "2026-07-12T00:00:00"
    assert d.slot_changed


def test_much_weaker_contradiction_is_rejected():
    d = decide(obs("3.11", trust=0.5), [belief("3.10", conf=0.95)])
    assert d.action == Action.REJECT
    assert d.new_belief.status == Status.REJECTED


def test_much_stronger_contradiction_is_a_correction():
    d = decide(obs("3.11", trust=0.95), [belief("3.10", conf=0.3)])
    assert d.action == Action.REPLACE
    assert d.changes[0].status == Status.REJECTED  # never true, so not historical


def test_close_trust_contradiction_is_disputed_with_question():
    d = decide(obs("3.11", trust=0.7), [belief("3.10", conf=0.8)])
    assert d.action == Action.DISPUTE
    assert d.open_question and "3.11" in d.open_question


def test_weak_source_claiming_change_is_disputed():
    d = decide(obs("3.12", trust=0.3, valid_from="2026-06-02T00:00:00"), [belief("3.10", conf=0.95)])
    assert d.action == Action.DISPUTE


def test_old_undated_contradiction_asks_whether_it_changed():
    cfg = EngineConfig(freshness_days=14)
    d = decide(obs("3.12", trust=0.7, learned="2026-09-01T00:00:00"), [belief("3.10", conf=0.7)], cfg)
    assert d.action == Action.DISPUTE and "changed or was wrong" in d.reason
    # A much more trusted source is taken at its word that the old value changed.
    d2 = decide(obs("3.12", trust=0.95, learned="2026-09-01T00:00:00"), [belief("3.10", conf=0.6)], cfg)
    assert d2.action == Action.REPLACE and d2.changes[0].status == Status.HISTORICAL


def test_attribute_freshness_window_overrides_the_default():
    # Ten days old: inside the default 14-day window, a much stronger source is a correction.
    ten_days = "2026-06-11T00:00:00"
    d = decide(obs("3.12", trust=0.95, learned=ten_days), [belief("3.10", conf=0.6)])
    assert d.action == Action.REPLACE and d.changes[0].status == Status.REJECTED
    # An attribute with a 3-day window reads the same claim as a change, keeping history.
    fast = obs("3.12", trust=0.95, learned=ten_days)
    fast.freshness_days = 3
    d2 = decide(fast, [belief("3.10", conf=0.6)])
    assert d2.action == Action.REPLACE and d2.changes[0].status == Status.HISTORICAL
    assert "3-day freshness window" in d2.reason
    # Sixty days old with a 90-day window: a much weaker contradiction is rejected, not asked about.
    slow = obs("3.12", trust=0.3, learned="2026-07-31T00:00:00")
    assert decide(slow, [belief("3.10", conf=0.9)]).action == Action.DISPUTE
    slow.freshness_days = 90
    assert decide(slow, [belief("3.10", conf=0.9)]).action == Action.REJECT


def test_stated_change_replaces_and_keeps_history():
    d = decide(obs("3.12", trust=0.7, kind="change"), [belief("3.10", conf=0.7)])
    assert d.action == Action.REPLACE
    assert d.changes[0].status == Status.HISTORICAL and "says the value changed" in d.reason
    # A much weaker source saying so still only opens a question.
    d2 = decide(obs("3.12", trust=0.3, kind="change"), [belief("3.10", conf=0.9)])
    assert d2.action == Action.DISPUTE


def test_stated_correction_is_decided_by_trust_even_when_old():
    old = "2026-09-01T00:00:00"
    d = decide(obs("3.12", trust=0.95, learned=old, kind="correction"), [belief("3.10", conf=0.6)])
    assert d.action == Action.REPLACE and d.changes[0].status == Status.REJECTED
    d2 = decide(obs("3.12", trust=0.7, learned=old, kind="correction"), [belief("3.10", conf=0.7)])
    assert d2.action == Action.DISPUTE
    d3 = decide(obs("3.12", trust=0.7, kind="correction"),
                [belief("3.10", conf=0.7, status=Status.STALE)])
    assert d3.action == Action.DISPUTE


def test_more_specific_value_modifies_same_belief():
    d = decide(obs("3.12.4"), [belief("3.12")])
    assert d.action == Action.MODIFY
    assert d.changes[0].belief_id == "b1" and d.changes[0].value == "3.12.4"


def test_less_specific_value_reinforces():
    d = decide(obs("3.12"), [belief("3.12.4")])
    assert d.action == Action.REINFORCE


def test_other_context_coexists():
    d = decide(obs("3.11", context="staging"), [belief("3.10")])
    assert d.action == Action.COEXIST


def test_closed_past_period_is_historical():
    d = decide(obs("3.8", valid_from="2026-01-01T00:00:00", valid_to="2026-05-01T00:00:00"), [belief("3.10")])
    assert d.action == Action.HISTORICAL
    assert d.new_belief.status == Status.HISTORICAL


def test_stale_belief_is_replaced_by_new_value():
    d = decide(obs("no", trust=0.5), [belief("yes", status=Status.STALE, conf=0.9)])
    assert d.action == Action.REPLACE


def test_reconfirming_stale_belief_makes_it_current():
    d = decide(obs("3.10"), [belief("3.10", status=Status.STALE)])
    assert d.action == Action.REINFORCE and d.changes[0].status == Status.CURRENT


def test_evidence_settles_dispute():
    a = belief("friday", status=Status.DISPUTED, conf=0.7, bid="b1")
    b = belief("thursday", status=Status.DISPUTED, conf=0.5, bid="b2")
    d = decide(obs("friday", trust=0.85), [a, b])
    assert d.action == Action.RESOLVE
    assert {c.belief_id: c.status for c in d.changes} == {"b1": Status.CURRENT, "b2": Status.REJECTED}


def test_retraction_restores_superseded_value():
    old = belief("3.10", status=Status.HISTORICAL, valid_to="2026-07-12T00:00:00", bid="b1")
    new = belief("3.12", valid_from="2026-07-12T00:00:00", bid="b2", source="deploy-log")
    d = decide(obs("3.12", op="retract", source="deploy-log"), [old, new])
    assert d.action == Action.RETRACT
    statuses = {c.belief_id: c.status for c in d.changes}
    assert statuses == {"b2": Status.REJECTED, "b1": Status.CURRENT}


def test_weak_source_cannot_retract_strong_claim_it_did_not_make():
    d = decide(obs("3.10", op="retract", trust=0.3, source="slack"), [belief("3.10", conf=0.95)])
    assert d.action == Action.REJECT


def test_multi_valued_attribute_adds_instead_of_conflicting():
    o = obs("3.12", trust=0.7)
    o.multi_valued = True
    d = decide(o, [belief("3.10", conf=0.9)])
    assert d.action == Action.ADD and d.new_belief.status == Status.CURRENT
    # A closed period for one of the values ends just that value.
    end = obs("3.10", trust=0.7, valid_from=None, valid_to="2026-06-02T00:00:00")
    end.valid_from, end.multi_valued = None, True
    d2 = decide(end, [belief("3.10"), belief("3.12", bid="b2")])
    assert d2.action == Action.REPLACE and d2.changes[0].belief_id == "b1"
    assert d2.changes[0].status == Status.HISTORICAL


def test_retracting_one_side_of_a_dispute_settles_it():
    a = belief("1000", status=Status.DISPUTED, conf=0.7, bid="b1", source="api-docs")
    b = belief("500", status=Status.DISPUTED, conf=0.7, bid="b2", source="gateway-team")
    d = decide(obs("500", op="retract", trust=0.7, source="gateway-team"), [a, b])
    assert d.action == Action.RETRACT
    assert {c.belief_id: c.status for c in d.changes} == {"b2": Status.REJECTED, "b1": Status.CURRENT}
    assert d.close_question and "retraction" in d.close_question and d.restate_question is None


def test_a_retraction_that_leaves_two_disputed_values_keeps_the_question_open():
    a = belief("1000", status=Status.DISPUTED, conf=0.7, bid="b1", source="api-docs")
    b = belief("500", status=Status.DISPUTED, conf=0.7, bid="b2", source="gateway-team")
    c = belief("750", status=Status.DISPUTED, conf=0.7, bid="b3", source="sales")
    d = decide(obs("500", op="retract", trust=0.7, source="gateway-team"), [a, b, c])
    assert {c.belief_id: c.status for c in d.changes} == {"b2": Status.REJECTED}
    assert d.close_question is None
    ids, text = d.restate_question
    assert ids == ["b1", "b3"] and "'500'" not in text and "'1000'" in text and "'750'" in text


def test_a_source_withdrawing_from_a_value_others_back_only_takes_back_its_support():
    b = belief("3.12", conf=0.95)
    b.sources.append({"source": "slack", "trust": 0.5, "certainty": 1.0, "learned_at": "2026-06-02T00:00:00"})
    d = decide(obs("3.12", op="retract", trust=0.5, source="slack"), [b])
    assert d.action == Action.RETRACT and not d.slot_changed
    [ch] = d.changes
    assert ch.status is None and ch.drop_source == "slack"


def test_a_disputed_value_still_backed_by_another_source_stays_disputed():
    a = belief("1000", status=Status.DISPUTED, conf=0.7, bid="b1", source="api-docs")
    a.sources.append({"source": "gateway-team", "trust": 0.7, "certainty": 1.0, "learned_at": "2026-06-02"})
    b = belief("500", status=Status.DISPUTED, conf=0.7, bid="b2", source="sales")
    d = decide(obs("1000", op="retract", trust=0.7, source="gateway-team"), [a, b])
    [ch] = d.changes
    assert ch.belief_id == "b1" and ch.status is None and ch.drop_source == "gateway-team"
    assert d.close_question is None
