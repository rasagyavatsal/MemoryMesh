"""The scale benchmark, run at a tiny size so it keeps working."""

import importlib.util
import json
from pathlib import Path

EVAL = Path(__file__).resolve().parent.parent / "eval"


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_scale_benchmark_runs_and_finds_no_full_table_scan(tmp_path, capsys):
    bench = load("bench_scale")
    out = tmp_path / "scale"
    assert bench.main(["--sizes", "300", "--samples", "5", "--out", str(out), "--baseline", ""]) == 0
    report = json.loads(out.with_suffix(".json").read_text())
    (run,) = report["runs"]
    assert run["observations"] == 300 and run["facts"] == 60
    assert set(run["latency"]) == set(bench.OPERATIONS)
    assert all(v["p95_ms"] >= v["p50_ms"] > 0 for v in run["latency"].values())
    assert set(run["plans"]) == set(bench.OPERATIONS) | {"ingest"}
    assert all(run["plans"][op] for op in run["plans"])
    assert "## Query plans" in out.with_suffix(".md").read_text()


def test_the_recall_benchmark_keeps_its_interface(capsys):
    load("bench_recall").main(50)
    assert "recall, indexed" in capsys.readouterr().out
