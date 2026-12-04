"""Load the demo story into a memory of its own.

The story (``memorymesh/data/maya_notes.json``) follows Maya, a fictional
freelance developer, from June to September 2026 across two client projects
and a side project, and shows every rule of the memory at work.

The demo is replayed into a database marked as a demo database. It is never
loaded into a memory that already holds other facts, so it cannot fill a
real memory, and only a marked database may be wiped and replayed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .memory import MemoryMesh

DEMO_FILE = Path(__file__).resolve().parent / "data" / "maya_notes.json"


def is_demo(memory: MemoryMesh) -> bool:
    return memory.store.get_meta("demo") == "1"


def can_hold_demo(memory: MemoryMesh) -> bool:
    """A demo may go into an empty memory or one that already holds the demo."""
    return is_demo(memory) or not (memory.store.subjects() or memory.log(1))


def load_demo(memory: MemoryMesh, use_claude: bool = False, path: Optional[Path] = None) -> list[dict]:
    """Feed every note to ``memory`` in date order. Returns one log entry per fact.

    With ``use_claude=True`` the facts are re-extracted from each note's text
    with Claude instead of using the pre-structured facts in the file.
    """
    if not can_hold_demo(memory):
        raise ValueError("this memory already holds facts that are not the demo; "
                         "load the demo into a database of its own")
    memory.store.set_meta("demo", "1")
    memory.store.commit()
    data = json.loads(Path(path or DEMO_FILE).read_text())
    for name, s in data["sources"].items():
        memory.set_trust(name, s["trust"], s.get("description", ""))

    results = []
    for note in data["notes"]:
        if use_claude:
            from .extract import extract_facts
            vocab = {"subjects": memory.store.subjects(),
                     "attributes": sorted({r.attribute_norm for r in memory.store.rows_at(None)})}
            # The note's facts all belong to one project (or none); extracted ones do too.
            project = next(iter({f.get("project", "") for f in note["facts"]}))
            facts = [{"project": project, **f}
                     for f in extract_facts(note["text"], note["date"][:10], vocab)]
        else:
            facts = note["facts"]
        for fact in facts:
            obs = {**fact, "source": note["source"], "learned_at": note["date"],
                   "quote": fact.get("quote") or note["text"]}
            r = memory.ingest(obs)
            results.append({"date": note["date"], "source": note["source"], "text": note["text"],
                            "fact": fact, **r})
    return results
