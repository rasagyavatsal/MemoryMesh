"""Self-contained offline HTML viewer for MemoryMesh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .demo import is_demo
from .memory import MemoryMesh
from .models import ORIGINS, now_ts

STATIC = Path(__file__).resolve().parent / "static"
TEMPLATE, GRAPH_LIBRARY = STATIC / "index.html", STATIC / "cytoscape.min.js"
PLACEHOLDER, LIBRARY_PLACEHOLDER = "__MEMORYMESH_DATA__", "__CYTOSCAPE__"
FOCUS_ABOVE = 300
FACT_FIELDS = ("subject", "attribute", "project", "subject_norm", "attribute_norm", "context")
VERSION_FIELDS = ("row_id", "version", "value", "value_norm", "valid_from", "valid_to", "recorded_at",
                  "retired_at", "status", "confidence", "sources", "reason", "action")
SOURCE_FIELDS = ("source", "trust", "certainty", "learned_at", "origin", "quote")
CLAIM_FIELDS = ("op", "project", "subject", "attribute", "context", "value", "resolve_question")


def _lean(d: dict, fields, same: dict | None = None) -> dict:
    same = same or {}
    return {k: d[k] for k in fields if d.get(k) not in (None, "", []) and (k not in same or d[k] != d[same[k]])}


def build(memory: MemoryMesh, db_label: str, with_eval: bool | None = None) -> dict:
    demo, facts, clock = is_demo(memory), {}, memory.store.get_meta("clock")
    for r in memory.store.all_rows():
        d = {**r.to_dict(), "value_norm": r.value_norm}
        d["sources"] = [_lean(x, SOURCE_FIELDS) for x in d["sources"]]
        f = facts.setdefault(r.belief_id, {"versions": []})
        f.update(_lean(d, FACT_FIELDS, {"subject_norm": "subject", "attribute_norm": "attribute"}))
        f["versions"].append(_lean(d, VERSION_FIELDS, {"value_norm": "value"}))
    log = [_lean({**o, "payload": {k: o["payload"][k] for k in CLAIM_FIELDS if o["payload"].get(k) is not None}},
                 ("id", "learned_at", "source", "payload", "action", "reason", "belief_id", "affected"))
           for o in memory.log(10**9)]
    attrs = {f.get("attribute_norm", f["attribute"]) for f in facts.values()}
    data = {
        "mode": "demo" if demo else "personal", "db": db_label, "clock": clock, "now": max(now_ts(), clock or ""),
        "times": memory.timeline(), "focus_above": FOCUS_ABOVE, "facts": facts,
        "links": [{k: lnk[k] for k in ("kind", "from_belief", "to_belief", "created_at", "reason")} for lnk in memory.store.all_links()],
        "dependencies": memory.store.all_dependencies(), "multi_valued": sorted(a for a in attrs if memory.store.is_multi_valued(a)),
        "log": log, "sources": memory.sources(), "questions": memory.questions(), "origins": ORIGINS,
    }
    from .evaluation import DEFAULT_SCENARIOS
    if (demo if with_eval is None else with_eval) and DEFAULT_SCENARIOS.exists():
        from .evaluation import run as run_eval
        res = run_eval()
        res.pop("details", None)
        data["eval"] = res
    return data


def render(data: dict) -> str:
    payload = json.dumps(data, separators=(",", ":"), default=str).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return TEMPLATE.read_text(encoding="utf-8").replace(LIBRARY_PLACEHOLDER, GRAPH_LIBRARY.read_text(encoding="utf-8"), 1).replace(PLACEHOLDER, payload, 1)


def open_in_browser(path: Path | str) -> bool:
    s = str(path)
    target = s if s.startswith(("http://", "https://")) else str(Path(path).resolve())
    try:
        if sys.platform.startswith("win"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        cmd = "open" if sys.platform == "darwin" else "xdg-open"
        if not shutil.which(cmd):
            return False
        subprocess.Popen([cmd, target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def write_db(db, out: Path, db_label: str = "personal memory") -> Path:
    from .server import write_dashboard
    return write_dashboard(db, out, db_label)


def write(memory: MemoryMesh, out: Path, db_label: str) -> Path:
    out = Path(out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(render(build(memory, db_label)))
    os.replace(tmp, out)
    return out
