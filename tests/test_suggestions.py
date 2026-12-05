"""Alias suggestions for subject names, and for attribute names other subjects use."""

import pytest

from memorymesh import MemoryMesh, review
from memorymesh.normalize import similar_subjects


@pytest.mark.parametrize("new, known", [
    ("srv-a", "server-a"),            # abbreviation by consonants
    ("prod-db", "production-database"),  # abbreviation by prefix, and a known one
    ("server-01", "server-1"),        # the same number written differently
    ("shopdb", "shop-db"),            # the same name without a separator
    ("lb", "load-balancer"),          # initials
    ("db-prod", "prod-db"),           # the same words in another order
    ("billing-servce", "billing-service"),  # a typo in a longer word
    ("k8s-cluster", "kubernetes-cluster"),
])
def test_subject_names_that_may_mean_the_same(new, known):
    assert similar_subjects(new, [known, "laptop"]) == [known]


@pytest.mark.parametrize("new, known", [
    ("api", "app"),               # one letter apart, but short words are different words
    ("shop-db", "shop"),          # a word the other lacks names something else
    ("api-gateway", "api"),
    ("server-a", "server-b"),     # single letters and numbers must be equal
    ("server-1", "server-2"),
    ("cat", "cart"),
    ("api", "application"),       # not the start of the word, and not its consonants
    ("db", "dashboard"),
    ("mysql", "mssql"),
    ("staging", "prod"),
])
def test_subject_names_alike_but_different_are_not_suggested(new, known):
    assert similar_subjects(new, [known]) == []


@pytest.fixture
def m():
    mem = MemoryMesh()
    for name, trust in {"cmdb": 0.95, "deploy-log": 0.9, "standup": 0.7, "slack": 0.5}.items():
        mem.set_trust(name, trust)
    return mem


def fact(m, subject, attribute, value, source, at, **kw):
    return m.ingest({"subject": subject, "attribute": attribute, "value": value,
                     "source": source, "learned_at": at, **kw})


def test_a_new_subject_lists_known_subjects_it_may_name(m):
    fact(m, "server-a", "os", "Ubuntu 22.04", "cmdb", "2026-06-01")
    r = fact(m, "srv-a", "os", "Ubuntu 24.04", "deploy-log", "2026-07-14", valid_from="2026-07-12")
    assert r["similar_subjects"] == [{"subject": "server-a", "project": "",
                                      "attributes": {"os": ["Ubuntu 22.04"]}}]
    # Only when the fact opens the subject: its next attribute doesn't ask again.
    assert "similar_subjects" not in fact(m, "srv-a", "ram", "16GB", "cmdb", "2026-07-15")

    # Once the person confirms, the facts are compared as if told under one name.
    out = m.add_alias("subject", "srv-a", "server-a")
    assert [d["action"] for d in out["decisions"]] == ["replace"]
    assert m.current("server-a", "os")["value"] == "Ubuntu 24.04"


def test_subject_suggestions_look_in_the_project_and_global_facts_only(m):
    fact(m, "server-a", "os", "Ubuntu", "cmdb", "2026-06-01", project="infra")
    fact(m, "home-server", "os", "Debian", "cmdb", "2026-06-02")
    fact(m, "web-server", "os", "Alpine", "cmdb", "2026-06-03", project="other")
    r = fact(m, "srv-a", "os", "Ubuntu", "cmdb", "2026-06-04", project="infra")
    assert [(s["subject"], s["project"]) for s in r["similar_subjects"]] == [("server-a", "infra")]
    # The same name in a project and globally is one subject read through, not an alias.
    assert "similar_subjects" not in fact(m, "home-server", "ram", "8GB", "cmdb", "2026-06-05",
                                          project="infra")
    assert [s["project"] for s in fact(m, "home-srv", "os", "Debian", "cmdb", "2026-06-06",
                                       project="lab")["similar_subjects"]] == [""]
    assert "similar_subjects" not in fact(m, "web-srv", "os", "Alpine", "cmdb", "2026-06-07",
                                          project="infra")


def test_alike_but_different_subjects_are_not_suggested(m):
    fact(m, "api", "port", "8080", "cmdb", "2026-06-01")
    fact(m, "shop", "owner", "alice", "cmdb", "2026-06-02")
    for i, subject in enumerate(("app", "shop-db")):
        assert "similar_subjects" not in fact(m, subject, "port", "80", "cmdb", f"2026-06-0{3 + i}")


# ---------------------------------------------------------------- review

def test_review_suggests_subject_aliases_with_the_later_name_as_the_alias(m):
    fact(m, "server-a", "os", "Ubuntu 22.04", "cmdb", "2026-06-01", project="infra")
    fact(m, "srv-a", "ip", "10.0.0.5", "slack", "2026-06-02", project="infra")
    fact(m, "api", "port", "8080", "cmdb", "2026-06-03", project="infra")
    fact(m, "app", "port", "3000", "cmdb", "2026-06-04", project="infra")
    [s] = m.review("infra")["subject_aliases"]
    assert (s["key"], s["alias"], s["canonical"]) == ("subject_alias:srv-a:server-a", "srv-a", "server-a")
    assert s["subjects"] == [
        {"subject": "srv-a", "project": "infra", "attributes": {"ip": ["10.0.0.5"]}},
        {"subject": "server-a", "project": "infra", "attributes": {"os": ["Ubuntu 22.04"]}}]
    m.decline_review(s["key"])
    assert m.review("infra")["subject_aliases"] == []


def test_review_suggests_attribute_names_other_subjects_use(m):
    fact(m, "server-a", "python_version", "3.10", "cmdb", "2026-06-01")
    fact(m, "server-b", "interpreter", "Python 3.11", "cmdb", "2026-06-02")
    fact(m, "server-a", "disk_type", "ssd", "cmdb", "2026-06-03")
    fact(m, "server-b", "disk_size", "512GB", "cmdb", "2026-06-04")
    [s] = m.review()["aliases"]
    assert (s["alias"], s["canonical"]) == ("interpreter", "python_version")
    assert s["subjects"] == [
        {"subject": "server-a", "project": "", "alias_values": [], "canonical_values": ["3.10"]},
        {"subject": "server-b", "project": "", "alias_values": ["Python 3.11"], "canonical_values": []}]


def test_confirming_a_subject_alias_in_the_terminal_merges_the_subjects(m):
    fact(m, "server-a", "os", "Ubuntu 22.04", "cmdb", "2026-06-01")
    fact(m, "srv-a", "ip", "10.0.0.5", "slack", "2026-06-02")
    said: list[str] = []
    replies = iter(["y"])
    review.run(m, None, 10_000, ask=lambda prompt: next(replies), say=said.append)
    text = "\n".join(said)
    assert "Subjects that may be two names" not in text  # that title is for --list
    assert "'srv-a' may be another name for 'server-a':" in text
    assert "srv-a: ip = 10.0.0.5" in text and "server-a: os = Ubuntu 22.04" in text
    assert m.store.aliases("subject") == {"srv-a": "server-a"}
    assert m.current("server-a", "ip")["value"] == "10.0.0.5"
