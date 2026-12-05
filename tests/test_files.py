"""Facts read from a file go stale when the file changes, and come back when it is read again."""

import asyncio
import json

import pytest
from mcp import Client

from memorymesh import MemoryMesh, hook
from memorymesh.mcp_server import build_server


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "shop"
    (root / ".git").mkdir(parents=True)
    (root / "docker-compose.yml").write_text("services:\n  db:\n    ports: ['5432:5432']\n")
    return root


def read_port(m, repo, value="5432", learned_at="2026-06-01"):
    return m.ingest({"subject": "shop-db", "attribute": "port", "value": value, "source": "compose-file",
                     "project": "shop", "from_file": str(repo / "docker-compose.yml"),
                     "learned_at": learned_at})


def test_an_edited_file_makes_its_facts_and_their_dependents_stale(repo):
    m = MemoryMesh()
    first = read_port(m, repo)
    assert first["belief"]["sources"][0]["file"] == str((repo / "docker-compose.yml").resolve())
    m.ingest({"subject": "shop", "attribute": "db_url", "value": "postgres://localhost:5432/shop",
              "source": "user", "project": "shop", "learned_at": "2026-06-02",
              "depends_on": [{"subject": "shop-db", "attribute": "port"}]})
    assert m.check_files("shop") == []  # nothing changed yet

    (repo / "docker-compose.yml").write_text("services:\n  db:\n    ports: ['6543:5432']\n")
    [hit] = m.check_files("shop")
    assert hit["file"].endswith("docker-compose.yml") and "has changed" in hit["reason"]
    assert len(hit["stale"]) == 1  # the database URL depended on the port
    assert m.current("shop-db", "port", project="shop")["status"] == "stale"
    assert m.current("shop", "db_url", project="shop")["status"] == "stale"
    assert m.check_files("shop") == []  # already stale: not flagged twice

    # Re-reading the file and storing the new value replaces the stale one.
    r = read_port(m, repo, "6543", learned_at=None)
    assert r["action"] == "replace"
    assert m.current("shop-db", "port", project="shop")["value"] == "6543"
    assert m.check_files("shop") == []


def test_reading_the_same_value_again_makes_it_current_with_the_new_hash(repo):
    m = MemoryMesh()
    read_port(m, repo)
    (repo / "docker-compose.yml").write_text("# a comment\nservices:\n  db:\n    ports: ['5432:5432']\n")
    assert len(m.check_files()) == 1
    r = read_port(m, repo, learned_at=None)
    assert r["action"] == "reinforce" and m.current("shop-db", "port", project="shop")["status"] == "current"
    assert m.check_files() == []  # the latest read's hash is the one compared


def test_a_deleted_file_makes_its_facts_stale_and_an_unreadable_one_is_refused(repo):
    m = MemoryMesh()
    read_port(m, repo)
    (repo / "docker-compose.yml").unlink()
    [hit] = m.check_files()
    assert "can no longer be read" in hit["reason"]
    with pytest.raises(ValueError, match="can't read"):
        read_port(m, repo, learned_at=None)


def test_only_the_projects_own_and_global_facts_are_checked(repo, tmp_path):
    m = MemoryMesh()
    read_port(m, repo)
    (repo / "docker-compose.yml").write_text("changed")
    assert m.check_files("another-project") == []
    assert m.current("shop-db", "port", project="shop")["status"] == "current"
    assert len(m.check_files("shop")) == 1


def test_the_session_start_hook_checks_the_files(repo, tmp_path):
    from memorymesh.db import MemoryDB
    db = str(tmp_path / "memory.db")
    m = MemoryDB(db)
    m.apply_op({"action": "add", "subject": "shop-db", "attribute": "port", "value": "5432", "project": "shop",
                "source": "docker-compose", "origin": "file", "from_file": str(repo / "docker-compose.yml"), "learned_at": "2026-08-01"})
    m.close()
    event = json.dumps({"cwd": str(repo), "source": "startup"})
    assert "Stale" not in hook.session_start(event, db=db, auto_sync=False)
    (repo / "docker-compose.yml").write_text("changed")
    text = hook.session_start(event, db=db, auto_sync=False)
    assert "shop-db.port = 5432" in text and "docker-compose.yml has changed" in text
    assert text.count("shop-db.port") == 1  # listed as stale, so not in the profile too


def test_remember_over_mcp_takes_a_path_relative_to_the_project_folder(repo):
    memory = MemoryMesh()
    server = build_server(memory, "shop", str(repo))

    async def go():
        async with Client(server) as client:
            return await client.call_tool("remember", {"subject": "shop-db", "attribute": "port",
                                                       "value": "5432", "from_file": "docker-compose.yml"})
    result = asyncio.run(go())
    assert not result.is_error
    assert result.structured_content["belief"]["sources"][0]["file"] == str((repo / "docker-compose.yml").resolve())
