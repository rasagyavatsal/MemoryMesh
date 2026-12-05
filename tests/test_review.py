"""The review: pending housekeeping gathered into one list, and gone through with a person."""

import asyncio

import pytest
from mcp import Client

from memorymesh import MemoryMesh, cli, review
from memorymesh.mcp_server import build_server


@pytest.fixture
def m():
    mem = MemoryMesh()
    for name, trust in {"cmdb": 0.95, "standup": 0.7, "slack": 0.5}.items():
        mem.set_trust(name, trust)
    return mem


def fact(m, subject, attribute, value, source, at, **kw):
    return m.ingest({"subject": subject, "attribute": attribute, "value": value,
                     "source": source, "learned_at": at, **kw})


def answers(*replies):
    """An input function that gives these replies in turn, then ends input."""
    it = iter(replies)

    def ask(prompt):
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None
    return ask


def go(m, *replies, project=None, days=90):
    said = []
    out = review.run(m, project, days, ask=answers(*replies), say=said.append)
    return out, "\n".join(said)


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
    review.run(m, list_only=True, say=lambda line: None)
    assert (m.log(), m.snapshot()) == before


# ---------------------------------------------------------------- answering

def test_confirming_an_alias_merges_and_the_question_it_opens_comes_up_next(m):
    # Equally trusted sources, so the merged values open a question.
    fact(m, "server-a", "python_version", "3.10", "standup", "2026-06-01")
    fact(m, "server-a", "interpreter", "Python 3.12", "standup", "2026-06-02")
    out, said = go(m, "y", "1", "c", days=10_000)
    assert "#1 What is the python_version of server-a?" in said
    assert "now an alias of 'python_version'" in said and "comes up next" in said
    now = m.current("server-a", "python_version")
    assert now["status"] == "current" and m.questions("open") == []
    assert out["answered"] == 2


def test_the_alias_can_go_the_other_way_round(m):
    synonyms(m)
    go(m, "r", "")
    assert m.current("server-a", "interpreter")["status"] in ("current", "disputed")
    assert m.store.aliases("attribute") == {"python_version": "interpreter"}


def test_declining_in_the_terminal_remembers_the_answer(m):
    synonyms(m)
    go(m, "n")
    assert m.review()["aliases"] == []
    assert m.store.aliases("attribute") == {}


def test_marking_multi_valued_settles_the_question_so_it_is_not_asked(m):
    services(m)
    out, said = go(m, "y", days=10_000)
    assert sorted(m.current("shop", "services")["values"]) == ["nginx", "redis"]
    assert out == {"answered": 1, "skipped": 0, "items": 1}
    assert "#1" not in said.split("question(s) closed")[1]


def test_answering_a_question_with_the_users_choice(m):
    fact(m, "db", "region", "eu-west-1", "standup", "2026-06-01")
    fact(m, "db", "region", "us-east-1", "standup", "2026-06-02", kind="correction")
    q = m.questions("open")[0]
    pick = next(i for i, o in enumerate(q["options"], 1) if o["value"] == "eu-west-1")
    go(m, "x", str(pick), "w", days=10_000)  # an answer that isn't a choice is asked again
    assert m.current("db", "region")["value"] == "eu-west-1"
    assert m.questions("open") == []


def test_all_of_them_marks_the_attribute_multi_valued(m):
    fact(m, "team", "lead", "ana", "standup", "2026-06-01")
    fact(m, "team", "lead", "bo", "slack", "2026-06-02")
    m.set_trust("slack", 0.7)
    go(m, "a", days=10_000)
    assert m.store.is_multi_valued("lead") and m.questions("open") == []


def test_confirming_a_stale_file_fact_records_the_file_as_it_is_now(m, tmp_path):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("ports: 8000\n")
    fact(m, "api", "port", "8000", "repo", "2026-06-01", from_file=str(compose))
    compose.write_text("ports: 8000\n# a comment\n")
    m.check_files()
    out, said = go(m, "y", days=10_000)
    assert "no longer stale" in said
    assert m.current("api", "port")["status"] == "current"
    assert m.check_files() == []  # not flagged again for the edit just looked past
    assert m.current("api", "port")["beliefs"][0]["sources"][-1]["source"] == "user"


def test_a_changed_value_replaces_the_old_one(m):
    fact(m, "laptop", "shell", "bash", "standup", "2026-01-01")
    go(m, "c", "zsh")
    now = m.current("laptop", "shell")
    assert now["value"] == "zsh" and now["history"][0]["value"] == "bash"


def test_a_changed_value_of_a_multi_valued_attribute_takes_the_old_ones_place(m):
    fact(m, "server", "runs", "nginx", "standup", "2026-01-01", multi_valued=True)
    fact(m, "server", "runs", "cron", "standup", "2026-01-01")
    go(m, "c", "caddy", "")
    assert sorted(m.current("server", "runs")["values"]) == ["caddy", "cron"]


def test_retracting_a_fact_that_no_longer_holds(m):
    fact(m, "laptop", "shell", "bash", "standup", "2026-01-01")
    out, said = go(m, "n")
    assert "retracted" in said and m.current("laptop", "shell")["status"] == "none"


def test_a_retraction_follows_the_trust_rules(m):
    fact(m, "laptop", "shell", "bash", "cmdb", "2026-01-01")
    out, said = go(m, "n")
    assert "refused" in said and m.current("laptop", "shell")["value"] == "bash"


def test_skipping_and_quitting_change_nothing(m):
    synonyms(m)
    services(m)
    before = (m.log(), m.snapshot())
    out, said = go(m, "", "", "q")
    assert out["answered"] == 0 and out["skipped"] == 2
    assert "Answered 0, skipped 2." in said
    go(m)  # end of input stops at once
    assert (m.log(), m.snapshot()) == before


def test_nothing_to_review(m):
    out, said = go(m)
    assert out["items"] == 0 and "Nothing to review in every project." in said


# ---------------------------------------------------------------- command and tool

def test_review_command_lists_or_asks(tmp_path, monkeypatch, capsys):
    db = str(tmp_path / "memory.db")
    assert cli.main(["review", "--db", db]) == 0
    assert "nothing has been remembered yet" in capsys.readouterr().out

    mem = MemoryMesh(db)
    services(mem, project="shop")
    mem.store.conn.close()
    assert cli.main(["review", "--db", db, "--list", "--project", "shop"]) == 0
    out = capsys.readouterr().out
    assert "'services' reads as a list" in out and "2 to review in project 'shop'" in out

    monkeypatch.setattr("builtins.input", answers("y"))
    assert cli.main(["review", "--db", db, "--all"]) == 0
    assert "every project" in capsys.readouterr().out
    mem = MemoryMesh(db)
    assert mem.store.is_multi_valued("services")


def test_review_tool_returns_the_list_and_declines_suggestions(m):
    services(m, project="shop")

    async def call(name, **args):
        async with Client(build_server(m, project="shop")) as client:
            return await client.call_tool(name, args)

    got = asyncio.run(call("review")).structured_content
    assert [s["key"] for s in got["multi_valued"]] == ["multi_valued:services"]
    assert len(got["questions"]) == 1
    asyncio.run(call("decline_suggestion", key="multi_valued:services"))
    assert asyncio.run(call("review")).structured_content["multi_valued"] == []
    bad = asyncio.run(call("decline_suggestion", key="question:1"))
    assert bad.is_error
