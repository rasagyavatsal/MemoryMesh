"""Recall benchmark comparing FTS5-indexed search against full table scans on MemoryDB."""

from __future__ import annotations

import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memorymesh.db import MemoryDB  # noqa: E402

ATTRIBUTES = "python_version port owner os region disk_size ip runtime".split()
KINDS = "laptop api worker cache queue gateway billing search auth mailer scheduler ledger cdn vault metrics router".split()
QUERIES = ["api-42 python", "gateway port", "ledger-31 owner", "cache-7 region", "zebra"]
START = datetime(2026, 7, 1)


def main(n: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = MemoryDB(str(Path(tmp) / "bench.db"))
        t0 = time.perf_counter()
        for i in range(n):
            j, attr = i // len(ATTRIBUTES), ATTRIBUTES[i % len(ATTRIBUTES)]
            subj = f"{KINDS[j % len(KINDS)]}-{j // len(KINDS)}"
            at = (START + timedelta(minutes=i)).isoformat()
            db.apply_op({"action": "add", "subject": subj, "attribute": attr, "value": f"value {i % 97}", "source": "cmdb", "learned_at": at})
        ingest_ms = (time.perf_counter() - t0) / max(1, n) * 1000
        indexed = statistics.median((t := time.perf_counter(), db.search(q), (time.perf_counter() - t) * 1000)[2] for _ in range(10) for q in QUERIES)
        db.fts = False
        scanned = statistics.median((t := time.perf_counter(), db.search(q), (time.perf_counter() - t) * 1000)[2] for _ in range(10) for q in QUERIES)
        db.close()
    print(f"{n} facts\ningest:          {ingest_ms:.2f} ms/fact\nsearch (FTS5):   {indexed:.2f} ms (median)\nsearch (scan):   {scanned:.2f} ms (median)")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 2000)
