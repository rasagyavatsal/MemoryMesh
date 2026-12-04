"""The review: pending housekeeping gathered into one list, and gone through with a person."""

import pytest

from memorymesh import MemoryMesh


@pytest.fixture
def m():
    mem = MemoryMesh()
    for name, trust in {"cmdb": 0.95, "standup": 0.7, "slack": 0.5}.items():
        mem.set_trust(name, trust)
    return mem


def fact(m, subject, attribute, value, source, at, **kw):
    return m.ingest({"subject": subject, "attribute": attribute, "value": value,
                     "source": source, "learned_at": at, **kw})


def synonyms(m):
    fact(m, "server-a", "python_version", "3.10", "cmdb", "2026-06-01")
    fact(m, "server-a", "interpreter", "Python 3.12", "slack", "2026-06-02")


def services(m, project=""):
    fact(m, "shop", "services", "nginx", "standup", "2026-06-03", project=project)
    fact(m, "shop", "services", "redis", "slack", "2026-06-04", project=project)


# ---------------------------------------------------------------- gathering

def test_suggests_an_alias_with_the_later_name_as_the_alias(m):
    synonyms(m)
    [s] = m.review()["aliases"]
    assert (s["alias"], s["canonical"]) == ("interpreter", "python_version")
    assert s["subjects"] == [{"subject": "server-a", "project": "", "alias_values": ["Python 3.12"],
                              "canonical_values": ["3.10"]}]


def test_suggests_multi_valued_for_disputed_attributes_named_like_lists(m):
    services(m)
    fact(m, "team", "members", "ana", "standup", "2026-06-05", project="shop")
    fact(m, "team", "members", "bo", "standup", "2026-06-06", project="shop")
    fact(m, "deploy", "status", "green", "standup", "2026-06-07")
    fact(m, "deploy", "status", "red", "slack", "2026-06-08")
    fact(m, "db", "region", "eu-west-1", "standup", "2026-06-09")
    fact(m, "db", "region", "us-east-1", "slack", "2026-06-10")
    got = m.review()["multi_valued"]
    assert [s["attribute"] for s in got] == ["services", "members"]
    assert got[1]["questions"] == [{"id": 2, "subject": "team", "project": "shop",
                                    "values": ["bo", "ana"]}]


def test_questions_come_oldest_first_and_facts_by_when_last_confirmed(m):
    fact(m, "db", "region", "eu", "standup", "2026-06-01", project="shop")
    fact(m, "db", "region", "us", "standup", "2026-06-02", project="shop")
    fact(m, "laptop", "os", "macOS", "standup", "2026-06-03")
    fact(m, "laptop", "os", "Linux", "standup", "2026-06-04")
    found = m.review("shop")
    assert [q["subject"] for q in found["questions"]] == ["db", "laptop"]  # not project first
    dates = [f["last_confirmed"] for f in m.review("shop", 1)["unconfirmed"]]
    assert dates == sorted(dates)


def test_unconfirmed_facts_need_a_long_silence(m):
    fact(m, "laptop", "timezone", "Europe/Lisbon", "standup", "2026-01-01")
    fact(m, "laptop", "shell", "zsh", "standup", "2026-06-01")
    m.ingest({"subject": "laptop", "attribute": "editor", "value": "vim", "source": "standup"})
    old = [f["attribute"] for f in m.review(unconfirmed_days=90)["unconfirmed"]]
    assert "timezone" in old and "editor" not in old
    assert "shell" not in [f["attribute"] for f in m.review(unconfirmed_days=10_000)["unconfirmed"]]


def test_a_fact_read_from_an_unchanged_file_counts_as_confirmed(m, tmp_path):
    pinned = tmp_path / ".python-version"
    pinned.write_text("3.12\n")
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("ports: 8000\n")
    fact(m, "app", "python_version", "3.12", "repo", "2026-01-01", from_file=str(pinned))
    fact(m, "api", "port", "8000", "repo", "2026-01-02", from_file=str(compose))
    compose.write_text("ports: 9000\n")
    found = m.review()
    assert [f["attribute"] for f in found["unconfirmed"]] == ["port"]
    m.check_files()
    [stale] = m.review()["stale"]
    assert stale["files"] == [str(compose.resolve())] and "has changed" in stale["reason"]
    assert m.review()["unconfirmed"] == []


def test_review_is_scoped_by_project_like_attention(m):
    services(m, project="shop")
    fact(m, "api", "port", "1", "standup", "2026-06-05", project="other")
    fact(m, "api", "port", "2", "standup", "2026-06-06", project="other")
    assert [q["project"] for q in m.review("shop")["questions"]] == ["shop"]
    assert [s["attribute"] for s in m.review("shop")["multi_valued"]] == ["services"]
    assert len(m.review()["questions"]) == 2
    assert m.review("")["questions"] == []


def test_a_declined_suggestion_is_not_raised_again(m):
    synonyms(m)
    services(m)
    for s in m.review()["aliases"] + m.review()["multi_valued"]:
        m.decline_review(s["key"])
    found = m.review()
    assert found["aliases"] == [] and found["multi_valued"] == []
    assert len(found["questions"]) == 1  # the question itself still waits


def test_gathering_changes_nothing(m):
    synonyms(m)
    services(m)
    before = (m.log(), m.snapshot())
    m.review()
    assert (m.log(), m.snapshot()) == before
