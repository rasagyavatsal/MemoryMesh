"""Evaluation harness: score MemoryMesh against simpler memories.

Each scenario feeds the same observations, in the same order, to every
system, then asks the same queries. An answer is correct only if it matches
every key in the expectation:

* ``value``  - the single answer, compared after normalisation. A system that
  returns several conflicting values has not given a single answer.
  ``value: null`` means the correct answer is "nothing is known".
* ``status`` - e.g. ``disputed`` or ``stale``. Systems that cannot flag
  uncertainty fail these; that is the capability being measured.
* ``values`` - every listed value must appear among the returned candidates.
* ``scheduled`` - every listed value must be reported as an upcoming change
  (a value announced for a later date that is not yet in force).

Baselines get the same normalisation (aliases, "Python 3.12" == "3.12"), so
the comparison isolates conflict handling.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Callable

from .baselines import AppendOnlyMemory, LatestWriteWinsMemory
from .memory import MemoryMesh
from .normalize import normalize_attribute, normalize_value

DEFAULT_SCENARIOS = Path(__file__).resolve().parent.parent / "eval" / "scenarios.json"


def _mm_factory(sources: dict) -> MemoryMesh:
    m = MemoryMesh()
    for name, trust in sources.items():
        m.set_trust(name, trust)
    return m


SYSTEMS: dict[str, Callable[[dict], object]] = {
    "MemoryMesh": _mm_factory,
    "Latest-write-wins": lambda sources: LatestWriteWinsMemory(),
    "Append-only": lambda sources: AppendOnlyMemory(),
}


def check(answer: dict, expect: dict, attribute: str) -> tuple[bool, str]:
    a_norm = normalize_attribute(attribute)
    n = lambda v: normalize_value(str(v), a_norm)
    got_vals = answer.get("values") or []
    if "value" in expect:
        if expect["value"] is None:
            if got_vals:
                return False, f"expected nothing, got {got_vals}"
        elif answer.get("value") is None or n(answer["value"]) != n(expect["value"]):
            return False, f"expected value {expect['value']!r}, got {answer.get('value')!r} (values {got_vals})"
    if "status" in expect and answer.get("status") != expect["status"]:
        return False, f"expected status {expect['status']!r}, got {answer.get('status')!r}"
    if "values" in expect:
        missing = {n(v) for v in expect["values"]} - {n(v) for v in got_vals}
        if missing:
            return False, f"missing candidate values {sorted(missing)}"
    if "scheduled" in expect:
        upcoming = [s["value"] for s in answer.get("scheduled") or []]
        missing = {n(v) for v in expect["scheduled"]} - {n(v) for v in upcoming}
        if missing:
            return False, f"missing scheduled values {sorted(missing)} (scheduled {upcoming})"
    return True, "ok"


def _ask(system, q: dict) -> dict:
    kw = {"context": q.get("context")}
    if q["type"] == "current":
        return system.current(q["subject"], q["attribute"], **kw)
    if q["type"] == "as_of":
        return system.as_of(q["subject"], q["attribute"], q["when"], **kw)
    if q["type"] == "believed_at":
        return system.believed_at(q["subject"], q["attribute"], q["at"], **kw)
    raise ValueError(f"unknown query type {q['type']}")


def run(path: Path | str = DEFAULT_SCENARIOS) -> dict:
    data = json.loads(Path(path).read_text())
    sources = data.get("sources", {})
    details = []
    totals = {name: [0, 0] for name in SYSTEMS}
    by_cat: dict[str, dict[str, list[int]]] = defaultdict(lambda: {n: [0, 0] for n in SYSTEMS})
    by_scenario = {name: 0 for name in SYSTEMS}

    for sc in data["scenarios"]:
        for name, factory in SYSTEMS.items():
            system = factory({**sources, **sc.get("sources", {})})
            for obs in sc["observations"]:
                system.ingest(dict(obs))
            all_ok = True
            for i, q in enumerate(sc["queries"]):
                ok, why = check(_ask(system, q), q["expect"], q["attribute"])
                all_ok &= ok
                totals[name][0] += ok
                totals[name][1] += 1
                by_cat[sc["category"]][name][0] += ok
                by_cat[sc["category"]][name][1] += 1
                details.append({"scenario": sc["id"], "name": sc["name"], "category": sc["category"],
                                "query": i, "type": q["type"], "system": name, "ok": ok, "why": why})
            by_scenario[name] += all_ok

    return {
        "n_scenarios": len(data["scenarios"]),
        "n_queries": totals["MemoryMesh"][1],
        "totals": {k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 3)} for k, v in totals.items()},
        "scenarios_fully_correct": by_scenario,
        "by_category": {c: {k: {"correct": v[0], "total": v[1]} for k, v in d.items()} for c, d in by_cat.items()},
        "details": details,
    }


def format_table(res: dict) -> str:
    names = list(SYSTEMS)
    w = max(len(c) for c in res["by_category"]) + 2
    lines = [f"MemoryMesh eval: {res['n_scenarios']} scenarios, {res['n_queries']} queries", ""]
    header = "Category".ljust(w) + "".join(n.rjust(20) for n in names)
    lines += [header, "-" * len(header)]
    for cat, d in sorted(res["by_category"].items()):
        cells = "".join(f"{d[n]['correct']}/{d[n]['total']}".rjust(20) for n in names)
        lines.append(cat.ljust(w) + cells)
    lines.append("-" * len(header))
    lines.append("Query accuracy".ljust(w) + "".join(
        f"{res['totals'][n]['accuracy'] * 100:.1f}%".rjust(20) for n in names))
    lines.append("Scenarios all-correct".ljust(w) + "".join(
        f"{res['scenarios_fully_correct'][n]}/{res['n_scenarios']}".rjust(20) for n in names))
    return "\n".join(lines)


def format_markdown(res: dict) -> str:
    names = list(SYSTEMS)
    out = [f"# Eval results\n\n{res['n_scenarios']} scenarios, {res['n_queries']} queries. "
           f"Generated by `python eval/run_eval.py`.\n",
           "| Category | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
    for cat, d in sorted(res["by_category"].items()):
        out.append(f"| {cat} | " + " | ".join(f"{d[n]['correct']}/{d[n]['total']}" for n in names) + " |")
    out.append("| **Query accuracy** | " + " | ".join(
        f"**{res['totals'][n]['accuracy'] * 100:.1f}%**" for n in names) + " |")
    out.append("| Scenarios all-correct | " + " | ".join(
        f"{res['scenarios_fully_correct'][n]}/{res['n_scenarios']}" for n in names) + " |")
    out.append("\n## Failures\n")
    for d in res["details"]:
        if not d["ok"]:
            out.append(f"- **{d['system']}** {d['scenario']} ({d['name']}), {d['type']} query: {d['why']}")
    return "\n".join(out) + "\n"
