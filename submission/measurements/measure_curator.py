"""Time three live Curator calls and record tokens from claude -p's JSON reply."""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from memorymesh import Curator, MemoryDB  # noqa: E402
from memorymesh.curator import _run_claude  # noqa: E402

log = []
def runner(args, prompt):
    t = time.perf_counter()
    raw = _run_claude(args, prompt, timeout=300)
    dt = time.perf_counter() - t
    r = json.loads(raw)
    log.append({"wall_s": round(dt, 2), "duration_ms": r.get("duration_ms"), "duration_api_ms": r.get("duration_api_ms"),
                "usage": r.get("usage"), "modelUsage": r.get("modelUsage"), "cost": r.get("total_cost_usd")})
    return raw

db = MemoryDB(":memory:")
c = Curator(runner=runner)
steps = [
  ("1 add", "Server A uses Python 3.10.", "infra", "terminal", "2026-06-01"),
  ("2 change", "Server A migrated to Python 3.12 today.", "infra", "terminal", "2026-07-01"),
  ("3 conflict", "The PM says the shop launch is on 2026-09-15.", "client-shop", "pm", "2026-08-10"),
  ("4 conflict", "The CTO says the shop launch is on 2026-10-01.", "client-shop", "cto", "2026-08-11"),
]
out = []
for name, text, proj, src, date in steps:
    t = time.perf_counter()
    res = c.curate(db, text, project=proj, source=src, date=date)
    out.append({"step": name, "text": text, "total_s": round(time.perf_counter() - t, 2),
                "actions": [(r.get("action"), r.get("status")) for r in res["results"]], "model": res["model"], **log[-1]})
    print(json.dumps(out[-1]), flush=True)
print("current py:", db.current("server-a", "python_version", project="infra"))
print("as_of 2026-06-15:", db.as_of("server-a", "python_version", "2026-06-15", project="infra"))
print("questions:", db.questions("open", "client-shop"))
json.dump(out, open(sys.argv[1], "w"), indent=1)
