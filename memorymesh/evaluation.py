"""Evaluation harness comparing MemoryMesh against naive Store->Retrieve baselines."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .curator import Curator
from .db import MemoryDB, attr_slug, slug, to_ts

DEFAULT_SCENARIOS = Path(__file__).resolve().parent.parent / "eval" / "scenarios.json"


def _norm_val(v: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(v).lower()))


def _base_ans(values: list[str]) -> dict[str, Any]:
    if not values:
        return {"status": "none", "value": None, "values": []}
    uniq = list(dict.fromkeys(values))
    return {"status": "active", "value": uniq[-1] if len({_norm_val(x) for x in uniq}) == 1 else None, "values": uniq}


class AppendOnlyBaseline:
    """Naive Store -> Retrieve -> Generate memory that keeps every claim without conflict resolution."""

    name = "Append-only"

    def __init__(self):
        self.items: list[dict[str, Any]] = []

    def ingest(self, obs: dict[str, Any]) -> None:
        if obs.get("op", "assert") == "assert" and obs.get("value") is not None:
            self.items.append({
                "s": slug(obs["subject"]), "a": attr_slug(obs["attribute"]),
                "value": str(obs["value"]), "t": to_ts(obs.get("learned_at")) or "",
            })

    def current(self, s: str, a: str, context: str | None = None) -> dict[str, Any]:
        return self.believed_at(s, a, None, context=context)

    def as_of(self, s: str, a: str, when: str, context: str | None = None) -> dict[str, Any]:
        return self.current(s, a, context=context)

    def believed_at(self, s: str, a: str, at: str | None, context: str | None = None) -> dict[str, Any]:
        sn, an, lim = slug(s), attr_slug(a), to_ts(at) if at else None
        vals = [i["value"] for i in self.items if i["s"] == sn and i["a"] == an and (lim is None or i["t"] <= lim)]
        return _base_ans(vals)


class LatestWriteWinsBaseline:
    """Naive mutable memory where the latest write blindly overwrites prior history."""

    name = "Latest-write-wins"

    def __init__(self):
        self.kv: dict[tuple[str, str], str] = {}
        self.log: list[tuple[str, tuple[str, str], str | None]] = []

    def ingest(self, obs: dict[str, Any]) -> None:
        key = (slug(obs["subject"]), attr_slug(obs["attribute"]))
        t = to_ts(obs.get("learned_at")) or ""
        if obs.get("op", "assert") == "retract":
            self.kv.pop(key, None)
            self.log.append((t, key, None))
        elif obs.get("value") is not None:
            val = str(obs["value"])
            self.kv[key] = val
            self.log.append((t, key, val))

    def current(self, s: str, a: str, context: str | None = None) -> dict[str, Any]:
        val = self.kv.get((slug(s), attr_slug(a)))
        return _base_ans([val] if val is not None else [])

    def as_of(self, s: str, a: str, when: str, context: str | None = None) -> dict[str, Any]:
        return self.current(s, a, context=context)

    def believed_at(self, s: str, a: str, at: str, context: str | None = None) -> dict[str, Any]:
        key, lim = (slug(s), attr_slug(a)), to_ts(at) or ""
        rec = ([v for t, k, v in self.log if k == key and t <= lim] or [None])[-1]
        return _base_ans([rec] if rec is not None else [])


class AgentMemoryAdapter:
    """Runs scenarios through MemoryDB + Curator."""

    def __init__(self, sources: dict[str, float], curator: Curator):
        self.db = MemoryDB(":memory:")
        self.sources = sources
        self.curator = curator

    def ingest(self, obs: dict[str, Any]) -> None:
        src = obs.get("source", "user")
        conf = round(self.sources.get(src, 0.6) * float(obs.get("certainty", 1.0)), 4)
        note = json.dumps({
            **obs,
            "source_trust": self.sources.get(src, 0.6),
            "computed_confidence": conf,
        })
        self.curator.curate(
            self.db, note, project=obs.get("project") or "",
            source=src, date=obs.get("learned_at"), mode="note",
        )

    def current(self, s: str, a: str, context: str | None = None) -> dict[str, Any]:
        return self.db.current(s, a, context=context)

    def as_of(self, s: str, a: str, when: str, context: str | None = None) -> dict[str, Any]:
        return self.db.as_of(s, a, when, context=context)

    def believed_at(self, s: str, a: str, at: str, context: str | None = None) -> dict[str, Any]:
        return self.db.believed_at(s, a, at, context=context)


def check_answer(answer: dict[str, Any], expect: dict[str, Any]) -> tuple[bool, str]:
    got = answer.get("values") or []
    status = answer.get("status")
    want_status = expect.get("status")
    # Treat legacy "current" expectation as matching "active"
    if want_status == "current":
        want_status = "active"
    if status == "current":
        status = "active"

    if "value" in expect:
        if expect["value"] is None and got:
            return False, f"expected nothing, got {got}"
        if expect["value"] is not None and (answer.get("value") is None or _norm_val(answer["value"]) != _norm_val(expect["value"])):
            return False, f"expected {expect['value']!r}, got {answer.get('value')!r} (values={got})"
    if want_status and status != want_status:
        return False, f"expected status {want_status!r}, got {status!r}"
    if "values" in expect:
        missing = {_norm_val(v) for v in expect["values"]} - {_norm_val(v) for v in got}
        if missing:
            return False, f"missing values {sorted(missing)}"
    return True, "ok"


def run_eval(
    path: Path | str = DEFAULT_SCENARIOS,
    systems: dict[str, Callable[[dict[str, float]], Any]] | None = None,
) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    base_sources = data.get("sources", {})
    sys_map = systems or {
        "Latest-write-wins": lambda _: LatestWriteWinsBaseline(),
        "Append-only": lambda _: AppendOnlyBaseline(),
    }
    totals = {n: [0, 0] for n in sys_map}
    by_cat: dict[str, dict[str, list[int]]] = defaultdict(lambda: {n: [0, 0] for n in sys_map})
    details = []

    for sc in data["scenarios"]:
        sources = {**base_sources, **sc.get("sources", {})}
        for name, factory in sys_map.items():
            sys_obj = factory(sources)
            for obs in sc["observations"]:
                if any(k in obs for k in ("confirm_alias", "set_freshness", "set_trust", "answer")):
                    continue
                sys_obj.ingest(dict(obs))
            for idx, q in enumerate(sc["queries"]):
                kw = {"context": q.get("context")}
                if q["type"] == "current":
                    ans = sys_obj.current(q["subject"], q["attribute"], **kw)
                elif q["type"] == "as_of":
                    ans = sys_obj.as_of(q["subject"], q["attribute"], q["when"], **kw)
                else:
                    ans = sys_obj.believed_at(q["subject"], q["attribute"], q["at"], **kw)
                ok, why = check_answer(ans, q["expect"])
                totals[name][0] += int(ok)
                totals[name][1] += 1
                by_cat[sc["category"]][name][0] += int(ok)
                by_cat[sc["category"]][name][1] += 1
                details.append({"scenario": sc["id"], "name": sc["name"], "category": sc["category"], "query": idx, "system": name, "ok": ok, "why": why})

    return {
        "systems": list(sys_map),
        "n_scenarios": len(data["scenarios"]),
        "n_queries": totals[next(iter(sys_map))][1],
        "totals": {k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 3) if v[1] else 0.0} for k, v in totals.items()},
        "by_category": {c: {k: {"correct": v[0], "total": v[1]} for k, v in d.items()} for c, d in sorted(by_cat.items())},
        "details": details,
    }


def format_table(res: dict[str, Any]) -> str:
    names = res["systems"]
    w = max(len(c) for c in res["by_category"]) + 2
    hdr = "Category".ljust(w) + "".join(n.rjust(20) for n in names)
    lines = [
        f"MemoryMesh eval: {res['n_scenarios']} scenarios, {res['n_queries']} queries",
        "", hdr, "-" * len(hdr),
        *(cat.ljust(w) + "".join(f"{d[n]['correct']}/{d[n]['total']}".rjust(20) for n in names) for cat, d in sorted(res["by_category"].items())),
        "-" * len(hdr),
        "Accuracy".ljust(w) + "".join(f"{res['totals'][n]['accuracy'] * 100:.1f}%".rjust(20) for n in names),
    ]
    return "\n".join(lines)
