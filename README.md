# MemoryMesh

Long-term memory for Claude Code that keeps up when facts change.

Built for SNH'26, AI track, challenge **SNH-AI-03: Conflict-Aware Long-Term AI Memory**. Slides: [`submission/MemoryMesh-SNH26.pdf`](submission/MemoryMesh-SNH26.pdf). Demo video (4:28): [`submission/MemoryMesh-demo.mp4`](submission/MemoryMesh-demo.mp4).

## The problem

In June you tell Claude Code "Server A runs Python 3.10". In July you tell it "we moved Server A to 3.12". A week later you ask which Python Server A runs.

The memory in most AI coding tools just stores both notes and has to guess, so it can answer 3.10. MemoryMesh answers 3.12, knows it was 3.10 until July, and warns you that the payments tests were only run on 3.10.

## What it does

When new information arrives, MemoryMesh decides what it means for what it already holds:

| When | Example | MemoryMesh |
|---|---|---|
| A value changes | Python 3.10 → 3.12 | 3.12 becomes current, 3.10 is kept as history |
| More detail arrives | 3.12 → 3.12.4 | Updates the same fact |
| It depends on the setting | `develop` on staging, `main` on prod | Keeps both, each with its setting |
| A weak source disagrees | An old wiki page | Rejects it and records why |
| Equal sources disagree | PM says 1 Sep, CTO says 15 Sep | Asks you which is right |
| Something it relied on changes | Tests passed on 3.10 | Flags the test result for a re-check |

Every version records when it was true in the world, when MemoryMesh learned it, who said it, their exact words and a confidence score. So you can ask three different questions and get three honest answers:

```text
2026-06-06  contract     shop-db primary_region = eu-west-1
2026-08-10  elena-email  shop-db primary_region = eu-central-1  (moved on 2026-08-01)

current                -> eu-central-1
as_of 2026-08-05       -> eu-central-1   what was true that day
believed_at 2026-08-05 -> eu-west-1      what the assistant knew that day
```

## How it works

```mermaid
flowchart LR
    A[Claude Code session] -->|after each answer| B[Curator: Claude]
    B -->|proposed changes as JSON| C[Checker: plain code]
    C --> D[(SQLite memory)]
    D -->|before the next question| A
    D --- E[Dashboard]
    D --- F[MCP server for Claude Desktop]
```

1. Plugin hooks run inside Claude Code (`hooks/hooks.json`). After each answer, the Curator reads what was said next to the related memories and proposes changes (`memorymesh/curator.py`).
2. The checker validates every change before saving it: one current value per fact, and history is never overwritten (`MemoryDB.apply_op` in `memorymesh/db.py`).
3. Before your next question, the relevant facts and anything that depends on them go into Claude's context.
4. After an answer, a local check (no model call) compares it with memory. If it contradicts a remembered fact, Claude adds a one-line note asking which is right (`memorymesh/notes.py`, `memorymesh/conflicts.py`).

## Try it

