"""The full-text index of beliefs, and searching through it."""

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
    assert [r["subject"] for r in MemoryMesh(path).store.search({"python"})] == ["server-a"]


def test_rows_written_without_the_index_are_added_on_open(tmp_path):
    path = str(tmp_path / "m.db")
    m = MemoryMesh(path)
    tell(m, 1, subject="server-a", attribute="python_version", value="3.12")
    m.store.fts = False  # as an older MemoryMesh writing to the same database
    tell(m, 2, subject="payments-db", attribute="port", value="5432")
    m.store.conn.close()
    assert [r["subject"] for r in MemoryMesh(path).store.search({"port"})] == ["payments-db"]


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

