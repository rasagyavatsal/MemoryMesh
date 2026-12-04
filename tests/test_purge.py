"""purge removes a value from everywhere the memory keeps it, and says so in the log."""

import json
from pathlib import Path

import pytest

from memorymesh import MemoryMesh, cli, viewer
from memorymesh.memory import PURGED

# A key a person pasted by mistake. It passes the secret check, as a value stored
# before that check existed would have, so it can only be removed by a purge.
KEY = "Zebra-Quokka-Mango-7731"
NEW_KEY = "Walrus-Falafel-Tulip-0042"
WORDS = [b"quokka", b"falafel", b"Quokka", b"Falafel"]


class Embedder:
    name = "fake"

    def embed(self, texts, kind):
        return [[1.0, float(len(t))] for t in texts]


def told(m, value, source, when, **more):
    return m.ingest({"subject": "office-wifi", "attribute": "network_key", "value": value,
                     "source": source, "learned_at": when,
                     "quote": f"the wifi key is {value}", **more})


@pytest.fixture
def memory(tmp_path):
    """A key that was told twice, depended on, changed, and searched by meaning."""
    db = tmp_path / "memory.db"
    m = MemoryMesh(str(db), embedder=Embedder())
    told(m, KEY, "alice", "2026-08-01")
    told(m, KEY, "bob", "2026-08-05")
    m.ingest({"subject": "printer", "attribute": "network", "value": "office wifi",
              "source": "alice", "learned_at": "2026-08-06",
              "depends_on": [{"subject": "office-wifi", "attribute": "network_key"}]})
    told(m, NEW_KEY, "alice", "2026-08-12", kind="change")
    assert m.recall("wifi key")  # caches embeddings of the descriptions, keys included
    yield m, db
    m.store.conn.close()


def files_of(db: Path) -> bytes:
    return b"".join(p.read_bytes() for p in db.parent.glob(db.name + "*"))


def test_a_purged_value_is_gone_from_every_answer_and_every_table(memory):
    m, db = memory
    assert all(w in files_of(db) for w in WORDS)  # the test can see it before the purge

    out = m.purge("office-wifi", "network_key")
    assert out["versions"] > 2 and {b["status"] for b in out["beliefs"]} == {"current", "historical"}
    assert KEY not in json.dumps(out) and out["compacted"]

    now = m.current("office-wifi", "network_key")
    assert now["status"] == "none" and now["value"] is None
    assert {h["value"] for h in now["history"]} == {PURGED}
    answers = [now, m.as_of("office-wifi", "network_key", "2026-08-03"),
               m.believed_at("office-wifi", "network_key", "2026-08-07"),
               m.believed_at("office-wifi", "network_key", "2026-08-13"),
               m.recall("wifi key"), m.recall("quokka"), m.recall("falafel"),
               m.subject("office-wifi"), m.subject("printer"), m.log(),
               m.slot_versions("office-wifi", "network_key"), m.questions(),
               m.snapshot(), m.snapshot("2026-08-07"), viewer.build(m, "test")]
    text = json.dumps(answers)
    assert KEY not in text and NEW_KEY not in text
    assert m.store.search(["quokka"]) == [] and m.store.search(["falafel"]) == []
    assert m.as_of("office-wifi", "network_key", "2026-08-03")["value"] == PURGED

    dump = "\n".join(m.store.conn.iterdump())
    assert "Quokka" not in dump and "quokka" not in dump and "Falafel" not in dump
    m.store.conn.close()
    assert not any(w in files_of(db) for w in WORDS)


def test_the_log_records_the_purge_without_the_value(memory):
    m, _ = memory
    m.purge("office-wifi", "network_key", at="2026-09-01")
    entry = m.log()[-1]
    assert entry["action"] == "purge" and entry["learned_at"] == "2026-09-01T00:00:00"
    assert entry["payload"]["purge"]["subject"] == "office-wifi"
    assert entry["payload"]["purge"]["attribute"] == "network_key"
    told_it = [e for e in m.log() if e["payload"].get("subject") == "office-wifi"]
    assert told_it and all(e["payload"]["value"] == PURGED == e["payload"]["quote"] for e in told_it)
    rows = m.store.versions(m.current("office-wifi", "network_key")["history"][-1]["belief_id"])
    assert rows[-1].action == "purge" and rows[-1].status.value == "rejected"


