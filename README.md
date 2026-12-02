# MemoryMesh: Conflict-Aware Long-Term AI Memory

**SNH'26 · AI track · SNH-AI-03**

Most agent memories store and retrieve. Real information goes stale, contradicts itself and repeats. MemoryMesh decides what each new piece of information *does* to memory: it can replace, refine, coexist with, reinforce, or be rejected by what is already known. When it cannot tell, it opens a question instead of guessing.

Every fact carries **two timelines**:

| | columns | answers |
|---|---|---|
| **valid time** | `valid_from` / `valid_to` | *What was true on 1 July?* |
| **transaction time** | `recorded_at` / `retired_at` | *What did the agent believe on 1 July?* |

The problem statement's example, run through MemoryMesh:

```text
2026-06-01 cmdb        server-a.python_version = 3.10
    ADD        First claim for this subject/attribute/context.
2026-07-14 deploy-log  server-a.python_version = 3.12   (deployed 2026-07-12)
    REPLACE    Replaces '3.10' with '3.12': deploy-log states the value changed on 2026-07-12.
               The old value is kept as historical.
    STALE      cascade marked billing-worker.runtime_compatible and billing-worker.release_status stale

current("server-a", "python_version")                      -> 3.12   [current]
as_of("server-a", "python_version", "2026-07-01")          -> 3.10   [historical]
believed_at("server-a", "python_version", "2026-07-13")    -> 3.10   (the deploy log had not arrived yet)
as_of("server-a", "python_version", "2026-07-13")          -> 3.12   (what we know about that day today)
```

---

## Quick start

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

```bash
python demo/load_demo.py          # narrated replay of the demo scenario in the terminal
```

```bash
python eval/run_eval.py           # eval table vs. two baselines
```

```bash
pytest -q                         # 39 tests
```

```bash
uvicorn memorymesh.api:app --port 8000   # web UI at http://127.0.0.1:8000, API docs at /docs
```

No API key is needed for any of the above. To enable free-text extraction with Claude, `export ANTHROPIC_API_KEY=...` before starting the server (or run `python demo/load_demo.py --claude`).

On first start the server creates `memorymesh.db` and loads the demo notes. **Reset demo** in the UI wipes and reloads them.

---

## What is in the box

| Output the problem asks for | Where |
|---|---|
| Memory graph | SQLite `beliefs` + `links` + `dependencies` tables; interactive graph in the UI (`/api/graph`) |
| Contradiction engine | `memorymesh/engine.py`: rule-based, pure function, 10 actions, every decision has a stored reason |
| Temporal reasoning | Bitemporal rows; `as_of` (valid time), `believed_at` (transaction time), both together; freshness window |
| Provenance tracker | Every observation logged with source, trust, certainty, quote; every version links to the observation that caused it |
| Context-aware retrieval | Context per fact (`prod`, `staging`), fallback to global, "depends on context" answers, keyword `recall` |
| Demo with conflicting information | `demo/team_notes.json`: 27 notes from an engineering team, June to September 2026 |

Beyond the brief:

* **Eval harness**: 27 scenarios, scored against an append-only memory and a latest-write-wins memory. A separate file lists known failure cases.
* **"What did the agent believe at time T" replay**: a slider in the UI scrubs the whole graph back through time, and a bitemporal chart draws each fact's two timelines.
* **Stale cascades**: when a dependency changes, dependents (and their dependents) become `stale` until re-confirmed.
* **Disputed state that asks**: equal-trust contradictions open a question with the competing options. A person can answer it, or more evidence can settle it.
* **Corrections vs. changes**: a value that *changed* becomes `historical`, and a value that was *wrong* becomes `rejected`. Both stay in memory as provenance.

---

## Architecture

```mermaid
flowchart LR
    subgraph Input
        T[Free-text note] -->|optional, needs API key| X[extract.py<br/>Claude Opus 5.5<br/>structured output]
        J[Structured JSON<br/>observation] --> N
        X --> N
    end
    N[normalize.py<br/>aliases, synonyms,<br/>value tokens] --> E
    subgraph Core["Core (no API key needed)"]
        E[engine.py<br/>decide&#40;obs, candidates&#41;<br/>pure rules] -->|Decision| M[memory.py<br/>apply in one transaction]
        M --> C[stale cascade<br/>through dependencies]
        M --> Q[open / close<br/>questions]
        TR[source trust] --> E
    end
    M --> DB[(SQLite<br/>beliefs · links · dependencies<br/>observations · questions · sources)]
    DB --> R[queries<br/>current · as_of · believed_at<br/>recall · snapshot]
    R --> API[api.py<br/>FastAPI]
    API --> UI[static/index.html<br/>graph · replay · timelines · questions]
    DB --> EV[evaluation.py<br/>vs baselines.py]
```

