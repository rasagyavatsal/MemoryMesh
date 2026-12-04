"""FastAPI service and web UI for MemoryMesh.

    memorymesh ui                     # the personal memory
    memorymesh demo                   # the demo story, in a database of its own
    uvicorn memorymesh.api:app        # configured from the environment

Environment (for ``memorymesh.api:app``):
    MEMORYMESH_DB        SQLite file (default: the personal memory, ~/.memorymesh/memory.db;
                         with MEMORYMESH_DEMO=1, the demo database ~/.memorymesh/demo.db)
    MEMORYMESH_DEMO      "1" serves the demo: the story is loaded into an empty database and
                         Reset is allowed. The demo is never loaded into a memory with other facts.
    ANTHROPIC_API_KEY    optional; enables free-text extraction with Claude
    MEMORYMESH_EMBEDDINGS  optional; "voyage" or "local" adds recall by meaning
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import embeddings, paths
from .demo import can_hold_demo, load_demo
from .evaluation import run as run_eval
from .memory import MemoryMesh

STATIC = Path(__file__).resolve().parent / "static"


class _State:
    """Holds the live memory. In demo mode, reset swaps in a fresh demo database."""

    def __init__(self, db_path: str, demo: bool):
        self.lock = threading.Lock()
        self.db_path, self.demo = db_path, demo
        if demo and paths.is_personal(db_path):
            raise ValueError(f"{db_path} is the personal memory; the demo needs a database of its own")
        self.memory = MemoryMesh(db_path, embedder=embeddings.from_env())
        if demo and can_hold_demo(self.memory) and not self.memory.store.subjects():
            load_demo(self.memory)

    def can_reset(self) -> bool:
        """Only a demo database is ever wiped: never the personal memory, and never a
        memory that holds facts other than the demo."""
        return (self.demo and can_hold_demo(self.memory)
                and not paths.is_personal(self.db_path))

    def reset(self, with_demo: bool) -> None:
        with self.lock:
            if not self.can_reset():
                raise HTTPException(status_code=403, detail="Reset only works on the demo database.")
            self.memory.store.conn.close()
            if self.db_path != ":memory:":
                for suffix in ("", "-wal", "-shm"):
                    Path(self.db_path + suffix).unlink(missing_ok=True)
            self.memory = MemoryMesh(self.db_path, embedder=self.memory.embedder)
            self.memory.store.set_meta("demo", "1")
            self.memory.store.commit()
            if with_demo:
                load_demo(self.memory)


def state(request: Request) -> _State:
    return request.app.state.memory


def mem(request: Request) -> MemoryMesh:
    return request.app.state.memory.memory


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
    project: Optional[str] = None


class ObservationIn(BaseModel):
    subject: str
    attribute: str
    value: Optional[str] = None
    source: str = "user"
    learned_at: Optional[str] = Field(None, description="When the memory is told (default: now)")
    valid_from: Optional[str] = Field(None, description="When the fact became true, if stated")
    valid_to: Optional[str] = Field(None, description="When the fact stopped being true, if stated")
    context: str = ""
    project: str = Field("", description="Project the fact belongs to; empty for a fact about "
                                         "the person, seen by every project")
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
    project: str = ""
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
router = APIRouter()
Mem = Depends(mem)


@router.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@router.get("/api/status")
def status(st: _State = Depends(state)):
    m = st.memory
    from .extract import MODEL
    return {"claude_available": bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
            "model": MODEL, "db": st.db_path, "mode": "demo" if st.demo else "personal",
            "can_reset": st.can_reset(), "clock": m.store.get_meta("clock"),
            "subjects": len(m.store.subjects()), "observations": len(m.log())}


@router.post("/api/observations")
def ingest(obs: ObservationIn, m: MemoryMesh = Mem):
    return _guard(m.ingest, obs.model_dump())


@router.post("/api/observations/batch")
def ingest_batch(items: list[ObservationIn], m: MemoryMesh = Mem):
    return [_guard(m.ingest, o.model_dump()) for o in items]


@router.post("/api/extract")
def extract(body: ExtractIn, m: MemoryMesh = Mem):
    from .extract import ExtractionError, extract_facts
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
                                             "project": body.project,
                                             "quote": f.get("quote") or body.text}))
    return {"facts": facts, "results": results}


@router.get("/api/current")
def current(subject: str, attribute: str, context: Optional[str] = None,
            project: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.current, subject, attribute, context, project)


@router.get("/api/as_of")
def as_of(subject: str, attribute: str, when: str, context: Optional[str] = None,
          project: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.as_of, subject, attribute, when, context, project)


@router.get("/api/believed_at")
def believed_at(subject: str, attribute: str, at: str, context: Optional[str] = None,
                valid_at: Optional[str] = None, project: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.believed_at, subject, attribute, at, context, valid_at, project)


@router.get("/api/subject/{subject}")
def subject(subject: str, context: Optional[str] = None, project: Optional[str] = None,
            m: MemoryMesh = Mem):
    return _guard(m.subject, subject, context, project)


@router.get("/api/recall")
def recall(q: str, context: Optional[str] = None, at: Optional[str] = None, limit: int = 5,
           project: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.recall, q, context, at, limit, project)


@router.get("/api/graph")
def graph(at: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.snapshot, at)


@router.get("/api/slot")
def slot(subject: str, attribute: str, project: Optional[str] = None, m: MemoryMesh = Mem):
    return _guard(m.slot_versions, subject, attribute, project)


@router.get("/api/beliefs/{belief_id}")
def belief(belief_id: str, m: MemoryMesh = Mem):
    return _guard(m.belief, belief_id)


@router.get("/api/log")
def log(limit: int = 500, m: MemoryMesh = Mem):
    return m.log(limit)


@router.get("/api/timeline")
def timeline(m: MemoryMesh = Mem):
    return m.timeline()


@router.get("/api/questions")
def questions(status: Optional[str] = None, project: Optional[str] = None, m: MemoryMesh = Mem):
    return m.questions(status, project)


@router.get("/api/attention")
def attention(project: Optional[str] = None, m: MemoryMesh = Mem):
    return m.attention(project)


@router.post("/api/questions/{qid}/resolve")
def resolve(qid: int, body: ResolveIn, m: MemoryMesh = Mem):
    return _guard(m.resolve_question, qid, body.belief_id, body.mode, None, body.note)


@router.put("/api/attributes/{attribute}")
def set_attribute(attribute: str, multi_valued: bool = True, m: MemoryMesh = Mem):
    return _guard(m.set_multi_valued, attribute, multi_valued)


@router.get("/api/sources")
def sources(m: MemoryMesh = Mem):
    return m.sources()


@router.put("/api/sources")
def set_source(body: SourceIn, m: MemoryMesh = Mem):
    _guard(m.set_trust, body.name, body.trust, body.description)
    return m.sources()


@router.post("/api/reset")
def reset(demo: bool = True, st: _State = Depends(state)):
    st.reset(with_demo=demo)
    return status(st)


@router.get("/api/eval")
def evaluation():
    res = run_eval()
    res.pop("details", None)
    return res


def create_app(db_path: Optional[str] = None, demo: bool = False) -> FastAPI:
    """The web UI and HTTP API over one memory: the personal one, or the demo with ``demo``."""
    db = db_path or (paths.demo_db() if demo else paths.personal_db())
    application = FastAPI(title="MemoryMesh", version="0.1.0",
                          description="Conflict-aware, bitemporal long-term memory for AI agents.")
    application.state.memory = _State(db, demo)
    application.mount("/static", StaticFiles(directory=STATIC), name="static")
    application.include_router(router)
    return application


def _from_env() -> FastAPI:
    return create_app(os.environ.get("MEMORYMESH_DB"), demo=os.environ.get("MEMORYMESH_DEMO") == "1")


def __getattr__(name: str):
    # ``uvicorn memorymesh.api:app`` builds the app on first use, so importing
    # this module (as the CLI and tests do) opens no database.
    if name == "app":
        globals()["app"] = application = _from_env()
        return application
    raise AttributeError(name)
