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

Besides observations, a scenario's steps can hold ``{"confirm_alias": {"alias":
..., "canonical": ...}}``: a person saying yes when asked whether two attribute
names mean the same, or two subject names with ``"kind": "subject"``. It only
takes effect if the system asked, that is if an earlier fact's answer listed
``canonical`` among its ``similar_attributes`` (or ``similar_subjects``), so a
system that never notices a second name is never told about it.

A step can also be ``{"set_freshness": {"attribute": ..., "days": ...}}``: a
person giving an attribute its own freshness window. Systems with no notion
of one ignore it. ``{"set_trust": {"source": ..., "trust": ...}}`` is a person
setting a source's trust, and ``{"answer": {"subject": ..., "attribute": ...,
"value": ..., "at": ...}}`` a person answering the open question about that
slot with that value (``"mode": "changed"`` when the other values were true
before). An answer only takes effect if the system asked, that is if it has
an open question there with that value among its options.

A scenario can say whether a question for the person is warranted with
``"expect_dispute": true`` or ``false``; a file can set it for all its
scenarios at the top level. For labelled scenarios the results count how
often a system opened a question it should have settled on its own (the
false dispute rate), how many of the questions it opened were warranted
(dispute precision), and how many of the warranted questions it asked. A
system has opened a question in a scenario if any is on its list by the end,
open or already answered. The simpler memories never ask, so they never ask
wrongly either, and never ask when they should.

``LEARNED_TRUST_SYSTEMS`` adds MemoryMesh with learning turned off, so the
learned-trust scenarios show what learning from a source's track record adds.

