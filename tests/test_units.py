"""Quantities with units are compared by amount, and only when both clearly are quantities."""

import sqlite3

from memorymesh.memory import MemoryMesh
from memorymesh.normalize import normalize_value, quantity


def same(a: str, b: str, attribute: str = "") -> bool:
    return normalize_value(a, attribute) == normalize_value(b, attribute)


def test_byte_sizes_are_1024_based_in_either_spelling():
    assert same("16GB", "16384 MB", "memory")
    assert same("16 GiB", "16GB", "memory")
    assert same("16,384 MB", "16 gb", "memory")
    assert same("1.5 GB", "1536 MB")
    assert same("2 TiB", "2048 GB")
    assert not same("16GB", "32GB", "memory")
    assert not same("16GB", "16000 MB", "memory")


def test_durations_and_frequencies():
    assert same("30s", "30000 ms", "timeout")
    assert same("30 seconds", "30 sec", "timeout")
    assert same("1.5 h", "90 min")
    assert same("2 days", "48 hours")
    assert same("1 week", "7d")
    assert same("2.4 GHz", "2400 MHz")
    assert not same("30s", "30 min", "timeout")


def test_different_dimensions_never_match():
    assert not same("1 kb", "1 s")
    assert not same("1000 ms", "1000 mhz")


def test_only_a_plain_quantity_is_converted():
    # More than a number and a unit: compared as words, as before.
    assert quantity("16 GB DDR5") is None
    assert quantity("about 16 GB") is None
    assert quantity("16 / 32 GB") is None
    # No unit, an unknown unit, or one that could mean two things.
    assert quantity("3.12") is None
    assert quantity("16 cores") is None
    assert quantity("5 m") is None
    # Gigabits are not gigabytes.
    assert quantity("16 Gb") == ("gbit", "16")
    assert not same("16 Gb", "16384 MB") and same("1 Gb", "1000 Mbit")
    # The attribute's own name around the quantity is fine.
    assert same("memory: 16GB", "16384 MB", "memory")


def test_versions_are_not_quantities():
    assert normalize_value("Python 3.12", "python_version") == "3 12"
    assert not same("3.10", "3.1", "python_version")


def test_restating_a_size_in_other_units_reinforces_it():
    m = MemoryMesh()
    m.ingest({"subject": "server-a", "attribute": "memory", "value": "16GB",
              "source": "standup", "learned_at": "2026-07-01"})
    r = m.ingest({"subject": "server-a", "attribute": "memory", "value": "16384 MB",
                  "source": "standup", "learned_at": "2026-07-02"})
    assert r["action"] == "reinforce"
    now = m.current("server-a", "memory")
    assert now["status"] == "current" and now["value"] == "16GB"
    r = m.ingest({"subject": "server-a", "attribute": "memory", "value": "32 GB",
                  "source": "deploy-log", "learned_at": "2026-07-03", "kind": "change"})
    assert r["action"] == "replace"


def test_an_older_memory_compares_its_stored_values_by_the_new_rules(tmp_path):
    db = str(tmp_path / "memory.db")
    m = MemoryMesh(db)
    m.ingest({"subject": "server-a", "attribute": "memory", "value": "16384 MB",
              "source": "standup", "learned_at": "2026-07-01"})
    m.store.conn.close()
    # As an older MemoryMesh stored it: compared by its words, rules not recorded.
    conn = sqlite3.connect(db)
    conn.execute("UPDATE beliefs SET value_norm = '16384 mb'")
    conn.execute("DELETE FROM meta WHERE key = 'value_norm_rules'")
    conn.commit()
    conn.close()

    m = MemoryMesh(db)
    assert m.store.get_meta("value_norm_rules") == "2"
    r = m.ingest({"subject": "server-a", "attribute": "memory", "value": "16GB",
                  "source": "standup", "learned_at": "2026-07-02"})
    assert r["action"] == "reinforce"
    assert m.current("server-a", "memory")["value"] == "16384 MB"
    assert m.recall("server-a memory")
