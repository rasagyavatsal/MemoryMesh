"""Scale benchmark: ingest latency and bitemporal query latency on MemoryDB."""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memorymesh.db import MemoryDB  # noqa: E402

START = datetime(2026, 7, 1)


def run(n: int = 5000) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        db = MemoryDB(str(Path(tmp) / "scale.db"))
        t0 = time.perf_counter()
        for i in range(n):
            at = (START + timedelta(minutes=i)).isoformat()
            db.apply_op({"action": "add", "subject": f"srv-{i // 5}", "attribute": f"attr_{i % 5}", "value": f"v{i}", "source": "cmdb", "learned_at": at})
        ingest_ms = (time.perf_counter() - t0) / max(1, n) * 1000
        cur_ms = statistics.median((t := time.perf_counter(), db.current(f"srv-{i}", "attr_0"), (time.perf_counter() - t) * 1000)[2] for i in range(min(50, n // 5 or 1)))
        as_of_ms = statistics.median((t := time.perf_counter(), db.as_of(f"srv-{i}", "attr_0", "2026-07-02"), (time.perf_counter() - t) * 1000)[2] for i in range(min(50, n // 5 or 1)))
        bel_ms = statistics.median((t := time.perf_counter(), db.believed_at(f"srv-{i}", "attr_0", "2026-07-02"), (time.perf_counter() - t) * 1000)[2] for i in range(min(50, n // 5 or 1)))
        search_ms = statistics.median((t := time.perf_counter(), db.search(f"srv-{i}"), (time.perf_counter() - t) * 1000)[2] for i in range(min(50, n // 5 or 1)))
        db.close()
    return {"n": n, "ingest_ms": round(ingest_ms, 3), "current_ms": round(cur_ms, 3), "as_of_ms": round(as_of_ms, 3), "believed_at_ms": round(bel_ms, 3), "search_ms": round(search_ms, 3)}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--size", type=int, default=5000)
    args = p.parse_args()
    res = run(args.size)
    for k, v in res.items():
        print(f"{k:<15} {v}")


if __name__ == "__main__":
    main()