```text
memorymesh/
  models.py       Observation, Belief, Status, Action, time helpers
  normalize.py    slot matching: "Server A" == "server_a", "Python 3.12" == "3.12", refinement test
  engine.py       the conflict engine: decide(observation, candidates) -> Decision   (pure, no I/O)
  memory.py       MemoryMesh facade: ingest, apply, cascade, disputes, all queries
  store.py        SQLite schema and row access (append-only discipline)
  extract.py      optional Claude extraction (free text -> observations)
  baselines.py    append-only and latest-write-wins memories for comparison
  evaluation.py   eval harness and scoring
  demo.py         loads demo/team_notes.json
  api.py          FastAPI routes + serves the UI
  static/index.html   single-page UI (vanilla JS + Cytoscape.js)
eval/   scenarios.json (27), limitations.json (3), run_eval.py, results.md
demo/   team_notes.json, load_demo.py
tests/  39 pytest tests
```

### Data model

A **belief** has a stable id (`b12`) and one row per **version**. Rows are never edited. The one permitted `UPDATE` sets `retired_at` on the row being replaced, which closes its transaction-time interval. Then version N+1 is inserted.

| column | meaning |
|---|---|
| `subject`, `attribute`, `value`, `context` | the claim, as written; `*_norm` columns hold the normalised forms used for matching |
| `valid_from`, `valid_to` | when it was true in the world (`NULL` `valid_to` = still true) |
| `recorded_at`, `retired_at` | when the memory held this version (`NULL` `retired_at` = active version) |
| `status` | `current` · `historical` · `disputed` · `rejected` · `stale` |
| `confidence` | noisy-OR over independent sources of trust × certainty |
| `sources` | JSON list: source, trust at the time, certainty, learned_at, observation id, quote |
| `reason`, `action` | why this version exists and which engine action wrote it |

Other tables: `links` (supersedes, refines, contradicts, coexists), `dependencies` (belief → slot), `observations` (the full input log with the decision and reason), `questions` (open disputes), `sources` (trust), `aliases`.

A **slot** is `(subject, attribute, context)`. Conflicts only happen inside a slot. Dependencies point at slots rather than beliefs, so a dependent is still found after its dependency has been replaced by a new belief.

### How the engine decides

`engine.decide()` checks these rules in order (see the module docstring for the full version):

| # | Situation | Action | Effect |
|---|---|---|---|
| 1 | `op = retract` | **retract** | target → `rejected`; whatever it had superseded is restored to `current`. A weak source cannot retract a strong claim it did not make |
| 2 | nothing in this context | **add** / **coexist** | coexist when other contexts hold values (`staging` vs `prod`) |
| 3 | claim is about a closed past period (`valid_to` in the past, or dated before every live belief) | **historical** | stored as history; the current value is untouched |
| 4 | same normalised value | **reinforce** | adds the source and raises confidence; re-validates a `stale` fact; can settle a dispute |
| 5 | less specific than a live value (`3.12` vs `3.12.4`) | **reinforce** | consistent, so the detail is kept |
| 6 | more specific (`3.12.4` vs `3.12`) | **modify** | new version of the same belief, `refines` link |
| 7 | the slot is already disputed | **dispute** / **reject** / **resolve** | joins the question, is outweighed, or settles it by authority |
| 8a | different value, and it is a **change**: the source states a later `valid_from`, *or* the old belief is `stale`, *or* it was last confirmed more than 14 days ago | **replace** | old → `historical` with `valid_to` set. If the new source is much weaker, **dispute** instead |
| 8b | different value about the **same time** | trust decides | new much stronger → **replace** as a correction (old → `rejected`); new much weaker → **reject**; close → **dispute** + question |

"Much stronger or weaker" means a confidence gap of at least `trust_margin = 0.25`. Both thresholds are in `EngineConfig`.

### Design decisions (and why)

* **Rules, not an LLM, decide conflicts.** Decisions are deterministic, explainable (every version stores its reason), testable as a pure function, and free to run. Claude is used only at the edge, to turn text into candidate facts. It never edits memory, so a bad extraction can at worst add a weak claim that the rules then weigh.
* **Undated statements describe the moment they were made.** If a note says "CI has 4 runners" on 20 June, `valid_from` defaults to 20 June. A statement that only gives an end date ("until July it was nginx") has an unknown start.
* **Change vs. contradiction.** Two different values can mean the world changed or that someone is wrong. MemoryMesh treats it as a change only when there is evidence of one: a stated date, a stale dependency, or a long silence (freshness window). Otherwise trust decides.
* **Corrections are `rejected`, not `historical`.** Marking a wrong value as "historically valid" would corrupt `as_of` answers. After the CMDB corrects a wiki's port number, `as_of(June 10)` returns the corrected port, while `believed_at(June 10)` still shows what the agent believed then.
* **Ask instead of guessing.** Equal-trust contradictions become `disputed`, and queries return all candidates plus the question. A dispute resolves when more independent evidence arrives (noisy-OR confidence beats the rival by the margin), when a much more trusted source speaks, or when a person answers. Human answers nudge the sources' trust by ±0.05.
* **Independent sources only.** Confidence combines *distinct* sources with noisy-OR, so one source repeating itself does not inflate confidence.
* **Values compare as tokens, not numbers.** `3.10` ≠ `3.1`, `16GB` = `16 gb`, `Python 3.12` = `3.12` for `python_version`.
* **Transaction time only moves forward.** An observation older than the memory's clock is refused. Otherwise "what did we believe at T" could be rewritten after the fact.
* **One transaction per observation.** A decision, its links, its question and its stale cascade are committed together or not at all.

