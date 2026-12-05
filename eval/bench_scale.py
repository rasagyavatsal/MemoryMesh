"""How MemoryMesh holds up as memory grows: ingest time and query latency.

    python eval/bench_scale.py                       # 10k and 25k observations, a few minutes
    python eval/bench_scale.py --full                # 10k, 25k, 50k and 100k
    python eval/bench_scale.py --sizes 500 --out /tmp/scale   # a quick check

For each size it loads that many synthetic observations into a new file-backed
memory, as ``eval/bench_recall.py`` makes them but with every fact going
through ``--versions`` values, so there is a history for ``as_of`` and ``believed_at`` to
replay. Ingest is timed per observation. Then ``current``, ``as_of``,
``believed_at`` and ``recall`` are each timed on random facts and moments, and
the median and 95th percentile reported. ``recall (broad)`` repeats the queries
of ``bench_recall.py``, some of which match thousands of rows.

Every SQL statement those operations run, and those of one more ingest, is
checked with EXPLAIN QUERY PLAN. A plan that scans a whole table is listed in
the results and makes the run exit with an error.

Results go to ``eval/scale_results.md`` and ``.json``, with the machine they ran
on. With ``--baseline`` (by default ``eval/scale_baseline.json``, if it exists),
the results compare each size with the same size in that earlier run.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from bench_recall import QUERIES, START, facts, slot  # noqa: E402

from memorymesh import MemoryMesh  # noqa: E402

DEFAULT_SIZES = [10_000, 25_000]
FULL_SIZES = [10_000, 25_000, 50_000, 100_000]
OPERATIONS = ["current", "as_of", "believed_at", "recall", "recall (broad)"]


def machine() -> dict:
    """What the numbers ran on, without naming the computer."""
    cpu = platform.processor() or platform.machine()
    try:
        if sys.platform == "darwin":
            cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                 text=True, check=True).stdout.strip() or cpu
        elif Path("/proc/cpuinfo").exists():
            names = re.findall(r"model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text())
            cpu = names[0].strip() if names else cpu
    except (OSError, subprocess.SubprocessError):
        pass
    memory = None
    try:
        memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "memory_gb": round(memory / 2**30) if memory else None,
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version}


def percentiles(times: list[float]) -> dict:
    cuts = statistics.quantiles(times, n=20, method="inclusive")
    return {"p50_ms": round(statistics.median(times), 3), "p95_ms": round(cuts[18], 3)}


class Plans:
    """The statements a piece of work runs, each with its query plan."""

    LITERAL = re.compile(r"'(?:[^']|'')*'|\b\d+(?:\.\d+)?\b")

    def __init__(self, conn: sqlite3.Connection):
        self.conn, self.seen = conn, {}

    def capture(self, work) -> None:
        self.conn.set_trace_callback(lambda sql: self.seen.setdefault(self.LITERAL.sub("?", sql), sql))
        try:
            work()
        finally:
            self.conn.set_trace_callback(None)

    def report(self) -> list[dict]:
        out = []
        for template, sql in self.seen.items():
            if not re.match(r"\s*(SELECT|WITH|INSERT|UPDATE|DELETE)", sql, re.I):
                continue
            plan = [r[3] for r in self.conn.execute("EXPLAIN QUERY PLAN " + sql)]
            # Reading a WITH clause's own rows, or the full-text index, is not reading a table.
            ctes = set(re.findall(r"(\w+)(?:\([^)]*\))?\s+AS\s*\(", sql))
            scans = [p for p in plan if p.startswith("SCAN ") and "VIRTUAL TABLE" not in p
                     and p.split()[1] not in ctes]
            out.append({"sql": " ".join(template.split()), "plan": plan, "scans": scans})
        return out


def run(n: int, versions: int, samples: int, seed: int = 0) -> dict:
    rng = random.Random(seed)
    slots = max(1, n // versions)
    end = START + timedelta(minutes=n)

    def moment() -> str:
        return (START + timedelta(minutes=rng.uniform(0, n))).isoformat(timespec="seconds")

    def some_slot() -> tuple[str, str]:
        return slot(rng.randrange(slots))

    def recall_query() -> str:
        subject, attribute = some_slot()
        return f"{subject} {attribute.split('_')[0]}"

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "scale.db"
        m = MemoryMesh(str(path))
        per_obs = []
        for f in facts(n, versions):
            t = time.perf_counter()
            m.ingest(f)
            per_obs.append(time.perf_counter() - t)
        opened, changed = per_obs[:slots], per_obs[slots:]
        tail = opened[-max(1, len(opened) // 10):]
        counts = {table: m.store.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("observations", "beliefs")}

        def call(name: str) -> tuple:
            """A random call of the operation ``name``: the method and its arguments."""
            if name == "current":
                return m.current, some_slot()
            if name in ("as_of", "believed_at"):
                return getattr(m, name), (*some_slot(), moment())
            return m.recall, (recall_query() if name == "recall" else rng.choice(QUERIES),)

        latency, plans = {}, {}
        for name in OPERATIONS:
            trace = Plans(m.store.conn)
            for _ in range(3):  # what each kind of call runs, on a few different facts
                method, args = call(name)
                trace.capture(lambda method=method, args=args: method(*args))
            plans[name] = trace.report()
            times = []
            for _ in range(samples):
                method, args = call(name)
                t = time.perf_counter()
                method(*args)
                times.append((time.perf_counter() - t) * 1000)
            latency[name] = percentiles(times)

        # One more fact, about a new subject and attribute, as a fact that opens a slot runs.
        trace = Plans(m.store.conn)
        trace.capture(lambda: m.ingest({"subject": "zebra-1", "attribute": "colour", "value": "striped",
                                        "source": "cmdb", "learned_at": end.isoformat()}))
        plans["ingest"] = trace.report()
        m.store.conn.close()
        size_mb = sum(p.stat().st_size for p in Path(tmp).glob("scale.db*")) / 2**20

    def mean_ms(times: list[float]):
        return round(sum(times) / len(times) * 1000, 3) if times else None

    return {"observations": n, "facts": slots, **counts, "db_mb": round(size_mb, 1),
            "ingest": {"total_s": round(sum(per_obs), 2), "mean_ms": mean_ms(per_obs),
                       "new_fact_mean_ms": mean_ms(opened),
                       "new_fact_last_tenth_mean_ms": mean_ms(tail),
                       "change_mean_ms": mean_ms(changed)},
            "latency": latency, "plans": plans}


def markdown(report: dict, baseline: dict | None) -> str:
    mc, runs = report["machine"], report["runs"]
    sizes = [f"{r['observations']:,}" for r in runs]
    sizes = " and ".join(filter(None, [", ".join(sizes[:-1]), sizes[-1]]))
    lines = [
        "# Scale benchmark", "",
        f"Generated by `{report['command']}`.",
        "",
        f"These numbers come from one run on a machine with {mc['cpu']} ({mc['cores']} cores"
        + (f", {mc['memory_gb']} GB of memory" if mc["memory_gb"] else "")
        + f"), running {mc['os']}, Python {mc['python']} and SQLite {mc['sqlite']}. "
        f"Each memory is a SQLite file on local disk, loaded with "
        f"{sizes} synthetic observations about machines "
        f"and services, in which every fact goes through {report['versions']} values. Each query "
        f"latency is the median and 95th percentile of {report['samples']} calls on random facts and "
        f"moments; recall (broad) repeats the queries of `eval/bench_recall.py`, several of which "
        f"share a word with thousands of facts. Ingest is the mean time per observation, then "
        f"split into observations that open a new fact, the last tenth of those (when the "
        f"memory is largest), and observations that change a fact's value.",
        "",
        "| Observations | Facts | Belief rows | DB size | Ingest | New fact | New fact, last tenth | Change |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in runs:
        ing = r["ingest"]
        change = f"{ing['change_mean_ms']:.2f} ms" if ing["change_mean_ms"] is not None else "n/a"
        lines.append(f"| {r['observations']:,} | {r['facts']:,} | {r['beliefs']:,} | {r['db_mb']} MB "
                     f"| {ing['mean_ms']:.2f} ms | {ing['new_fact_mean_ms']:.2f} ms "
                     f"| {ing['new_fact_last_tenth_mean_ms']:.2f} ms | {change} |")
    lines += ["", "| Observations | " + " | ".join(OPERATIONS) + " |",
              "|---:|" + "---:|" * len(OPERATIONS)]
    for r in runs:
        cells = [f"{r['latency'][o]['p50_ms']:.2f} / {r['latency'][o]['p95_ms']:.2f} ms" for o in OPERATIONS]
        lines.append(f"| {r['observations']:,} | " + " | ".join(cells) + " |")
    lines += ["", "Each cell is p50 / p95."]

    if baseline:
        before = {r["observations"]: r for r in baseline["runs"]}
        both = [r for r in runs if r["observations"] in before]
        if both:
            lines += ["", "## Before and after", "", baseline.get("note", "An earlier run."), "",
                      "| Observations | Measure | Before | After |", "|---:|---|---:|---:|"]
            for r in both:
                b = before[r["observations"]]
                rows = [(f"ingest, {label}", b["ingest"][key], r["ingest"][key])
                        for label, key in (("mean", "mean_ms"), ("new fact", "new_fact_mean_ms"),
                                           ("new fact, last tenth", "new_fact_last_tenth_mean_ms"),
                                           ("change", "change_mean_ms"))
                        if b["ingest"].get(key) is not None and r["ingest"].get(key) is not None]
                rows += [(f"{o}, p50", b["latency"][o]["p50_ms"], r["latency"][o]["p50_ms"])
                         for o in OPERATIONS if o in b["latency"]]
                for label, x, y in rows:
                    lines.append(f"| {r['observations']:,} | {label} | {x:.2f} ms | {y:.2f} ms |")
            first = before[both[0]["observations"]]["plans"]
            scans = sorted({f"{op}: `{p['sql']}`" for op, ps in first.items() for p in ps if p["scans"]})
            if scans:
                lines += ["", "Statements that scanned a whole table before:", ""]
                lines += [f"- {s}" for s in scans]

    largest = runs[-1]
    lines += ["", "## Query plans", "",
              f"Every statement each operation ran at {largest['observations']:,} observations, as "
              f"EXPLAIN QUERY PLAN describes it. A plan line starting with SCAN, other than the "
              f"full-text index's own, would mean reading a whole table.", ""]
    for op, ps in largest["plans"].items():
        lines += [f"### {op}", ""]
        for p in ps:
            lines += [f"- `{p['sql']}`"] + [f"  - {step}" for step in p["plan"]]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sizes", type=int, nargs="+", help=f"observation counts (default {DEFAULT_SIZES})")
    ap.add_argument("--full", action="store_true", help=f"run {FULL_SIZES}")
    ap.add_argument("--versions", type=int, default=5, help="values each fact goes through (default 5)")
    ap.add_argument("--samples", type=int, default=200, help="calls timed per operation (default 200)")
    ap.add_argument("--out", default=str(ROOT / "eval" / "scale_results"),
                    help="where to write the results, without .md / .json")
    ap.add_argument("--baseline", help="an earlier results JSON to compare with, or '' for none "
                                       "(default eval/scale_baseline.json, if it exists)")
    args = ap.parse_args(argv)
    sizes = args.sizes or (FULL_SIZES if args.full else DEFAULT_SIZES)
    command = "python eval/bench_scale.py"
    if sizes == FULL_SIZES:
        command += " --full"
    elif sizes != DEFAULT_SIZES:
        command += " --sizes " + " ".join(map(str, sizes))
    command += f" --versions {args.versions}" * (args.versions != 5)
    command += f" --samples {args.samples}" * (args.samples != 200)

    runs = []
    for n in sizes:
        t = time.perf_counter()
        r = run(n, args.versions, args.samples)
        runs.append(r)
        lat = ", ".join(f"{o} {r['latency'][o]['p50_ms']:.2f}/{r['latency'][o]['p95_ms']:.2f}"
                        for o in OPERATIONS)
        print(f"{n:>7,} observations: ingest {r['ingest']['mean_ms']:.2f} ms mean, "
              f"{r['ingest']['new_fact_last_tenth_mean_ms']:.2f} ms per new fact at the end; {lat} ms "
              f"({time.perf_counter() - t:.0f} s)", flush=True)

    report = {"command": command, "machine": machine(), "versions": args.versions,
              "samples": args.samples, "runs": runs}
    default_baseline = ROOT / "eval" / "scale_baseline.json"
    baseline_path = args.baseline if args.baseline is not None else (
        default_baseline if default_baseline.exists() else None)
    baseline = json.loads(Path(baseline_path).read_text()) if baseline_path else None
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    out.with_suffix(".md").write_text(markdown(report, baseline))
    print(f"wrote {out.with_suffix('.md')} and {out.with_suffix('.json')}")

    scans = [(r["observations"], op, p["sql"]) for r in runs for op, ps in r["plans"].items()
             for p in ps if p["scans"]]
    for n, op, sql in scans:
        print(f"full table scan at {n:,} observations in {op}: {sql}", file=sys.stderr)
    return 1 if scans else 0


if __name__ == "__main__":
    sys.exit(main())