``judge_comparison`` adds a fourth system: MemoryMesh with Claude deciding each
conflict in place of the rules (``judge.py``). It runs the scenarios several
times, because a model can decide the same case differently on two runs, and
reports how often its answers changed between runs as well as how often they
were right.
"""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from .baselines import AppendOnlyMemory, LatestWriteWinsMemory
from .memory import MemoryMesh
from .normalize import normalize_attribute, normalize_subject, normalize_value

DEFAULT_SCENARIOS = Path(__file__).resolve().parent.parent / "eval" / "scenarios.json"


def _mm_factory(sources: dict, decider=None, learn_trust: bool = True) -> MemoryMesh:
    m = MemoryMesh(decider=decider, learn_trust=learn_trust)
    for name, trust in sources.items():
        m.set_trust(name, trust)
    return m


SYSTEMS: dict[str, Callable[[dict], object]] = {
    "MemoryMesh": _mm_factory,
    "Latest-write-wins": lambda sources: LatestWriteWinsMemory(),
    "Append-only": lambda sources: AppendOnlyMemory(),
}

LEARNED_TRUST_SYSTEMS: dict[str, Callable[[dict], object]] = {
    "MemoryMesh": _mm_factory,
    "MemoryMesh (fixed)": lambda sources: _mm_factory(sources, learn_trust=False),
    "Latest-write-wins": SYSTEMS["Latest-write-wins"],
    "Append-only": SYSTEMS["Append-only"],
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


def _signature(answer: dict, attribute: str) -> list:
    """What an answer says, normalised, so answers from different runs can be compared."""
    a_norm = normalize_attribute(attribute)
    vals = sorted({normalize_value(str(v), a_norm) for v in answer.get("values") or []})
    return [answer.get("status"), vals]


def _answer(system, a: dict) -> None:
    """A person answers the open question about a slot, if the system asked one."""
    if not hasattr(system, "questions"):
        return
    s, attr = normalize_subject(a["subject"]), normalize_attribute(a["attribute"])
    value = normalize_value(str(a["value"]), attr)
    for q in system.questions("open"):
        if (q["subject"], q["attribute_norm"]) != (s, attr):
            continue
        chosen = next((o for o in q["options"] if normalize_value(str(o["value"]), attr) == value), None)
        if chosen:
            system.resolve_question(q["id"], chosen["belief_id"], a.get("mode", "correct"), a.get("at"))
            return


def _asked(system) -> bool:
    """Whether the system opened a question for the person, answered or not."""
    return bool(system.questions()) if hasattr(system, "questions") else False


def _run_scenario(sc: dict, name: str, factory, sources: dict,
                  expect_dispute: Optional[bool] = None) -> list[dict]:
    system = factory({**sources, **sc.get("sources", {})})
    error = None
    suggested: set[tuple[str, str, str]] = set()
    names = {"attribute": normalize_attribute, "subject": normalize_subject}
    try:
        for obs in sc["observations"]:
            if "confirm_alias" in obs:
                c = obs["confirm_alias"]
                kind = c.get("kind", "attribute")
                if (kind, names[kind](c["alias"]), names[kind](c["canonical"])) in suggested:
                    system.add_alias(kind, c["alias"], c["canonical"])
                continue
            if "set_freshness" in obs:
                if hasattr(system, "set_freshness"):
                    system.set_freshness(obs["set_freshness"]["attribute"], obs["set_freshness"]["days"])
                continue
            if "set_trust" in obs:
                if hasattr(system, "set_trust"):
                    system.set_trust(obs["set_trust"]["source"], obs["set_trust"]["trust"])
                continue
            if "answer" in obs:
                _answer(system, obs["answer"])
                continue
            result = system.ingest(dict(obs))
            if isinstance(result, dict):  # the baselines answer nothing, so suggest nothing
                suggested |= {("attribute", normalize_attribute(obs["attribute"]), s["attribute"])
                              for s in result.get("similar_attributes", [])}
                suggested |= {("subject", normalize_subject(obs["subject"]), s["subject"])
                              for s in result.get("similar_subjects", [])}
    except Exception as e:  # a model judge can fail; its answers then count as wrong
        if name == "MemoryMesh":
            raise
        error = f"{type(e).__name__}: {e}"
    asked = _asked(system)
    expected = sc.get("expect_dispute", expect_dispute)
    out = []
    for i, q in enumerate(sc["queries"]):
        if error:
            ok, why, sig = False, f"could not finish the scenario ({error})", None
        else:
            answer = _ask(system, q)
            ok, why = check(answer, q["expect"], q["attribute"])
            sig = _signature(answer, q["attribute"])
        out.append({"scenario": sc["id"], "name": sc["name"], "category": sc["category"],
                    "query": i, "type": q["type"], "system": name, "ok": ok, "why": why,
                    "answer": sig, "asked": asked, "expect_dispute": expected})
    return out


def run(path: Path | str = DEFAULT_SCENARIOS, systems: Optional[dict] = None, workers: int = 1) -> dict:
    """Run every scenario against every system. Scenarios are independent, so they can run in parallel."""
    systems = systems or SYSTEMS
    data = json.loads(Path(path).read_text())
    sources = data.get("sources", {})
    default = data.get("expect_dispute")
    jobs = [(sc, name, factory) for sc in data["scenarios"] for name, factory in systems.items()]
    with ThreadPoolExecutor(max(1, workers)) as ex:
        results = list(ex.map(lambda j: _run_scenario(j[0], j[1], j[2], sources, default), jobs))

    details = [d for r in results for d in r]
    totals = {name: [0, 0] for name in systems}
    by_cat: dict[str, dict[str, list[int]]] = defaultdict(lambda: {n: [0, 0] for n in systems})
    by_scenario = {name: 0 for name in systems}
    disputes = {name: {"settle": 0, "false": 0, "asked": 0, "warranted": 0, "needed": 0}
                for name in systems}
    false_disputes = []
    for r in results:
        name = r[0]["system"] if r else None
        if not r:
            continue
        by_scenario[name] += all(d["ok"] for d in r)
        first, c = r[0], disputes[name]
        if first["expect_dispute"] is not None:
            c["asked"] += first["asked"]
            if first["expect_dispute"]:
                c["needed"] += 1
                c["warranted"] += first["asked"]
            else:
                c["settle"] += 1
                c["false"] += first["asked"]
                if first["asked"]:
                    false_disputes.append({k: first[k] for k in ("scenario", "name", "system")})
        for d in r:
            totals[name][0] += d["ok"]
            totals[name][1] += 1
            by_cat[d["category"]][name][0] += d["ok"]
            by_cat[d["category"]][name][1] += 1

    first = next(iter(systems))
    return {
        "systems": list(systems),
        "n_scenarios": len(data["scenarios"]),
        "n_queries": totals[first][1],
        "totals": {k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 3) if v[1] else 0.0}
                   for k, v in totals.items()},
        "scenarios_fully_correct": by_scenario,
        "by_category": {c: {k: {"correct": v[0], "total": v[1]} for k, v in d.items()} for c, d in by_cat.items()},
        "disputes": _dispute_stats(disputes) if any(c["settle"] + c["needed"] for c in disputes.values())
        else None,
        "false_disputes": false_disputes,
        "details": details,
    }


def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 3) if den else None


def _dispute_stats(counts: dict) -> dict:
    return {name: {"should_settle": c["settle"], "false_disputes": c["false"],
                   "false_dispute_rate": _rate(c["false"], c["settle"]),
                   "questions_asked": c["asked"], "warranted": c["warranted"],
                   "precision": _rate(c["warranted"], c["asked"]),
                   "should_ask": c["needed"], "recall": _rate(c["warranted"], c["needed"])}
            for name, c in counts.items()}


def _dispute_rows(res: dict) -> list[tuple[str, dict]]:
    """Rows for the dispute measures, as (label, cell per system), if the scenarios are labelled."""
    d = res.get("disputes")
    if not d:
        return []
    pct = lambda num, den: f"{num}/{den} ({num / den * 100:.1f}%)" if den else "n/a"
    return [("False dispute rate", {n: pct(v["false_disputes"], v["should_settle"]) for n, v in d.items()}),
            ("Dispute precision", {n: pct(v["warranted"], v["questions_asked"]) for n, v in d.items()}),
            ("Disputes when needed", {n: pct(v["warranted"], v["should_ask"]) for n, v in d.items()})]


class JudgeBudgetExceeded(RuntimeError):
    """The judge's runs so far say the whole comparison would cost more than allowed."""

    def __init__(self, spent: float, projected: float, budget: float):
        super().__init__(f"stopped after spending ${spent:.2f}: all runs would cost about "
                         f"${projected:.2f}, over the ${budget:.2f} budget")
        self.spent, self.projected, self.budget = spent, projected, budget


