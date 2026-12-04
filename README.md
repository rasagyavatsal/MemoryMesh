# MemoryMesh

Conflict-aware long-term memory for AI agents, built for SNH'26 (AI track, problem SNH-AI-03).

Most agent memories just store facts and look them up later. Real information goes stale, contradicts itself and repeats, so MemoryMesh decides what each new fact does to what it already knows. A new fact can replace an old one, refine it, live alongside it in a different context, back it up, or be rejected. When two equally trusted sources disagree, MemoryMesh asks a person instead of guessing.

Every fact keeps two timelines: when it was true in the world, and when the agent believed it. That lets you ask both "what was true on 1 July?" and "what did the agent think on 1 July?", which differ whenever news arrives late. Here is the problem statement's example:

```text
2026-06-01  cmdb        server-a python_version = 3.10    → added
2026-07-14  deploy-log  server-a python_version = 3.12    → replaces 3.10, which is kept as history
            (the log says the upgrade happened on 2026-07-12)

current                         → 3.12
true on 2026-07-01              → 3.10
believed on 2026-07-13          → 3.10   (the deploy log hadn't arrived yet)
true on 2026-07-13, as known now → 3.12
```

The upgrade also marks two facts about billing-worker as stale, because they depended on server-a's Python version.

## Running it

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

uvicorn memorymesh.api:app --port 8000   # web UI at http://127.0.0.1:8000, API docs at /docs
python demo/load_demo.py                 # replay the demo in the terminal
python eval/run_eval.py                  # compare against two simpler memories
pytest -q                                # run the tests
```

None of this needs an API key. To turn free-text notes into facts with Claude, set `ANTHROPIC_API_KEY` before starting the server. To let recall find facts by meaning as well as by keyword, set `MEMORYMESH_EMBEDDINGS` to `voyage` (with `VOYAGE_API_KEY`) or to `local` (with sentence-transformers installed); `memorymesh/embeddings.py` explains the options. On first start the server creates `memorymesh.db` and loads the demo notes, and the Reset demo button reloads them.

## How it decides

Facts are grouped by subject, attribute and context, such as server-a's Python version in prod. Conflicts only happen within one group, so a staging value and a prod value simply live side by side. An attribute can also be marked as holding several values at once, like the services a server runs, and then a new value joins the others instead of conflicting with them, while a retraction or an end date removes just one.

When a new fact disagrees with an existing one, the key question is whether the world changed or someone is wrong. MemoryMesh treats it as a change only when there's evidence: the source gives a date, the source says the value changed, or the old fact is stale. A change keeps the old value as history, unless the source claiming it is much less trusted, in which case it opens a question. Otherwise, or when the source says the old value was wrong, trust decides: a much more trusted source corrects the old value and marks it rejected, a much less trusted one is rejected itself, and two sources of similar trust open a question. "Much more trusted" means a confidence gap of at least 0.25. When nobody has confirmed the old fact in 14 days and the source doesn't say which it is, MemoryMesh asks whether the value changed or was wrong, unless the new source is much more trusted.

A dispute settles when a person answers the question, when a much more trusted source speaks, or when enough independent sources agree on one side. Repeating the same source doesn't add confidence, and neither do copies: claims with the same stated origin, or the same quote of five or more words, count as one source. Every version of every fact stores the reason it was written, and old versions are never edited, which is what makes the "what did the agent believe then" view possible.

Conflicts are decided by fixed rules rather than an LLM, so decisions are predictable, explainable, testable and free to run. A language model only reads: it turns free text into candidate facts and says what the wording implies, such as whether a note reports a change or a correction, and the rules treat that as evidence like a stated date. It never changes memory directly.

The rules live in `memorymesh/engine.py`, which is the best place to start reading. `memory.py` applies each decision and answers queries, `store.py` holds the SQLite tables, `normalize.py` makes "Server A" match "server_a", `extract.py` is the optional Claude step, and `embeddings.py` the optional recall by meaning. The web UI is a single page in `memorymesh/static/index.html`.

## Evaluation

`eval/run_eval.py` runs 33 scenarios with 54 questions against MemoryMesh and two simpler memories: one that keeps every claim, and one where the latest write wins. MemoryMesh answers all 54 correctly, the latest-write-wins memory 48.1% and the keep-everything memory 18.5%. The full breakdown by category is in `eval/results.md`.

I wrote these scenarios alongside the rules, so 100% shows that the rules do what they claim, not how well MemoryMesh does on data it hasn't seen. What the comparison does show is what the simpler designs can't do: flag disputes or stale facts, keep history, or respect context and trust.

`eval/limitations.json` holds three cases MemoryMesh still gets wrong. A synonym it doesn't know, like "interpreter" for "python_version", splits one fact into two until someone confirms an alias, and "16GB" and "16384 MB" look like a conflict. An attribute that holds several values at once turns each new value into a dispute until someone marks it as multi-valued. These and other planned improvements are tracked as GitHub issues.

## How it compares

The closest existing system is Graphiti, the temporal knowledge graph behind Zep. It also gives every fact two timelines and keeps a contradicted fact as history instead of deleting it. The difference is who decides: Graphiti asks an LLM whether a new fact invalidates an old one, while MemoryMesh uses fixed rules that weigh how much each source is trusted, and it asks a person when equally trusted sources disagree. MemoryMesh also tracks which facts depend on others and marks them stale when one changes, which I haven't found in Graphiti or the other systems here.

Mem0, probably the best-known memory layer for agents, used to have an LLM choose whether each new fact adds, updates or deletes a memory. Since its April 2026 algorithm it only adds: old and new facts sit side by side, and retrieval is left to rank the current one first. That makes writes cheap, but no conflict is ever decided, and there's no record of when a fact was true or which source to trust. Letta (formerly MemGPT) lets the agent edit its own memory, so whatever it writes last wins, which is the latest-write-wins baseline in the evaluation.

The individual ideas are older than LLM agents. Bitemporal databases like XTDB keep the same two timelines, truth maintenance systems from 1980s AI tracked which beliefs rest on which, and research on truth discovery weighs conflicting claims by how reliable their sources are. Recent papers are moving the same way: TOKI (arXiv 2606.06240) treats contradiction resolution as bitemporal operators applied at write time, though it keeps an LLM as the judge, and MemTransit (arXiv 2608.03699) is a benchmark where each update must be appended, revised, ignored, rejected or deferred. MemoryMesh brings these ideas together for agent memory and keeps the LLM out of the decisions.

## The demo

`demo/team_notes.json` holds notes from a fictional payments team, written between June and September 2026 by eight sources ranging from the CMDB (most trusted) to unreviewed wiki drafts (least trusted). It includes a Python upgrade that makes dependent facts stale, a wiki draft corrected by the CMDB, a deadline two people disagree on until the runbook settles it, prod and staging values that both hold, a retracted claim, a hedged guess that gets rejected, and one dispute left open to answer live.

To walk through it in the UI, press Replay and watch the graph fill in. Click server-a's Python version to see its two timelines, then drag the time slider back to early July to see what the agent believed then. Click billing-worker's release status to see a fact gone stale. Answer the open Gold vs Silver support question. Finally, ask about payments-db's port on 10 June 2026 using both "True on date" and "Believed at" to see the difference between a correction and a change.

## Using it from code

The HTTP API is documented at `/docs` when the server is running. From Python:

```python
from memorymesh import MemoryMesh