You need Claude Code signed in, Python 3.11+ and [uv](https://docs.astral.sh/uv/). In Claude Code:

```text
/plugin install memorymesh --marketplace rasagyavatsal/MemoryMesh
```

To see the demo memory with deliberately conflicting facts, without touching your own memory:

```bash
uv tool install git+https://github.com/rasagyavatsal/MemoryMesh
memorymesh ui --demo
```

`memorymesh install` also connects Claude Desktop, and asks before changing anything. Your memory lives in `~/.memorymesh/memory.db`. Run `memorymesh --help` for the other commands (`sync`, `review`, `purge`).

## Results

One live run on 8 December 2026, with Claude Opus 5.5 as the Curator. Each scenario feeds in conflicting notes and then asks what is true now, what was true on a past date, or what was believed then.

| Test set | MemoryMesh | Keep latest only | Keep everything |
|---|---|---|---|
| 62 scenarios, 100 questions (`eval/scenarios.json`) | **89%** | 46% | 15% |
| 28 held-out scenarios, 66 questions (`eval/held_out.json`) | **92%** | 50% | 24% |

The held-out set was written by someone who had not seen the code. Raw results, every miss and the scripts are in [`submission/measurements`](submission/measurements). The older `eval/results.json` files come from an earlier rules engine and don't describe the current code.

## AI details

| | |
|---|---|
| Model | Claude Opus 5.5 (Anthropic), through the signed-in Claude Code CLI. No API key. |
| Approach | One agent with JSON output. No RAG pipeline, no fine-tuning. |
| Data | No outside datasets. The 90 test scenarios and the demo data were written for this project; all names are fictional. |
| Tokens per update | New fact 3,799 in / 246 out. Value change 3,953 / 287. Conflict 3,962 / 433. About $0.015 each. |
| Latency | Saving: 4–5 s, in the background after Claude answers. Reading: about 0.2 ms per fact and 4–30 ms per search, from 10,000 to 100,000 observations (`eval/scale_results.json`). |
| Hardware | No GPU. Measured on an Apple M1 laptop with 8 GB. |
| Search | SQLite full-text search. Optional local `all-MiniLM-L6-v2` embeddings (`MEMORYMESH_EMBEDDINGS=local`). No vector database. |

## How it covers SNH-AI-03

| The brief asks for | Where it is |
|---|---|
| Memory graph | Facts linked by supersedes, refines, contradicts, coexists and depends_on edges; drawn in the dashboard |
| Contradiction engine | The Curator plus the checker's rules; close calls become questions on the Disputes page |
| Temporal reasoning | World time and belief time on every version; `as_of` and `believed_at` |
| Provenance tracker | Source, origin, quote, confidence, session and reason on every version |
| Context-aware retrieval | Search scoped by project and context, returning the facts that depend on each match |
| Demo with conflicting information | `memorymesh ui --demo` and the demo video |

## Known limits

- Saving needs the Claude Code CLI signed in, and each update takes a few seconds and a model call.
- In the live run it missed 16 of 166 questions: 10 came back with no answer, 2 disagreements were settled that should have been asked about, 2 answers said "Ubuntu 24.04 LTS" where "Ubuntu 24.04" was expected, 1 value was wrong, and 1 fact was marked disputed instead of stale.
- The answer check can mistake an answer that only mentions an old value (for example "this used to be 3.10") for a claim that it is still true.

## Development

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run python eval/run_eval.py            # add --curator for the live Claude Curator
uv run python eval/bench_scale.py
```

Using it as a Python library:

```python
from memorymesh import Curator, MemoryDB, sync_all

db = MemoryDB("memory.db")
curator = Curator()
curator.curate(db, "Server A migrated to Python 3.12 on 2026-07-01.", project="infra")
print(db.current("server-a", "python_version", project="infra"))
print(db.as_of("server-a", "python_version", "2026-06-15", project="infra"))
sync_all(db, curator)
```

The MCP server (`memorymesh/mcp_server.py`) offers `search_memory`, `update_memory`, `inspect_memory`, `resolve_dispute`, `sync_sessions` and `purge_memory`. Testing in real Claude Code sessions inside Linux containers is described in [exploratory/README.md](exploratory/README.md).

## Submission files

Everything for the SNH submission is in [`submission/`](submission): the slides and their source (`slides.html`, `build_slides.py`), the captioned demo video with the scripts that record and assemble it (`record_terminal.py`, `render_terminal.py`, `record_demo.py`, `make_video.py`), the caption text with timings (`narration.md`), and the form answers (`form.md`).

## Third-party tools and AI use

At runtime MemoryMesh calls Claude Opus 5.5 (Anthropic) through the Claude Code CLI. Optional semantic search uses `all-MiniLM-L6-v2` through sentence-transformers. It also uses SQLite with FTS5, the Model Context Protocol Python SDK and Pydantic. The code was written with help from Claude Code.

## License

MIT. See [LICENSE](LICENSE).