def judge_comparison(paths: dict[str, Path], judge_factory: Callable[[], object], runs: int = 3,
                     workers: int = 6, budget_usd: Optional[float] = None) -> dict:
    """Run the rules once and the Claude judge ``runs`` times on each scenario file.

    ``judge_factory`` returns a fresh judge per run, so cost is counted per run.
    For each file the result gives accuracy per run, and how many queries got
    the same answer on every run (consistency), which only matters for the judge:
    the rules give the same answer every time.

    With ``budget_usd``, after each run the cost so far is projected over all
    the runs still to come, and ``JudgeBudgetExceeded`` stops the comparison
    as soon as that projection goes over the budget.
    """
    out: dict = {"runs": runs, "files": {}, "cost_usd": 0.0, "calls": 0, "models": set()}
    total_runs, done = runs * len(paths), 0
    for label, path in paths.items():
        rules = run(path, {"MemoryMesh (rules)": _mm_factory})
        judged = []
        for _ in range(runs):
            judge = judge_factory()
            res = run(path, {"MemoryMesh (Claude judge)": lambda src, j=judge: _mm_factory(src, j)},
                      workers=workers)
            judged.append(res)
            out["cost_usd"] += getattr(judge, "cost_usd", 0.0)
            out["calls"] += getattr(judge, "calls", 0)
            out["models"] |= getattr(judge, "models_used", set())
            done += 1
            projected = out["cost_usd"] / done * total_runs
            if budget_usd is not None and projected > budget_usd:
                raise JudgeBudgetExceeded(out["cost_usd"], projected, budget_usd)
        answers = defaultdict(list)
        for res in judged:
            for d in res["details"]:
                answers[(d["scenario"], d["query"])].append((d["answer"], d["ok"], d["why"]))
        changed = [{"scenario": k[0], "query": k[1], "answers": [a[0] for a in v],
                    "correct": [a[1] for a in v]}
                   for k, v in answers.items() if len({json.dumps(a[0]) for a in v}) > 1]
        names = {d["scenario"]: d["name"] for d in rules["details"]}
        for c in changed:
            c["name"] = names[c["scenario"]]
        n = rules["n_queries"]
        out["files"][label] = {
            "n_scenarios": rules["n_scenarios"], "n_queries": n,
            "rules_correct": rules["totals"]["MemoryMesh (rules)"]["correct"],
            "judge_correct": [r["totals"]["MemoryMesh (Claude judge)"]["correct"] for r in judged],
            "same_answer_every_run": n - len(changed),
            "changed_between_runs": changed,
            "by_category": {cat: {"rules": rules["by_category"][cat]["MemoryMesh (rules)"]["correct"],
                                  "judge": [r["by_category"][cat]["MemoryMesh (Claude judge)"]["correct"]
                                            for r in judged],
                                  "total": rules["by_category"][cat]["MemoryMesh (rules)"]["total"]}
                            for cat in sorted(rules["by_category"])},
            "judge_failures": [[d for d in r["details"] if not d["ok"]] for r in judged],
        }
    out["models"] = sorted(out["models"])
    out["cost_usd"] = round(out["cost_usd"], 2)
    return out