m = MemoryMesh("memory.db")
m.set_trust("cmdb", 0.95)
m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.12",
          "source": "cmdb", "learned_at": "2026-07-14", "valid_from": "2026-07-12"})
m.current("server-a", "python_version")
m.believed_at("server-a", "python_version", "2026-07-13")
```

## Using it from an agent

MemoryMesh also runs as an MCP server, so Claude Code, Claude Desktop or any other MCP client can use it as memory. The repo's `.mcp.json` registers it for Claude Code: install the requirements, open Claude Code in this folder and approve the `memorymesh` server. Other clients can run `python -m memorymesh.mcp_server` over stdio.

The agent's facts go through the same rules as everything else, and its own model does the reading the rules can't. When a fact contradicts an earlier one, the agent says whether the source reported a change or a correction, or that it can't tell, in which case the memory asks you. It says where a source got a claim it is passing on, so five pages copying one org chart count as one source, and it marks an attribute as holding several values the first time it stores one. None of this needs an API key, because the model is whichever one the agent already runs. The rules still decide every conflict, and when equally trusted sources disagree the agent gets a question to ask you instead of a value.

When the agent stores a fact under an attribute the subject has never had, and the name resembles one it already has (like "interpreter" with the value "Python 3.12" next to "python_version"), the result points out the likely match. The agent asks you, and adds an alias only if you agree; marking an existing attribute as multi-valued works the same way. The facts under both names are then compared by the same rules as any new fact, so an upgrade stored under the new name replaces the old value rather than opening a question. The server reads the same `MEMORYMESH_DB` as the web UI, so the UI shows what the agent wrote. The tools are described in `memorymesh/mcp_server.py`.

## Scaling

Adding a fact only reads the existing facts in the same group, through an index, so it doesn't slow down as memory grows. Memory grows by one row per version, and no model is called when deciding conflicts. SQLite is enough for one agent or team, and the storage layer is plain SQL that could move to Postgres for heavier use. Recall is keyword search by default. With embeddings turned on it also ranks facts by meaning, embedding each fact's description once and caching it, but it compares the query with every fact, and the UI loads the whole graph at once. Both work for thousands of facts but would need an index and paging beyond that.

## Third-party tools and AI use

MemoryMesh uses Claude Opus 5.5 through the Anthropic API for one thing: turning free-text notes into structured facts in `extract.py`. Recall by meaning can optionally use Voyage AI embeddings or a local sentence-transformers model. Neither model decides conflicts, and everything except these two optional steps runs without an API key. The service is built on FastAPI, Uvicorn and Pydantic, the agent interface on the MCP Python SDK, stores data in SQLite, and draws the graph in the UI with Cytoscape.js. Tests use pytest and httpx.

The code was written with help from Claude Code. The demo notes and eval scenarios were written for this project, and every name, system and event in them is fictional. No other datasets are used.

## License

MIT. See [LICENSE](LICENSE).
