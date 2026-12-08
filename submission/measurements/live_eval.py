"""Run eval scenarios through the live Curator in parallel (per scenario) and score them like run_eval."""

import json
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from memorymesh import evaluation as ev  # noqa: E402
from memorymesh.curator import Curator  # noqa: E402

path, out = sys.argv[1], sys.argv[2]
data = json.load(open(path))
base = data.get("sources", {})
cur = Curator()

def run(sc):
    sources = {**base, **sc.get("sources", {})}
    res = []
    try:
        s = ev.AgentMemoryAdapter(sources, cur)
        for obs in sc["observations"]:
            if any(k in obs for k in ("confirm_alias", "set_freshness", "set_trust", "answer")):
                continue
            s.ingest(dict(obs))
        for i, q in enumerate(sc["queries"]):
            kw = {"context": q.get("context")}
            if q["type"] == "current":
                a = s.current(q["subject"], q["attribute"], **kw)
            elif q["type"] == "as_of":
                a = s.as_of(q["subject"], q["attribute"], q["when"], **kw)
            else:
                a = s.believed_at(q["subject"], q["attribute"], q["at"], **kw)
            ok, why = ev.check_answer(a, q["expect"])
            res.append({"scenario": sc["id"], "category": sc["category"], "query": i, "ok": ok, "why": why})
    except Exception as e:
        res = [{"scenario": sc["id"], "category": sc["category"], "query": i, "ok": False, "why": f"error: {e}"} for i, _ in enumerate(sc["queries"])]
    return res

t = time.time()
with ThreadPoolExecutor(8) as pool:
    rows = [r for rs in pool.map(run, data["scenarios"]) for r in rs]
cat = defaultdict(lambda: [0, 0])
for r in rows:
    cat[r["category"]][0] += r["ok"]
    cat[r["category"]][1] += 1
ok = sum(r["ok"] for r in rows)
summary = {"n_scenarios": len(data["scenarios"]), "n_queries": len(rows), "correct": ok, "accuracy": round(ok/len(rows), 3),
           "by_category": dict(cat), "failures": [r for r in rows if not r["ok"]], "seconds": round(time.time()-t)}
json.dump(summary, open(out, "w"), indent=1)
print(json.dumps({k: v for k, v in summary.items() if k != "failures"}), len(summary["failures"]), "failures")