def format_judge_markdown(res: dict, title: str = "Rules vs. a Claude judge",
                          command: Optional[str] = None) -> str:
    runs = res["runs"]
    command = command or f"python eval/run_eval.py --judge {runs}"
    lines = [f"# {title}", "",
             f"Generated by `{command}`. The same memory, store and queries "
             f"were used both ways; only the decision about each new fact changed hands. The judge was "
             f"given the same policy the rules implement, thresholds included, and ran {runs} times "
             f"through the signed-in Claude Code ({', '.join(res['models']) or 'model not reported'}). "
             f"{res['calls']} decisions cost ${res['cost_usd']:.2f} at list price.", ""]
    for label, f in res["files"].items():
        n = f["n_queries"]
        acc = ", ".join(f"{c}/{n}" for c in f["judge_correct"])
        lines += [f"## {label}", "",
                  f"{f['n_scenarios']} scenarios, {n} queries. The rules answered {f['rules_correct']}/{n} "
                  f"correctly on every run. The Claude judge answered {acc} correctly across its {runs} "
                  f"runs, and gave the same answer on every run for {f['same_answer_every_run']}/{n} "
                  f"queries.", "",
                  "| Category | Rules | Claude judge, per run |", "|---|---:|---:|"]
        for cat, c in f["by_category"].items():
            lines.append(f"| {cat} | {c['rules']}/{c['total']} | "
                         + ", ".join(f"{x}/{c['total']}" for x in c["judge"]) + " |")
        lines.append("")
        if f["changed_between_runs"]:
            lines += ["Queries whose answer changed between runs:", ""]
            for c in f["changed_between_runs"]:
                marks = ", ".join(("right" if ok else "wrong") for ok in c["correct"])
                lines.append(f"- {c['scenario']} ({c['name']}), query {c['query']}: {marks}")
            lines.append("")
        seen = set()
        fails = []
        for r, run_fails in enumerate(f["judge_failures"], 1):
            for d in run_fails:
                key = (d["scenario"], d["query"], d["why"])
                if key not in seen:
                    seen.add(key)
                    fails.append(f"- run {r}, {d['scenario']} ({d['name']}), {d['type']} query: {d['why']}")
        if fails:
            lines += ["Judge failures:", ""] + fails + [""]
    return "\n".join(lines)


def format_table(res: dict) -> str:
    names = res.get("systems") or list(SYSTEMS)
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
    for label, cells in _dispute_rows(res):
        lines.append(label.ljust(w) + "".join(cells[n].rjust(20) for n in names))
    return "\n".join(lines)


def format_markdown(res: dict) -> str:
    names = res.get("systems") or list(SYSTEMS)
    out = [f"# Eval results\n\n{res['n_scenarios']} scenarios, {res['n_queries']} queries. "
           f"Generated by `python eval/run_eval.py`.\n",
           "| Category | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
    for cat, d in sorted(res["by_category"].items()):
        out.append(f"| {cat} | " + " | ".join(f"{d[n]['correct']}/{d[n]['total']}" for n in names) + " |")
    out.append("| **Query accuracy** | " + " | ".join(
        f"**{res['totals'][n]['accuracy'] * 100:.1f}%**" for n in names) + " |")
    out.append("| Scenarios all-correct | " + " | ".join(
        f"{res['scenarios_fully_correct'][n]}/{res['n_scenarios']}" for n in names) + " |")
    for label, cells in _dispute_rows(res):
        out.append(f"| {label} | " + " | ".join(cells[n] for n in names) + " |")
    if res.get("disputes"):
        out.append("\nThe false dispute rate is the share of scenarios a system should have settled on "
                   "its own in which it asked the person instead. Dispute precision is the share of the "
                   "questions it asked that were warranted, and the last row how many of the warranted "
                   "questions it asked.")
    out.append("\n## Failures\n")
    for d in res["details"]:
        if not d["ok"]:
            out.append(f"- **{d['system']}** {d['scenario']} ({d['name']}), {d['type']} query: {d['why']}")
    for d in res.get("false_disputes", []):
        out.append(f"- **{d['system']}** {d['scenario']} ({d['name']}): asked a question it should have settled")
    return "\n".join(out) + "\n"
