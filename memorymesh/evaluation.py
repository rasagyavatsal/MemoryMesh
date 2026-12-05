"""Evaluation harness and baseline memories for scoring MemoryMesh."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .memory import MemoryMesh
from .models import to_ts
from .normalize import normalize_attribute, normalize_subject, normalize_value

DEFAULT_SCENARIOS = Path(__file__).resolve().parent.parent / "eval" / "scenarios.json"
_base_ans = lambda vs, ns: {"status": "none", "value": None, "values": []} if not vs else {"status": "current", "value": vs[-1] if len(dict.fromkeys(ns)) == 1 else None, "values": list(dict.fromkeys(vs))}


class AppendOnlyMemory:
    name = "append-only"

    def __init__(self):
        self.items: list[dict] = []

    def ingest(self, d: dict) -> None:
        if d.get("op", "assert") == "assert":
            a = normalize_attribute(d["attribute"])
            self.items.append({"s": normalize_subject(d["subject"]), "a": a, "value": str(d["value"]), "v": normalize_value(str(d["value"]), a), "t": to_ts(d.get("learned_at"))})

    current = lambda self, s, a, context=None: self.believed_at(s, a, None)
    as_of = lambda self, s, a, w, context=None: self.current(s, a)

    def believed_at(self, subject, attribute, at, context=None, valid_at=None) -> dict:
        s, a, lim = normalize_subject(subject), normalize_attribute(attribute), to_ts(at)
        m = [i for i in self.items if i["s"] == s and i["a"] == a and (lim is None or i["t"] <= lim)]
        return _base_ans([i["value"] for i in m], [i["v"] for i in m])


class LatestWriteWinsMemory:
    name = "latest-write-wins"

    def __init__(self):
        self.kv: dict[tuple, dict] = {}
        self.log: list[tuple[str, tuple, dict | None]] = []

    def ingest(self, d: dict) -> None:
        a = normalize_attribute(d["attribute"])
        key, t = (normalize_subject(d["subject"]), a), to_ts(d.get("learned_at"))
        rec = None if d.get("op", "assert") == "retract" else {"value": str(d["value"]), "v": normalize_value(str(d["value"]), a)}
        self.kv.pop(key, None) if rec is None else self.kv.__setitem__(key, rec)
        self.log.append((t, key, rec))

    current = lambda self, s, a, context=None: _base_ans([r["value"]], [r["v"]]) if (r := self.kv.get((normalize_subject(s), normalize_attribute(a)))) else _base_ans([], [])
    as_of = lambda self, s, a, w, context=None: self.current(s, a)

    def believed_at(self, subject, attribute, at, context=None, valid_at=None) -> dict:
        key, lim = (normalize_subject(subject), normalize_attribute(attribute)), to_ts(at)
        rec = ([r for t, k, r in self.log if t <= lim and k == key] or [None])[-1]
        return _base_ans([rec["value"]], [rec["v"]]) if rec else _base_ans([], [])


def _mm_factory(sources: dict, decider=None, learn_trust: bool = True) -> MemoryMesh:
    m = MemoryMesh(decider=decider, learn_trust=learn_trust)
    for name, trust in sources.items():
        m.set_trust(name, trust)
    return m


SYSTEMS: dict[str, Callable[[dict], object]] = {"MemoryMesh": _mm_factory, "Latest-write-wins": lambda _: LatestWriteWinsMemory(), "Append-only": lambda _: AppendOnlyMemory()}
LEARNED_TRUST_SYSTEMS: dict[str, Callable[[dict], object]] = {"MemoryMesh": _mm_factory, "MemoryMesh (fixed)": lambda s: _mm_factory(s, learn_trust=False), "Latest-write-wins": SYSTEMS["Latest-write-wins"], "Append-only": SYSTEMS["Append-only"]}


def check(answer: dict, expect: dict, attribute: str) -> tuple[bool, str]:
    a_norm = normalize_attribute(attribute)
    n, got = (lambda v: normalize_value(str(v), a_norm)), (answer.get("values") or [])
    if "value" in expect:
        if expect["value"] is None and got:
            return False, f"expected nothing, got {got}"
        if expect["value"] is not None and (answer.get("value") is None or n(answer["value"]) != n(expect["value"])):
            return False, f"expected value {expect['value']!r}, got {answer.get('value')!r} (values {got})"
    if "status" in expect and answer.get("status") != expect["status"]:
        return False, f"expected status {expect['status']!r}, got {answer.get('status')!r}"
    if "values" in expect and (missing := {n(v) for v in expect["values"]} - {n(v) for v in got}):
        return False, f"missing candidate values {sorted(missing)}"
    if "scheduled" in expect and (missing := {n(v) for v in expect["scheduled"]} - {n(s["value"]) for s in answer.get("scheduled") or []}):
        return False, f"missing scheduled values {sorted(missing)}"
    return True, "ok"


def _run_scenario(sc: dict, name: str, factory, sources: dict, expect_dispute: bool | None = None) -> list[dict]:
    system, error, suggested, norms = factory({**sources, **sc.get("sources", {})}), None, set(), {"attribute": normalize_attribute, "subject": normalize_subject}
    try:
        for obs in sc["observations"]:
            if c := obs.get("confirm_alias"):
                if ((k := c.get("kind", "attribute")), norms[k](c["alias"]), norms[k](c["canonical"])) in suggested:
                    system.add_alias(k, c["alias"], c["canonical"])
            elif (f := obs.get("set_freshness")) and hasattr(system, "set_freshness"):
                system.set_freshness(f["attribute"], f["days"])
            elif (st := obs.get("set_trust")) and hasattr(system, "set_trust"):
                system.set_trust(st["source"], st["trust"])
            elif (a := obs.get("answer")) and hasattr(system, "questions"):
                s, attr = normalize_subject(a["subject"]), normalize_attribute(a["attribute"])
                val = normalize_value(str(a["value"]), attr)
                for q in system.questions("open"):
                    if (q["subject"], q["attribute_norm"]) == (s, attr) and (ch := next((o for o in q["options"] if normalize_value(str(o["value"]), attr) == val), None)):
                        system.resolve_question(q["id"], ch["belief_id"], a.get("mode", "correct"), a.get("at"))
                        break
            elif not any(k in obs for k in ("set_freshness", "set_trust", "answer")) and isinstance(res := system.ingest(dict(obs)), dict):
                suggested |= {("attribute", normalize_attribute(obs["attribute"]), s["attribute"]) for s in res.get("similar_attributes", [])} | {("subject", normalize_subject(obs["subject"]), s["subject"]) for s in res.get("similar_subjects", [])}
    except Exception as e:
        if name == "MemoryMesh":
            raise
        error = f"{type(e).__name__}: {e}"
    asked, expected, out = (bool(system.questions()) if hasattr(system, "questions") else False), sc.get("expect_dispute", expect_dispute), []
    for i, q in enumerate(sc["queries"]):
        if error:
            ok, why, sig = False, f"could not finish the scenario ({error})", None
        else:
            kw = {"context": q.get("context")}
            ans = system.current(q["subject"], q["attribute"], **kw) if q["type"] == "current" else system.as_of(q["subject"], q["attribute"], q["when"], **kw) if q["type"] == "as_of" else system.believed_at(q["subject"], q["attribute"], q["at"], **kw)
            ok, why = check(ans, q["expect"], q["attribute"])
            sig = [ans.get("status"), sorted({normalize_value(str(v), normalize_attribute(q["attribute"])) for v in ans.get("values") or []})]
        out.append({"scenario": sc["id"], "name": sc["name"], "category": sc["category"], "query": i, "type": q["type"], "system": name, "ok": ok, "why": why, "answer": sig, "asked": asked, "expect_dispute": expected})
    return out


def run(path: Path | str = DEFAULT_SCENARIOS, systems: dict | None = None, workers: int = 1) -> dict:
    systems, data = systems or SYSTEMS, json.loads(Path(path).read_text())
    sources, default = data.get("sources", {}), data.get("expect_dispute")
    with ThreadPoolExecutor(max(1, workers)) as ex:
        results = list(ex.map(lambda j: _run_scenario(*j, sources, default), [(sc, n, f) for sc in data["scenarios"] for n, f in systems.items()]))
    totals, by_cat = {n: [0, 0] for n in systems}, defaultdict(lambda: {n: [0, 0] for n in systems})
    by_sc, disp, false_disputes = {n: 0 for n in systems}, {n: dict.fromkeys(("settle", "false", "asked", "warranted", "needed"), 0) for n in systems}, []
    for r in filter(None, results):
        name, first = r[0]["system"], r[0]
        by_sc[name] += all(d["ok"] for d in r)
        if first["expect_dispute"] is not None:
            c = disp[name]
            c["asked"] += first["asked"]
            c["needed" if first["expect_dispute"] else "settle"] += 1
            c["warranted" if first["expect_dispute"] else "false"] += first["asked"]
            if not first["expect_dispute"] and first["asked"]:
                false_disputes.append({k: first[k] for k in ("scenario", "name", "system")})
        for d in r:
            for pair in (totals[name], by_cat[d["category"]][name]):
                pair[0] += d["ok"]
                pair[1] += 1
    rate = lambda a, b: round(a / b, 3) if b else None
    disputes = {n: {"should_settle": c["settle"], "false_disputes": c["false"], "false_dispute_rate": rate(c["false"], c["settle"]), "questions_asked": c["asked"],
                    "warranted": c["warranted"], "precision": rate(c["warranted"], c["asked"]), "should_ask": c["needed"], "recall": rate(c["warranted"], c["needed"])}
                for n, c in disp.items()} if any(c["settle"] + c["needed"] for c in disp.values()) else None
    return {"systems": list(systems), "n_scenarios": len(data["scenarios"]), "n_queries": totals[next(iter(systems))][1],
            "totals": {k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 3) if v[1] else 0.0} for k, v in totals.items()},
            "scenarios_fully_correct": by_sc, "by_category": {c: {k: {"correct": v[0], "total": v[1]} for k, v in d.items()} for c, d in by_cat.items()},
            "disputes": disputes, "false_disputes": false_disputes, "details": [d for r in results for d in r]}


class JudgeBudgetExceeded(RuntimeError):
    def __init__(self, spent: float, projected: float, budget: float):
        super().__init__(f"stopped after spending ${spent:.2f}: all runs would cost about ${projected:.2f}, over the ${budget:.2f} budget")
        self.spent, self.projected, self.budget = spent, projected, budget


def judge_comparison(paths: dict[str, Path], judge_factory: Callable[[], object], runs: int = 3, workers: int = 6, budget_usd: float | None = None) -> dict:
    out: dict = {"runs": runs, "files": {}, "cost_usd": 0.0, "calls": 0, "models": set()}
    total_runs, done = runs * len(paths), 0
    for label, path in paths.items():
        rules, judged = run(path, {"MemoryMesh (rules)": _mm_factory}), []
        for _ in range(runs):
            judge = judge_factory()
            judged.append(run(path, {"MemoryMesh (Claude judge)": lambda src, j=judge: _mm_factory(src, j)}, workers=workers))
            out["cost_usd"] += getattr(judge, "cost_usd", 0.0)
            out["calls"] += getattr(judge, "calls", 0)
            out["models"] |= getattr(judge, "models_used", set())
            done += 1
            if budget_usd is not None and (proj := out["cost_usd"] / done * total_runs) > budget_usd:
                raise JudgeBudgetExceeded(out["cost_usd"], proj, budget_usd)
        answers: dict = defaultdict(list)
        for res in judged:
            for d in res["details"]:
                answers[(d["scenario"], d["query"])].append((d["answer"], d["ok"], d["why"]))
        names, n = {d["scenario"]: d["name"] for d in rules["details"]}, rules["n_queries"]
        changed = [{"scenario": k[0], "query": k[1], "name": names[k[0]], "answers": [a[0] for a in v], "correct": [a[1] for a in v]} for k, v in answers.items() if len({json.dumps(a[0]) for a in v}) > 1]
        out["files"][label] = {
            "n_scenarios": rules["n_scenarios"], "n_queries": n, "rules_correct": rules["totals"]["MemoryMesh (rules)"]["correct"],
            "judge_correct": [r["totals"]["MemoryMesh (Claude judge)"]["correct"] for r in judged], "same_answer_every_run": n - len(changed), "changed_between_runs": changed,
            "by_category": {cat: {"rules": rules["by_category"][cat]["MemoryMesh (rules)"]["correct"], "judge": [r["by_category"][cat]["MemoryMesh (Claude judge)"]["correct"] for r in judged], "total": rules["by_category"][cat]["MemoryMesh (rules)"]["total"]} for cat in sorted(rules["by_category"])},
            "judge_failures": [[d for d in r["details"] if not d["ok"]] for r in judged],
        }
    return {**out, "models": sorted(out["models"]), "cost_usd": round(out["cost_usd"], 2)}


def format_judge_markdown(res: dict, title: str = "Rules vs. a Claude judge", command: str | None = None) -> str:
    cmd = command or f"python eval/run_eval.py --judge {res['runs']}"
    lines = [f"# {title}", "", f"Generated by `{cmd}`. Model: {', '.join(res['models']) or 'not reported'}; {res['calls']} decisions, ${res['cost_usd']:.2f}.", ""]
    for label, f in res["files"].items():
        n = f["n_queries"]
        lines += [f"## {label}", "", f"{f['n_scenarios']} scenarios, {n} queries. Rules: {f['rules_correct']}/{n}. Claude judge: {', '.join(f'{c}/{n}' for c in f['judge_correct'])} (consistent {f['same_answer_every_run']}/{n}).", "",
                  "| Category | Rules | Claude judge, per run |", "|---|---:|---:|",
                  *(f"| {cat} | {c['rules']}/{c['total']} | " + ", ".join(f"{x}/{c['total']}" for x in c["judge"]) + " |" for cat, c in f["by_category"].items()), ""]
        if f["changed_between_runs"]:
            lines += ["Queries whose answer changed between runs:", "", *(f"- {c['scenario']} ({c['name']}), query {c['query']}: {', '.join('right' if ok else 'wrong' for ok in c['correct'])}" for c in f["changed_between_runs"]), ""]
        if fails := list(dict.fromkeys(f"- run {r}, {d['scenario']} ({d['name']}), {d['type']} query: {d['why']}" for r, rf in enumerate(f["judge_failures"], 1) for d in rf)):
            lines += ["Judge failures:", "", *fails, ""]
    return "\n".join(lines)


def _summary_rows(res: dict, names: list[str]) -> list[tuple[str, list[str]]]:
    rows = [("Query accuracy", [f"{res['totals'][n]['accuracy'] * 100:.1f}%" for n in names]), ("Scenarios all-correct", [f"{res['scenarios_fully_correct'][n]}/{res['n_scenarios']}" for n in names])]
    if d := res.get("disputes"):
        pct = lambda a, b: f"{a}/{b} ({a / b * 100:.1f}%)" if b else "n/a"
        rows += [("False dispute rate", [pct(d[n]["false_disputes"], d[n]["should_settle"]) for n in names]),
                 ("Dispute precision", [pct(d[n]["warranted"], d[n]["questions_asked"]) for n in names]),
                 ("Disputes when needed", [pct(d[n]["warranted"], d[n]["should_ask"]) for n in names])]
    return rows


def format_table(res: dict) -> str:
    names, w = res.get("systems") or list(SYSTEMS), max(len(c) for c in res["by_category"]) + 2
    hdr = "Category".ljust(w) + "".join(n.rjust(20) for n in names)
    return "\n".join([f"MemoryMesh eval: {res['n_scenarios']} scenarios, {res['n_queries']} queries", "", hdr, "-" * len(hdr),
                      *(cat.ljust(w) + "".join(f"{d[n]['correct']}/{d[n]['total']}".rjust(20) for n in names) for cat, d in sorted(res["by_category"].items())), "-" * len(hdr),
                      *(label.ljust(w) + "".join(c.rjust(20) for c in cells) for label, cells in _summary_rows(res, names))])


def format_markdown(res: dict) -> str:
    names = res.get("systems") or list(SYSTEMS)
    return "\n".join([f"# Eval results\n\n{res['n_scenarios']} scenarios, {res['n_queries']} queries. Generated by `python eval/run_eval.py`.\n",
                      "| Category | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names),
                      *(f"| {cat} | " + " | ".join(f"{d[n]['correct']}/{d[n]['total']}" for n in names) + " |" for cat, d in sorted(res["by_category"].items())),
                      *("| **Query accuracy** | " + " | ".join(f"**{c}**" for c in cells) + " |" if label == "Query accuracy" else f"| {label} | " + " | ".join(cells) + " |" for label, cells in _summary_rows(res, names)),
                      "\n## Failures\n", *(f"- **{d['system']}** {d['scenario']} ({d['name']}), {d['type']} query: {d['why']}" for d in res["details"] if not d["ok"]),
                      *(f"- **{d['system']}** {d['scenario']} ({d['name']}): asked a question it should have settled" for d in res.get("false_disputes", []))]) + "\n"