---

## Evaluation

`python eval/run_eval.py` feeds 27 scenarios (43 queries) to three memories. All three use the same subject/attribute/value normalisation, so the comparison measures conflict handling, not string matching.

* **Append-only**: stores every claim and returns every match, like a plain vector-store memory.
* **Latest-write-wins**: key-value overwrite. For replay queries it is also given a write log.

| Category | MemoryMesh | Latest-write-wins | Append-only |
|---|---:|---:|---:|
| basic | 2/2 | 2/2 | 2/2 |
| context | 5/5 | 2/5 | 0/5 |
| dependency | 4/4 | 2/4 | 2/4 |
| dispute | 5/5 | 2/5 | 0/5 |
| refinement | 2/2 | 1/2 | 0/2 |
| replay | 6/6 | 5/6 | 1/6 |
| retraction | 3/3 | 1/3 | 1/3 |
| temporal | 10/10 | 5/10 | 1/10 |
| trust | 6/6 | 3/6 | 1/6 |
| **Query accuracy** | **100.0%** | **53.5%** | **18.6%** |
| Scenarios fully correct | 27/27 | 9/27 | 4/27 |

**How to read this honestly.** I wrote the scenarios alongside the rules, so MemoryMesh's 100% shows that the rules do what they claim. It is not a measure of accuracy on unseen data. What the table does show is *which capabilities* the simpler designs lack: they cannot flag disputes or staleness, keep history, or respect context and trust. Baselines win where those don't matter (`basic`), and latest-write-wins does well on simple replacements.

`eval/limitations.json` holds three cases MemoryMesh gets wrong today, and `run_eval.py` reports them separately:

1. An unknown attribute synonym (`interpreter` vs `python_version`) creates a separate slot, so the conflict is missed.
2. A scheduled future change (`valid_from` after `learned_at`) is treated as current immediately.
3. The same quantity in different units (`16GB` vs `16384 MB`) is seen as a conflict.

The natural fixes would be embedding-based slot matching for (1), as-of-now filtering on valid time for (2), and unit-aware value parsing for (3).

---

## The demo scenario

`demo/team_notes.json` is the notes stream of a fictional payments platform team, June to September 2026, from 8 sources with different trust (CMDB 0.95 down to unreviewed wiki drafts 0.30). It deliberately includes:

| What happens | Engine action |
|---|---|
| server-a upgraded Python 3.10 → 3.12 (deploy log, dated) | **replace**; 3.10 kept as historical |
| billing-worker compatibility and release sign-off depended on server-a's Python | **stale** cascade, two levels |
| Priya re-tests billing-worker on 3.12 | compatibility **re-validated**; release sign-off stays stale |
| Slack says Dana is on call; PagerDuty says Ravi | Slack **rejected** |
| Stand-up says freeze is Friday, Slack says Thursday | **dispute** + question; the runbook later confirms Friday → **resolved** by evidence |
| Wiki draft says port 5433, CMDB says 5432 | **correction**: 5433 rejected, not historical |
| CMDB: Postgres 15 → 15.4 | **modify** (refinement) |
| Wiki draft claims an upgrade to Postgres 16 | weak source claiming a change → **dispute**; the CMDB reconfirms 15.4 → resolved |
| payments-db region: prod us-east-1, staging eu-west-1 | **coexist** by context |
| "Until July the gateway ran nginx", learned in August | **historical**; current envoy untouched |
| "Ignore me about redis, that was staging" | **retract**, then the right facts are added per context |
| CI runners 4 in June, 8 in September | **replace** via the freshness window |
| "I think platform owns checkout now?" (hedged) | **reject** (certainty 0.4) |
| Vendor email says Gold support, Slack says Silver | **dispute**, left open for the live demo |

Suggested demo flow in the UI:

