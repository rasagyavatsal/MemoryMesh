"""Project scope: one memory spans a person's projects without mixing them up."""

import pytest

from memorymesh import MemoryMesh


@pytest.fixture
def m():
    m = MemoryMesh()
    m.set_trust("terminal", 0.95)
    m.set_trust("maya", 0.8)
    return m


def tell(m, day, **fact):
    return m.ingest({"source": "maya", "learned_at": f"2026-07-{day:02d}", **fact})


def test_same_name_in_two_projects_does_not_conflict(m):
    a = tell(m, 1, subject="api", attribute="port", value="8000", project="recipes-app")
    b = tell(m, 2, subject="api", attribute="port", value="3000", project="client-api")
    assert a["action"] == "add" and b["action"] == "add"
    assert m.questions("open") == []
    assert m.current("api", "port", project="recipes-app")["value"] == "8000"
    assert m.current("api", "port", project="client-api")["value"] == "3000"
    assert m.current("api", "port", project="client-api")["project"] == "client-api"


def test_the_conflict_rules_still_apply_inside_a_project(m):
    m.set_trust("colleague", 0.75)
    tell(m, 1, subject="api", attribute="port", value="8000", project="recipes-app")
    clash = m.ingest({"subject": "api", "attribute": "port", "value": "8080", "source": "colleague",
                      "learned_at": "2026-07-02", "project": "recipes-app"})
    assert clash["action"] == "dispute"
    qs = m.questions("open", project="recipes-app")
    assert len(qs) == 1 and qs[0]["project"] == "recipes-app" and qs[0]["subject"] == "api"
    assert m.questions("open", project="client-api") == []


def test_reads_look_at_the_project_first_then_global_facts(m):
    tell(m, 1, subject="maya", attribute="package_manager", value="pnpm")
    tell(m, 2, subject="maya", attribute="package_manager", value="npm", project="client-shop")
    assert m.current("maya", "package_manager", project="client-shop")["value"] == "npm"
    # A project with no value of its own falls back to the global one.
    other = m.current("maya", "package_manager", project="recipes-app")
    assert other["value"] == "pnpm" and other["project"] == ""
    assert m.current("maya", "package_manager")["value"] == "pnpm"


def test_without_a_project_a_name_known_in_one_project_is_found_there(m):
    tell(m, 1, subject="shop-db", attribute="host", value="db1.example", project="client-shop")
    assert m.current("shop-db", "host")["value"] == "db1.example"
    tell(m, 2, subject="api", attribute="port", value="8000", project="recipes-app")
    tell(m, 3, subject="api", attribute="port", value="3000", project="client-api")
    ans = m.current("api", "port")
    assert ans["status"] == "none" and "several projects" in ans["note"]


def test_describe_subject_merges_project_and_global_facts(m):
    tell(m, 1, subject="laptop", attribute="os", value="macOS")
    tell(m, 2, subject="laptop", attribute="node_version", value="20", project="client-shop")
    facts = {f["attribute"]: f["value"] for f in m.subject("laptop", project="client-shop")}
    assert facts == {"node_version": "20", "os": "macOS"}
    assert [f["attribute"] for f in m.subject("laptop")] == ["os"]


def test_recall_ranks_the_current_project_first(m):
    tell(m, 1, subject="api", attribute="port", value="8000", project="recipes-app")
    tell(m, 2, subject="api", attribute="port", value="3000", project="client-api")
    hits = m.recall("api port", project="client-api")
    assert hits[0]["value"] == "3000" and hits[0]["project"] == "client-api"
    hits = m.recall("api port", project="recipes-app")
    assert hits[0]["value"] == "8000"


def test_a_project_fact_can_depend_on_a_global_one(m):
    tell(m, 1, subject="laptop", attribute="python_version", value="3.11")
    tell(m, 2, subject="tests", attribute="pass_on_laptop", value="yes", project="recipes-app",
         depends_on=[{"subject": "laptop", "attribute": "python_version"}])
    m.ingest({"subject": "laptop", "attribute": "python_version", "value": "3.12",
              "source": "terminal", "learned_at": "2026-07-14", "valid_from": "2026-07-12"})
    assert m.current("tests", "pass_on_laptop", project="recipes-app")["status"] == "stale"
    seen = m.attention("recipes-app")
    assert [s["attribute"] for s in seen["stale"]] == ["pass_on_laptop"]
    assert m.attention("client-api")["stale"] == []


def test_a_subject_alias_applies_in_every_project(m):
    tell(m, 1, subject="srv", attribute="os", value="debian", project="client-api")
    out = m.add_alias("subject", "srv", "home-server")
    assert out["moved"]
    assert m.current("home-server", "os", project="client-api")["value"] == "debian"


def test_graph_and_answers_name_the_project(m):
    tell(m, 1, subject="api", attribute="port", value="8000", project="Recipes App")
    g = m.snapshot()
    assert g["projects"] == ["recipes-app"]
    assert any(n["type"] == "subject" and n["label"] == "api (recipes-app)" for n in g["nodes"])
    assert m.projects() == ["recipes-app"]


def test_project_is_the_git_repository_or_folder_name(tmp_path, monkeypatch):
    from pathlib import Path

    from memorymesh.paths import detect_project
    repo = tmp_path / "Client API"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "deep").mkdir(parents=True)
    assert detect_project(str(repo / "src" / "deep")) == "client-api"
    plain = tmp_path / "recipes_app"
    plain.mkdir()
    assert detect_project(str(plain)) == "recipes-app"
    assert detect_project(str(Path.home())) == ""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    assert detect_project() == "client-api"