def test_dependents_and_their_reasons_lose_the_value_too(memory):
    m, _ = memory
    printer = m.current("printer", "network")
    assert KEY in json.dumps(printer)  # the change made it stale, naming both keys
    m.purge("office-wifi", "network_key")
    printer = m.current("printer", "network")
    assert printer["status"] == "stale" and KEY not in json.dumps(printer)
    assert PURGED in printer["beliefs"][0]["reason"]


def test_only_the_named_value_is_purged(memory):
    m, _ = memory
    out = m.purge("office-wifi", "network_key", value=KEY)
    assert [b["status"] for b in out["beliefs"]] == ["historical"]
    now = m.current("office-wifi", "network_key")
    assert now["value"] == NEW_KEY and now["status"] == "current"
    assert KEY not in json.dumps([now, m.log(), m.snapshot()])
    with pytest.raises(ValueError, match="Nothing to purge"):
        m.purge("office-wifi", "network_key", value=KEY)


def test_a_dry_run_changes_nothing(memory):
    m, _ = memory
    before = json.dumps([m.log(), m.snapshot()])
    plan = m.purge("office-wifi", "network_key", dry_run=True)
    assert plan["dry_run"] and len(plan["beliefs"]) == 2 and KEY not in json.dumps(plan)
    assert json.dumps([m.log(), m.snapshot()]) == before


def test_purging_one_side_of_a_dispute_settles_it():
    m = MemoryMesh()
    for value, source, when in (("alpha", "alice", "2026-08-01"), ("bravo", "bob", "2026-08-02")):
        m.ingest({"subject": "vpn", "attribute": "region", "value": value, "source": source,
                  "learned_at": when, "valid_from": "2026-08-01"})
    assert m.current("vpn", "region")["status"] == "disputed"
    out = m.purge("vpn", "region", value="bravo")
    now = m.current("vpn", "region")
    assert now["value"] == "alpha" and now["status"] == "current" and out["settled"]
    assert m.questions("open") == [] and "bravo" not in json.dumps(m.questions())


def test_a_purge_names_the_project_it_needs(tmp_path):
    m = MemoryMesh()
    for project in ("shop", "blog"):
        m.ingest({"subject": "db", "attribute": "admin_note", "value": f"{project} note",
                  "source": "user", "project": project})
    with pytest.raises(ValueError, match="several projects"):
        m.purge("db", "admin_note")
    out = m.purge("db", "admin_note", project="shop")
    assert out["project"] == "shop"
    assert m.current("db", "admin_note", project="blog")["value"] == "blog note"


def test_the_command_asks_first_and_rewrites_the_page(memory, monkeypatch, capsys):
    m, db = memory
    m.store.conn.close()
    monkeypatch.setattr("webbrowser.open", lambda url: None)
    cli.main(["ui", "--db", str(db), "--no-open"])
    page = db.with_suffix(".html")
    assert KEY in page.read_text()

    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.main(["purge", "office-wifi", "network_key", "--db", str(db)]) == 1
    shown = capsys.readouterr().out
    assert "can't be undone" in shown and "Zebr…31" in shown and KEY not in shown
    assert KEY in page.read_text()

    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli.main(["purge", "office-wifi", "network_key", "--db", str(db)]) == 0
    assert "Purged" in capsys.readouterr().out
    assert KEY not in page.read_text() and NEW_KEY not in page.read_text()
    assert cli.main(["purge", "office-wifi", "network_key", "--db", str(db), "--yes"]) == 1
    assert "Nothing to purge" in capsys.readouterr().out


def test_purge_over_mcp_is_marked_destructive_and_only_on_request():
    import asyncio

    from mcp import Client

    from memorymesh.mcp_server import INSTRUCTIONS, build_server

    m = MemoryMesh()
    told(m, KEY, "alice", "2026-08-01")

    async def go():
        async with Client(build_server(m)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            out = await client.call_tool("purge", {"subject": "office-wifi",
                                                   "attribute": "network_key"})
            again = await client.call_tool("purge", {"subject": "office-wifi",
                                                     "attribute": "network_key"})
            return tools["purge"], out, again
    tool, out, again = asyncio.run(go())
    assert tool.annotations.destructive_hint is True
    assert "explicitly asks" in tool.description and "Only call `purge` when the user explicitly" in INSTRUCTIONS
    assert not out.is_error and KEY not in out.content[0].text
    assert out.structured_content["versions"] == 1
    assert again.is_error and "Nothing to purge" in again.content[0].text
    assert KEY not in json.dumps(m.log())
