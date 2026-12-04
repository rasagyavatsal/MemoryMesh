"""FastAPI service and web UI for MemoryMesh.

    uvicorn memorymesh.api:app --reload
    open http://127.0.0.1:8000

Environment:
    MEMORYMESH_DB        SQLite file (default: memorymesh.db)
    MEMORYMESH_DEMO      "1" (default) loads the demo notes when the database is empty
    ANTHROPIC_API_KEY    optional; enables free-text extraction with Claude
    MEMORYMESH_EMBEDDINGS  optional; "voyage" or "local" adds recall by meaning
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import embeddings
from .demo import load_demo
from .evaluation import run as run_eval
from .memory import MemoryMesh

STATIC = Path(__file__).resolve().parent / "static"
DB_PATH = os.environ.get("MEMORYMESH_DB", "memorymesh.db")


class _State:
    """Holds the live memory; reset swaps in a fresh database."""

    def __init__(self):
        self.lock = threading.Lock()
        self.memory = MemoryMesh(DB_PATH, embedder=embeddings.from_env())
        if os.environ.get("MEMORYMESH_DEMO", "1") == "1" and not self.memory.store.subjects():
            load_demo(self.memory)

    def reset(self, with_demo: bool) -> None:
        with self.lock:
            self.memory.store.conn.close()
            if DB_PATH != ":memory:":
                for suffix in ("", "-wal", "-shm"):
                    Path(DB_PATH + suffix).unlink(missing_ok=True)
            self.memory = MemoryMesh(DB_PATH, embedder=self.memory.embedder)
            if with_demo:
                load_demo(self.memory)


state = _State()
app = FastAPI(title="MemoryMesh", version="0.1.0",
              description="Conflict-aware, bitemporal long-term memory for AI agents.")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def mem() -> MemoryMesh:
    return state.memory


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------------------------------------------------------------- models
class DependencyIn(BaseModel):
    subject: str
    attribute: str
    context: str = ""


class ObservationIn(BaseModel):
    subject: str
    attribute: str
    value: Optional[str] = None
    source: str = "user"
    learned_at: Optional[str] = Field(None, description="When the memory is told (default: now)")
    valid_from: Optional[str] = Field(None, description="When the fact became true, if stated")
    valid_to: Optional[str] = Field(None, description="When the fact stopped being true, if stated")
    context: str = ""
    certainty: float = 1.0
    op: str = "assert"
    quote: str = ""
    kind: str = Field("unknown", description="'change', 'correction' or 'unknown': what the source "
                                             "says about a value it contradicts")
    derived_from: str = Field("", description="Where the source copied the claim from, if known")
    multi_valued: bool = Field(False, description="The attribute holds several values at once "
                                                  "(only applied the first time it is used)")
    depends_on: list[DependencyIn] = []


class ExtractIn(BaseModel):
    text: str
    source: str = "user"
    learned_at: Optional[str] = None
    ingest: bool = True


class ResolveIn(BaseModel):
    belief_id: str
    mode: str = "correct"
    note: str = ""


class SourceIn(BaseModel):
    name: str
    trust: float
    description: str = ""


# ---------------------------------------------------------------- routes
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def status():
    m = mem()
    from .extract import MODEL
    return {"claude_available": bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
            "model": MODEL, "db": DB_PATH, "clock": m.store.get_meta("clock"),
            "subjects": len(m.store.subjects()), "observations": len(m.log())}


@app.post("/api/observations")
def ingest(obs: ObservationIn):
    return _guard(mem().ingest, obs.model_dump())


@app.post("/api/observations/batch")
def ingest_batch(items: list[ObservationIn]):
    return [_guard(mem().ingest, o.model_dump()) for o in items]


@app.post("/api/extract")
def extract(body: ExtractIn):
    from .extract import ExtractionError, extract_facts
    m = mem()
    vocab = {"subjects": m.store.subjects(),
             "attributes": sorted({r.attribute_norm for r in m.store.rows_at(None)})}
    try:
        facts = extract_facts(body.text, (body.learned_at or "")[:10] or None, vocab)
    except ExtractionError as e:
        raise HTTPException(status_code=503, detail=str(e))
    results = []
    if body.ingest:
        for f in facts:
            results.append(_guard(m.ingest, {**f, "source": body.source, "learned_at": body.learned_at,
                                             "quote": f.get("quote") or body.text}))
    return {"facts": facts, "results": results}


@app.get("/api/current")
def current(subject: str, attribute: str, context: Optional[str] = None):
    return _guard(mem().current, subject, attribute, context)


@app.get("/api/as_of")
def as_of(subject: str, attribute: str, when: str, context: Optional[str] = None):
    return _guard(mem().as_of, subject, attribute, when, context)


@app.get("/api/believed_at")
def believed_at(subject: str, attribute: str, at: str, context: Optional[str] = None,
                valid_at: Optional[str] = None):
    return _guard(mem().believed_at, subject, attribute, at, context, valid_at)


@app.get("/api/subject/{subject}")
def subject(subject: str, context: Optional[str] = None):
    return _guard(mem().subject, subject, context)


@app.get("/api/recall")
def recall(q: str, context: Optional[str] = None, at: Optional[str] = None, limit: int = 5):
    return _guard(mem().recall, q, context, at, limit)


@app.get("/api/graph")
def graph(at: Optional[str] = None):
    return _guard(mem().snapshot, at)


@app.get("/api/slot")
def slot(subject: str, attribute: str):
    return _guard(mem().slot_versions, subject, attribute)


@app.get("/api/beliefs/{belief_id}")
def belief(belief_id: str):
    return _guard(mem().belief, belief_id)


@app.get("/api/log")
def log(limit: int = 500):
    return mem().log(limit)


@app.get("/api/timeline")
def timeline():
    return mem().timeline()


@app.get("/api/questions")
def questions(status: Optional[str] = None):
    return mem().questions(status)


@app.post("/api/questions/{qid}/resolve")
def resolve(qid: int, body: ResolveIn):
    return _guard(mem().resolve_question, qid, body.belief_id, body.mode, None, body.note)


@app.put("/api/attributes/{attribute}")
def set_attribute(attribute: str, multi_valued: bool = True):
    return _guard(mem().set_multi_valued, attribute, multi_valued)


@app.get("/api/sources")
def sources():
    return mem().sources()


@app.put("/api/sources")
def set_source(body: SourceIn):
    _guard(mem().set_trust, body.name, body.trust, body.description)
    return mem().sources()


@app.post("/api/reset")
def reset(demo: bool = True):
    state.reset(with_demo=demo)
    return status()


@app.get("/api/eval")
def evaluation():
    res = run_eval()
    res.pop("details", None)
    return res