1. Press **▶ Replay** and watch the graph fill in. The counters and questions change as notes arrive.
2. Click server-a's `python_version: 3.12` and read the two-timelines chart and the version history.
3. Drag the slider back to early July. The inspector now shows what the agent believed then.
4. Click billing-worker's `release_status` (purple): it is stale because of the Python upgrade.
5. Answer the open Gold/Silver question. Tick "it changed" to keep Gold as historical.
6. **Ask** "True on date" vs "Believed at" for payments-db `port` on 10 June 2026.
7. **Run eval** in the header.

---

## API

Interactive docs at `/docs`. Main routes:

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/observations` | ingest one observation; returns action, reason, affected and stale beliefs |
| POST | `/api/observations/batch` | ingest many |
| POST | `/api/extract` | free text → facts with Claude (optionally ingest) |
| GET | `/api/current?subject&attribute&context` | current value, status, sources, history, open question |
| GET | `/api/as_of?subject&attribute&when` | valid-time query |
| GET | `/api/believed_at?subject&attribute&at[&valid_at]` | transaction-time replay (bitemporal with `valid_at`) |
| GET | `/api/recall?q&context&at` | keyword search across memory |
| GET | `/api/subject/{subject}` | everything about a subject |
| GET | `/api/graph?at` | graph snapshot at a moment |
| GET | `/api/slot?subject&attribute` | every version in a slot (timeline data) |
| GET | `/api/beliefs/{id}` | versions, links, dependencies |
| GET | `/api/log` | observation log with decisions |
| GET / POST | `/api/questions`, `/api/questions/{id}/resolve` | disputes |
| GET / PUT | `/api/sources` | trust scores |
| GET | `/api/eval` | run the eval |
| POST | `/api/reset?demo=true` | wipe and optionally reload the demo |

Example observation:

```json
{"subject": "server-a", "attribute": "python_version", "value": "3.12",
 "source": "deploy-log", "learned_at": "2026-07-14", "valid_from": "2026-07-12",
 "context": "", "certainty": 1.0, "op": "assert",
 "depends_on": [{"subject": "base-image", "attribute": "version"}]}
```

Library use:

```python
from memorymesh import MemoryMesh
m = MemoryMesh("memory.db")
m.set_trust("cmdb", 0.95)
m.ingest({...})
m.current("server-a", "python_version")
m.believed_at("server-a", "python_version", "2026-07-13")
```

---

## Scalability and feasibility

* **Ingest cost** depends on the slot, not the memory. Each observation reads only the active rows of its own (subject, attribute) slot through an index, plus the dependents of that slot for the cascade.
* **Queries** are indexed by slot and by transaction time. `believed_at` is a range predicate on (`recorded_at`, `retired_at`).
* **Growth** is append-only: one row per version. Old versions could be archived to cold storage without losing the audit trail.
* **SQLite in WAL mode** handles a single agent or team comfortably. The schema is plain SQL, so moving to Postgres for multi-writer or multi-tenant use only means swapping `store.py`.
* **No model calls on the hot path.** Conflict decisions are microseconds of Python. Claude is only invoked when free text needs structuring, and that call can be batched or swapped for a smaller model.
* **Current limits:** lexical recall (no embeddings), a hand-maintained synonym table, one global trust per source (not per topic), and whole-graph snapshots in the UI that are fine for thousands of beliefs but would need pagination beyond that.

---

## Third-party models, libraries and data

| Item | Use | Required? |
|---|---|---|
| **Claude Opus 5.5** (`claude-opus-5-5`, Anthropic API) | free-text → structured facts in `extract.py`, via structured outputs (`client.beta.messages.parse`) with server-side refusal fallback (`fallbacks="default"`) | Optional |
| [`anthropic`](https://pypi.org/project/anthropic/) Python SDK | client for the above | Installed; only called for extraction |
| [FastAPI](https://fastapi.tiangolo.com/) | HTTP API | Yes |
| [Uvicorn](https://www.uvicorn.org/) | ASGI server | Yes |
| [Pydantic](https://docs.pydantic.dev/) | request models and extraction schema | Yes |
| SQLite (Python standard library `sqlite3`) | storage | Yes |
| [Cytoscape.js 3.30.2](https://js.cytoscape.org/) (loaded from cdnjs) | graph rendering in the UI | UI only; the rest of the UI works if it fails to load |
| [pytest](https://pytest.org/), [httpx](https://www.python-httpx.org/) | tests, FastAPI `TestClient` | Dev only |

**Datasets:** none. The demo notes (`demo/team_notes.json`) and eval scenarios (`eval/*.json`) are synthetic and hand-written for this project. All names, systems and events are fictional.

---

## Running the tests

```bash
pytest -q
```

The suite covers each engine rule as a pure function, end-to-end bitemporal queries, version immutability, the stale cascade (including cycles), dispute questions and resolution, context fallback, recall, persistence, the API, the eval regression (MemoryMesh must beat both baselines), extraction against a fake Claude client, and concurrent API reads. No network or API key is needed.
