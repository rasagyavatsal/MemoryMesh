"""The viewer: one self-contained HTML file showing a memory, with no server.

``memorymesh ui`` and ``memorymesh demo`` write it and open it in the browser.
The page holds every fact's version history once, embedded as JSON: each
version's value, status, sources, the interval it was true in the world and
the interval the memory held it, with the links between facts and what each
depends on. The page works out from those what the memory held at the replay
slider's moment, the graph and the answers alike, the way the memory itself
does, so the file grows with the number of versions and not with the number
of moments times the size of the graph. It also holds the decision log,
sources and questions, and what each origin of a claim means.

A memory of more than ``FOCUS_ABOVE`` facts is drawn one subject at a time,
with the subjects linked to it by dependencies or links, since a graph of
thousands of facts is neither quick to draw nor readable.

The graph library, Cytoscape.js, is built into the file as well, so the
page needs no network. The file is a snapshot: run the command again to see
newer facts. It is read-only, since Claude stores facts and resolves
questions through the MCP tools. It holds the whole memory, so it is written
next to the database and readable only by its owner.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .demo import is_demo
from .memory import MemoryMesh
from .models import ORIGINS, now_ts

STATIC = Path(__file__).resolve().parent / "static"
TEMPLATE = STATIC / "index.html"
GRAPH_LIBRARY = STATIC / "cytoscape.min.js"  # Cytoscape.js 3.30.2, MIT licence, from cdnjs
PLACEHOLDER = "__MEMORYMESH_DATA__"
LIBRARY_PLACEHOLDER = "__CYTOSCAPE__"

# Above this many facts the graph shows one subject and its neighbours instead of
# everything: past a few hundred facts the whole graph, fitted to the screen, is
# too small to read, and redrawing it at every replay step stops feeling instant.
FOCUS_ABOVE = 300

# What the page needs of each fact and each of its versions. A field left out is
# empty: null, "" or, for the normalised names, the same as the name itself.
FACT_FIELDS = ("subject", "attribute", "project", "subject_norm", "attribute_norm", "context")
VERSION_FIELDS = ("row_id", "version", "value", "value_norm", "valid_from", "valid_to", "recorded_at",
                  "retired_at", "status", "confidence", "sources", "reason", "action")
SOURCE_FIELDS = ("source", "trust", "certainty", "learned_at", "origin", "quote")
# What the decision log shows of each claim.
CLAIM_FIELDS = ("op", "project", "subject", "attribute", "context", "value", "resolve_question")


def _lean(d: dict, fields, same: Optional[dict] = None) -> dict:
    """``fields`` of ``d`` that are not empty, nor equal to the field ``same`` names."""
    same = same or {}
    return {k: d[k] for k in fields
            if d.get(k) not in (None, "", []) and (k not in same or d[k] != d[same[k]])}


def _facts(memory: MemoryMesh) -> dict:
    """Every fact with all its versions, oldest first."""
    facts: dict[str, dict] = {}
    for r in memory.store.all_rows():
        d = r.to_dict()
        d["value_norm"] = r.value_norm
        d["sources"] = [_lean(x, SOURCE_FIELDS) for x in d["sources"]]
        f = facts.setdefault(r.belief_id, {"versions": []})
        # named as its latest version names it
        f.update(_lean(d, FACT_FIELDS, {"subject_norm": "subject", "attribute_norm": "attribute"}))
        f["versions"].append(_lean(d, VERSION_FIELDS, {"value_norm": "value"}))
    return facts


def _log(memory: MemoryMesh) -> list[dict]:
    out = []
    for o in memory.log(10 ** 9):
        o["payload"] = {k: o["payload"][k] for k in CLAIM_FIELDS if o["payload"].get(k) is not None}
        out.append(_lean(o, ("id", "learned_at", "source", "payload", "action", "reason", "belief_id",
                             "affected")))
    return out


def build(memory: MemoryMesh, db_label: str, with_eval: Optional[bool] = None) -> dict:
    """Everything the page shows, as one JSON-ready dict."""
    demo = is_demo(memory)
    facts = _facts(memory)
    clock = memory.store.get_meta("clock")
    attributes = {f.get("attribute_norm", f["attribute"]) for f in facts.values()}
    data = {"mode": "demo" if demo else "personal", "db": db_label, "clock": clock,
            # What "now" means to the memory: never earlier than its last observation.
            "now": max(now_ts(), clock or ""),
            "times": memory.timeline(), "focus_above": FOCUS_ABOVE, "facts": facts,
            "links": [{k: l[k] for k in ("kind", "from_belief", "to_belief", "created_at", "reason")}
                      for l in memory.store.all_links()],
            "dependencies": memory.store.all_dependencies(),
            "multi_valued": sorted(a for a in attributes if memory.store.is_multi_valued(a)),
            "log": _log(memory), "sources": memory.sources(), "questions": memory.questions(),
            "origins": ORIGINS}
    from .evaluation import DEFAULT_SCENARIOS
    # The eval's scenarios live in the repository, not in the installed package.
    if (demo if with_eval is None else with_eval) and DEFAULT_SCENARIOS.exists():
        from .evaluation import run as run_eval
        res = run_eval()
        res.pop("details", None)
        data["eval"] = res
    return data


def render(data: dict) -> str:
    # Escaped so nothing in a remembered value can close the script tag it sits in.
    payload = (json.dumps(data, separators=(",", ":"), default=str)
               .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    # The graph library is built in too, so the page works offline.
    library = GRAPH_LIBRARY.read_text(encoding="utf-8")
    return (TEMPLATE.read_text(encoding="utf-8")
            .replace(LIBRARY_PLACEHOLDER, library, 1).replace(PLACEHOLDER, payload, 1))


def open_in_browser(path: Path) -> bool:
    """Open a written page in the default browser; False if that couldn't be done.

    The opener's output goes nowhere, because the MCP server calls this while its
    own stdout carries the protocol.
    """
    target = str(Path(path).resolve())
    if sys.platform.startswith("win"):
        try:
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        except OSError:
            return False
    command = "open" if sys.platform == "darwin" else "xdg-open"
    if not shutil.which(command):
        return False
    try:
        subprocess.Popen([command, target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def write(memory: MemoryMesh, out: Path, db_label: str) -> Path:
    """Write the viewer for ``memory`` to ``out``, readable only by its owner."""
    out = Path(out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(render(build(memory, db_label)))
    os.replace(tmp, out)
    return out
