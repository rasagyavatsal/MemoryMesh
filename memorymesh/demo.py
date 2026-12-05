"""Load Maya's demo story into a dedicated memory."""

from __future__ import annotations

import json
from pathlib import Path

from .memory import MemoryMesh

DEMO_FILE = Path(__file__).resolve().parent / "data" / "maya_notes.json"


def is_demo(memory: MemoryMesh) -> bool:
    return memory.store.get_meta("demo") == "1"


def can_hold_demo(memory: MemoryMesh) -> bool:
    return is_demo(memory) or not (memory.store.subjects() or memory.log(1))


def load_demo(memory: MemoryMesh, use_claude: bool = False, path: Path | None = None) -> list[dict]:
    if not can_hold_demo(memory):
        raise ValueError("this memory already holds facts that are not the demo; load the demo into a database of its own")
    memory.store.set_meta("demo", "1")
    memory.store.commit()
    data = json.loads(Path(path or DEMO_FILE).read_text())
    for name, s in data["sources"].items():
        memory.set_trust(name, s["trust"], s.get("description", ""))
    results = []
    for note in data["notes"]:
        if use_claude:
            from .extract import extract_facts
            vocab = {"subjects": memory.store.subjects(), "attributes": sorted({r.attribute_norm for r in memory.store.rows_at(None)})}
            proj = next(iter({f.get("project", "") for f in note["facts"]}))
            facts = [{"project": proj, **f} for f in extract_facts(note["text"], note["date"][:10], vocab)]
        else:
            facts = note["facts"]
        for fact in facts:
            r = memory.ingest({**fact, "source": note["source"], "learned_at": note["date"], "quote": fact.get("quote") or note["text"]})
            results.append({"date": note["date"], "source": note["source"], "text": note["text"], "fact": fact, **r})
    return results
