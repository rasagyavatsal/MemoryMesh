"""How long recall takes as memory grows, with and without the full-text index.

    python eval/bench_recall.py [facts]

Stores ``facts`` synthetic facts (5000 by default) about machines and services,
then times recall for a handful of queries, first through the index and then
reading every live row, as recall did before the index. Part of the scale benchmark asked
for in issue #3; ingest is timed too, since every fact goes through the
conflict rules.
"""

from __future__ import annotations

import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh import MemoryMesh  # noqa: E402

ATTRIBUTES = ["python_version", "port", "owner", "os", "region", "disk_size", "ip", "runtime"]
KINDS = ["laptop", "api", "worker", "cache", "queue", "gateway", "billing", "search", "auth",
         "mailer", "scheduler", "ledger", "cdn", "vault", "metrics", "router", "store", "crawler",
         "notifier", "importer"]
# A rare word, a common attribute word, a question, and a word nothing contains.
QUERIES = ["api-42 python", "gateway port", "who owns ledger-31", "cache-7 region", "zebra"]


START = datetime(2026, 7, 1)


def slot(s: int) -> tuple[str, str]:
    """The subject and attribute of the ``s``-th fact: eight attributes per subject."""
    j = s // len(ATTRIBUTES)
    return f"{KINDS[j % len(KINDS)]}-{j // len(KINDS)}", ATTRIBUTES[s % len(ATTRIBUTES)]


def facts(n: int, versions: int = 1):
    """``n`` observations, one a minute from ``START``.

    With ``versions`` above 1 they cover ``n // versions`` facts, and each later
    round says every fact's value changed, so the memory keeps a history to replay.
    """
    slots = max(1, n // versions)
    for i in range(n):
        s, v = i % slots, i // slots
        subject, attribute = slot(s)
        at = (START + timedelta(minutes=i)).isoformat()
        f = {"subject": subject, "attribute": attribute, "value": f"value {(s + v) % 97}",
             "source": "cmdb", "learned_at": at}
        if v:
            f.update(kind="change", valid_from=at)
        yield f


def time_recall(m: MemoryMesh, rounds: int = 20) -> float:
    """Median milliseconds per recall over the queries."""
    times = []
    for _ in range(rounds):
        for q in QUERIES:
            t = time.perf_counter()
            m.recall(q)
            times.append((time.perf_counter() - t) * 1000)
    return statistics.median(times)


def main(n: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        m = MemoryMesh(str(Path(tmp) / "bench.db"))
        t = time.perf_counter()
        m.ingest_many(facts(n))
        ingest = (time.perf_counter() - t) / n * 1000
        rows = m.store.conn.execute("SELECT count(*) FROM beliefs").fetchone()[0]
        indexed = time_recall(m)
        m.store.fts = False
        scanned = time_recall(m)
        m.store.conn.close()
    print(f"{n} facts, {rows} belief rows")
    print(f"ingest:            {ingest:.2f} ms per fact")
    print(f"recall, indexed:   {indexed:.2f} ms (median)")
    print(f"recall, full scan: {scanned:.2f} ms (median)")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 5000)
