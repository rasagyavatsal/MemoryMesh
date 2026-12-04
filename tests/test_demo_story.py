"""Maya's demo story shows every rule of the memory. Each test checks one beat of it."""

import pytest

from memorymesh import MemoryMesh
from memorymesh.demo import load_demo


@pytest.fixture(scope="module")
def story():
    m = MemoryMesh()
    log = load_demo(m)
    return m, log


def decision(log, subject, attribute, value, project=""):
    hits = [r for r in log if r["fact"]["subject"] == subject and r["fact"]["attribute"] == attribute
            and r["fact"]["value"] == value and r["fact"].get("project", "") == project]
    assert hits, f"no note about {subject}.{attribute}={value}"
    return hits[-1]


def test_a_dated_change_makes_a_dependent_fact_stale(story):
    m, log = story
    upgrade = decision(log, "laptop", "python_version", "3.12")
    assert upgrade["action"] == "replace" and upgrade["stale"]
    assert m.as_of("laptop", "python_version", "2026-07-11")["value"] == "3.11"
    assert m.as_of("laptop", "python_version", "2026-07-13")["value"] == "3.12.4"
    tests = m.current("tests", "pass_on_laptop", project="recipes-app")
    assert tests["status"] == "stale"


def test_what_was_true_differs_from_what_was_believed(story):
    m, _ = story
    true_then = m.as_of("shop-db", "region", "2026-08-05", project="client-shop")
    believed_then = m.believed_at("shop-db", "region", "2026-08-05", project="client-shop")
    assert true_then["value"] == "eu-central-1" and believed_then["value"] == "eu-west-1"


def test_the_same_name_in_two_projects_does_not_conflict(story):
    m, log = story
    assert decision(log, "api", "port", "8000", "recipes-app")["action"] == "add"
    assert decision(log, "api", "port", "3000", "client-api")["action"] == "add"
    assert m.current("api", "port", project="recipes-app")["value"] == "8000"
    assert m.current("api", "port", project="client-api")["value"] == "3000"
    assert decision(log, "api", "port", "3001", "client-api")["action"] == "reject"


def test_staging_and_prod_values_both_hold(story):
    m, log = story
    assert decision(log, "storefront", "deploy_branch", "main", "client-shop")["action"] == "coexist"
    for ctx, branch in (("staging", "develop"), ("prod", "main")):
        assert m.current("storefront", "deploy_branch", ctx, project="client-shop")["value"] == branch


def test_copies_count_once_and_the_docs_correct_the_blogs(story):
    m, log = story
    copies = [r for r in log if r["fact"]["subject"] == "taskweave" and r["action"] == "reinforce"]
    assert len(copies) == 2 and all("not independent" in r["reason"] for r in copies)
    docs = decision(log, "taskweave", "supports_python_3_12", "no")
    assert docs["action"] == "replace" and "Correction" in docs["reason"]
    now = m.current("taskweave", "supports_python_3_12")
    assert now["value"] == "no"
    assert {h["value"]: h["status"] for h in now["history"]}["yes"] == "rejected"


def test_a_value_of_a_multi_valued_attribute_ends(story):
    m, log = story
    assert decision(log, "home-server", "runs", "redis")["action"] == "replace"
    assert m.current("home-server", "runs")["values"] == ["postgres"]
    assert sorted(m.as_of("home-server", "runs", "2026-08-01")["values"]) == ["postgres", "redis"]


def test_a_stated_correction_marks_the_old_value_never_true(story):
    m, log = story
    fix = decision(log, "shop", "deadline", "2026-08-22", "client-shop")
    assert fix["action"] == "replace"
    now = m.current("shop", "deadline", project="client-shop")
    assert now["value"] == "2026-08-22"
    assert {h["value"]: h["status"] for h in now["history"]}["2026-08-15"] == "rejected"


def test_a_retraction_withdraws_a_plan(story):
    m, log = story
    assert decision(log, "app", "hosting", "Vercel", "recipes-app")["action"] == "retract"
    assert m.current("app", "hosting", project="recipes-app")["value"] == "home server"


def test_a_hedged_guess_loses_to_the_config(story):
    m, log = story
    assert decision(log, "payments", "stripe_mode", "test", "client-shop")["action"] == "reject"
    assert m.current("payments", "stripe_mode", "prod", project="client-shop")["value"] == "live"


def test_one_open_question_is_left_for_the_live_demo(story):
    m, _ = story
    open_qs = m.questions("open")
    assert len(open_qs) == 1
    q = open_qs[0]
    assert q["project"] == "client-shop" and "launch_date" in q["question"]
    assert {o["value"] for o in q["options"]} == {"2026-09-01", "2026-09-08"}


def test_facts_about_maya_are_seen_from_every_project(story):
    m, _ = story
    for project in ("client-shop", "client-api", "recipes-app"):
        assert m.current("maya", "package_manager", project=project)["value"] == "pnpm"
    assert m.current("maya", "timezone")["value"] == "Europe/Lisbon"
    assert m.projects() == ["client-api", "client-shop", "recipes-app"]
