"""Recall benchmark comparing FTS5-indexed search against full scans."""

from __future__ import annotations

import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memorymesh import MemoryMesh  # noqa: E402

ATTRIBUTES = "python_version port owner os region disk_size ip runtime".split()
KINDS = "laptop api worker cache queue gateway billing search auth mailer scheduler ledger cdn vault metrics router store crawler notifier importer".split()
QUERIES = ["api-42 python", "gateway port", "who owns ledger-31", "cache-7 region", "zebra"]
START = datetime(2026, 7, 1)


def slot(s: int) -> tuple[str, str]:
    j = s // len(ATTRIBUTES)
    return f"{KINDS[j % len(KINDS)]}-{j // len(KINDS)}", ATTRIBUTES[s % len(ATTRIBUTES)]


def facts(n: int, versions: int = 1):
    slots = max(1, n // versions)
    for i in range(n):
        s, v = i % slots, i // slots
        subj, attr = slot(s)
        at = (START + timedelta(minutes=i)).isoformat()
        yield {"subject": subj, "attribute": attr, "value": f"value {(s + v) % 97}", "source": "cmdb", "learned_at": at, **({"kind": "change", "valid_from": at} if v else {})}


time_recall = lambda m, rounds=20: statistics.median((t := time.perf_counter(), m.recall(q), (time.perf_counter() - t) * 1000)[2] for _ in range(rounds) for q in QUERIES)


def main(n: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        m = MemoryMesh(str(Path(tmp) / "bench.db"))
        t = time.perf_counter()
        m.ingest_many(facts(n))
        ingest, rows, indexed = (time.perf_counter() - t) / n * 1000, m.store.one("SELECT count(*) FROM beliefs")[0], time_recall(m)
        m.store.fts = False
        scanned = time_recall(m)
        m.store.conn.close()
    print(f"{n} facts, {rows} belief rows\ningest:            {ingest:.2f} ms per fact\nrecall, indexed:   {indexed:.2f} ms (median)\nrecall, full scan: {scanned:.2f} ms (median)")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 5000)
