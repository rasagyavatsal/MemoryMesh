"""Load the demo scenario (engineering team notes) into a memory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .memory import MemoryMesh

DEMO_FILE = Path(__file__).resolve().parent.parent / "demo" / "team_notes.json"


def load_demo(memory: MemoryMesh, use_claude: bool = False, path: Optional[Path] = None) -> list[dict]:
    """Feed every note to ``memory`` in date order. Returns one log entry per fact.

    With ``use_claude=True`` the facts are re-extracted from each note's text
    with Claude instead of using the pre-structured facts in the file.
    """
    data = json.loads(Path(path or DEMO_FILE).read_text())
    for name, s in data["sources"].items():
        memory.set_trust(name, s["trust"], s.get("description", ""))

    results = []
    for note in data["notes"]:
        if use_claude:
            from .extract import extract_facts
            vocab = {"subjects": memory.store.subjects(),
                     "attributes": sorted({r.attribute_norm for r in memory.store.rows_at(None)})}
            facts = extract_facts(note["text"], note["date"][:10], vocab)
        else:
            facts = note["facts"]
        for fact in facts:
            obs = {**fact, "source": note["source"], "learned_at": note["date"],
                   "quote": fact.get("quote") or note["text"]}
            r = memory.ingest(obs)
            results.append({"date": note["date"], "source": note["source"], "text": note["text"],
                            "fact": fact, **r})
    return results
