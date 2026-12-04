"""The viewer: one self-contained HTML file showing a memory, with no server.

``memorymesh ui`` and ``memorymesh demo`` write it and open it in the browser.
Everything the page shows is worked out here, by the same code that answers
the agent, and embedded in the file as JSON:

- the graph at every moment the replay slider can stop at, stored as the
  changes from one moment to the next so the file grows with the history,
  not with the history times its size;
- every belief, its slot's versions, and the answer for its slot now and at
  each moment that answer can change (when a version is written or retired,
  or a value becomes or stops being true), so the inspector can show what was
  believed at any replay moment;
- the decision log, sources and questions, and what each origin of a claim means.

The graph library, Cytoscape.js, is built into the file as well, so the
page needs no network. The file is a snapshot: run the command again to see
newer facts. It is read-only, since Claude stores facts and resolves
questions through the MCP tools. It holds the whole memory, so it is written
next to the database and readable only by its owner.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from .demo import is_demo
from .memory import MemoryMesh
from .models import ORIGINS
from .normalize import split_scope

STATIC = Path(__file__).resolve().parent / "static"
TEMPLATE = STATIC / "index.html"
GRAPH_LIBRARY = STATIC / "cytoscape.min.js"  # Cytoscape.js 3.30.2, MIT licence, from cdnjs
PLACEHOLDER = "__MEMORYMESH_DATA__"
LIBRARY_PLACEHOLDER = "__CYTOSCAPE__"


def _key(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _frames(memory: MemoryMesh, times: list[str]) -> dict:
    """The graph at each replay stop (and now, last), as changes from the stop before."""
    nodes: dict[str, int] = {}
    edges: dict[str, int] = {}
    node_list, edge_list, frames = [], [], []
    prev_n: set[int] = set()
    prev_e: set[int] = set()
    projects: set[str] = set()
    for at in [*times, None]:
        g = memory.snapshot(at)
        projects.update(g["projects"])
        cur_n, cur_e = set(), set()
        for n in g["nodes"]:
            k = _key(n)
            if k not in nodes:
                nodes[k] = len(node_list)
                node_list.append(n)
            cur_n.add(nodes[k])
        for e in g["edges"]:
            if e["kind"] == "has":
                continue  # subjects are drawn as containers
            k = _key(e)
            if k not in edges:
                edges[k] = len(edge_list)
                edge_list.append(e)
            cur_e.add(edges[k])
        frames.append({"n+": sorted(cur_n - prev_n), "n-": sorted(prev_n - cur_n),
                       "e+": sorted(cur_e - prev_e), "e-": sorted(prev_e - cur_e)})
        prev_n, prev_e = cur_n, cur_e
    return {"nodes": node_list, "edges": edge_list, "frames": frames, "projects": sorted(projects)}


def _slot_key(s: str, a: str, ctx: str = "") -> str:
    return f"{s}|{a}|{ctx}"


def _answers(memory: MemoryMesh, beliefs: dict[str, dict]) -> tuple[dict, dict, dict]:
    """For each belief's slot: its versions, the answer now, and the answer as believed
    from each moment it can change."""
    slots, current, believed = {}, {}, {}
    for b in beliefs.values():
        last = b["versions"][-1]
        s, a, ctx = last["subject_norm"], last["attribute_norm"], last["context"] or ""
        sk = _slot_key(s, a)
        if sk not in slots:
            slots[sk] = memory.slot_versions(last["subject"], last["attribute"],
                                             project=split_scope(s)[0])
        key = _slot_key(s, a, ctx)
        if key in current:
            continue
        current[key] = memory._current_at(s, a, last["subject"], last["attribute"], ctx or None)
        moments = sorted({t for v in slots[sk]["versions"]
                          for t in (v["recorded_at"], v["retired_at"], v["valid_from"], v["valid_to"]) if t})
        believed[key] = [[t, memory._believed_at(s, a, last["subject"], last["attribute"], t, ctx or None)]
                         for t in moments]
    return slots, current, believed


def build(memory: MemoryMesh, db_label: str, with_eval: Optional[bool] = None) -> dict:
    """Everything the page shows, as one JSON-ready dict."""
    demo = is_demo(memory)
    times = memory.timeline()
    graph = _frames(memory, times)
    belief_ids = {n["id"] for n in graph["nodes"] if n["type"] == "belief"}
    beliefs = {bid: memory.belief(bid) for bid in sorted(belief_ids)}
    subjects = {}
    for n in graph["nodes"]:
        if n["type"] == "subject" and n["id"] not in subjects:
            project, name = split_scope(n["id"][2:])
            subjects[n["id"]] = memory.subject(name, project=project or None)
    slots, current, believed = _answers(memory, beliefs)
    data = {"mode": "demo" if demo else "personal", "db": db_label,
            "clock": memory.store.get_meta("clock"), "times": times, "graph": graph,
            "log": memory.log(10 ** 9), "sources": memory.sources(), "questions": memory.questions(),
            "subjects": subjects, "beliefs": beliefs, "slots": slots, "current": current,
            "believed": believed, "origins": ORIGINS}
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
