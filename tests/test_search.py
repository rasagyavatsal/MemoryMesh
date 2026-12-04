"""Recall through the full-text index, and the compact results it returns."""

from memorymesh import MemoryMesh


def tell(m, day, **fact):
    return m.ingest({"source": "cmdb", "learned_at": f"2026-07-{day:02d}", **fact})


def test_search_returns_only_rows_sharing_a_word(tmp_path):
    m = MemoryMesh(str(tmp_path / "m.db"))
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    tell(m, 2, subject="payments-db", attribute="port", value="5432")
    tell(m, 3, subject="api", attribute="port", value="8000", project="client-shop")
    assert [r["subject"] for r in m.store.search({"python"})] == ["server-a"]
    assert {r["subject"] for r in m.store.search({"port"})} == {"payments-db", "api"}
    assert [r["subject"] for r in m.store.search({"shop"})] == ["api"]  # the project is indexed
    assert m.store.search({"nothing"}) == [] and m.store.search(set()) == []


def test_an_existing_database_gets_the_index_on_open(tmp_path):
    path = str(tmp_path / "m.db")
    m = MemoryMesh(path)
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    m.store.conn.execute("DROP TABLE beliefs_fts")  # as a database from before the index
    m.store.commit()
    m.store.conn.close()
    reopened = MemoryMesh(path)
    assert reopened.recall("server-a python")[0]["value"] == "3.12"


def test_rows_written_without_the_index_are_added_on_open(tmp_path):
    path = str(tmp_path / "m.db")
    m = MemoryMesh(path)
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    m.store.fts = False  # as an older MemoryMesh writing to the same database
    tell(m, 2, subject="payments-db", attribute="port", value="5432")
    m.store.conn.close()
    assert MemoryMesh(path).recall("payments-db port")[0]["value"] == "5432"


def test_a_rolled_back_write_leaves_nothing_in_the_index():
    m = MemoryMesh()
    m.store.insert_row(belief_id="b1", version=1, subject="ghost", attribute="port", value="1",
                       subject_norm="ghost", attribute_norm="port", value_norm="1", context="",
                       valid_from=None, valid_to=None, recorded_at="2026-07-01T00:00:00",
                       status="current", confidence=0.5, sources=[], reason="", action="add",
                       observation_id=None)
    m.store.rollback()
    assert m.store.conn.execute("SELECT count(*) FROM beliefs_fts WHERE beliefs_fts MATCH 'ghost'"
                                ).fetchone()[0] == 0


def test_an_alias_merge_moves_facts_in_the_index():
    m = MemoryMesh()
    tell(m, 1, subject="srv-a", attribute="python_version", value="3.12")
    m.add_alias("subject", "srv-a", "server-a")
    hit = m.recall("server")[0]
    assert (hit["subject"], hit["value"]) == ("server-a", "3.12")
    assert m.recall("srv") == []  # the old name's rows are retired
    assert m.store.search({"srv"}, at="2026-07-01T12:00:00")[0]["subject_norm"] == "srv-a"


def test_recall_returns_compact_results():
    m = MemoryMesh()
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    hit = m.recall("server-a python")[0]
    assert hit == {"subject": "server-a", "attribute": "python_version", "value": "3.12",
                   "status": "current", "context": "", "project": ""}


def test_compact_results_list_values_when_there_is_no_single_one():
    m = MemoryMesh()
    m.set_trust("alice", 0.7)
    m.set_trust("bob", 0.7)
    m.ingest({"subject": "api", "attribute": "port", "value": "8080", "source": "alice",
              "learned_at": "2026-07-01"})
    m.ingest({"subject": "api", "attribute": "port", "value": "9090", "source": "bob",
              "learned_at": "2026-07-02"})
    hit = m.recall("api port")[0]
    assert hit["status"] == "disputed" and hit["value"] is None
    assert set(hit["values"]) == {"8080", "9090"}


def test_recall_picks_the_value_for_the_context():
    m = MemoryMesh()
    tell(m, 1, subject="db", attribute="region", value="us-east-1", context="prod")
    tell(m, 2, subject="db", attribute="region", value="eu-west-1", context="staging")
    hit = m.recall("db region", context="staging")[0]
    assert hit["value"] == "eu-west-1" and hit["context"] == "staging"
    assert m.recall("db region")[0]["status"] == "context_dependent"


def test_recall_still_works_without_fts5():
    m = MemoryMesh()
    m.store.fts = False
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    assert m.recall("server-a python")[0]["value"] == "3.12"

