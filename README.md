# MemoryMesh

An agent-first, conflict-aware bitemporal long-term memory for Claude Code and other AI agents, built for SNH'26 (AI track, problem SNH-AI-03).

MemoryMesh gives your AI agent one personal SQLite memory graph across all projects without API keys or hosted servers. Every memory tracks world time (when a fact was true in reality) and belief time (when the agent learned or retired that version), so you can query what is true today, what was true on a past date, and what the agent believed before late news arrived:

```text
2026-06-01  terminal     server-a python_version = 3.10     -> added
2026-07-01  terminal     server-a python_version = 3.12     -> replaces 3.10 (kept as historical)
                         payments-app tests_pass = true     -> marked stale (depended on python_version)

2026-06-06  contract     shop-db primary_region = eu-west-1 -> added
2026-08-10  elena-email  shop-db primary_region = eu-central-1 (moved on 2026-08-01)

as_of 2026-08-05       -> eu-central-1  (what was true in reality)
believed_at 2026-08-05 -> eu-west-1     (what the agent knew before Elena's email arrived)
```

MemoryMesh also reads each answer against memory. When the answer disagrees with what memory holds, or proposes a change that other remembered facts depend on, the Stop hook hands Claude a short note and Claude adds a sentence or two in the chat under its answer, asking which value is right. It also tells you what memory saved from your last exchange, one answer later because saving runs in the background. Answers with nothing to report get no note. The answer stays as written, and memory changes only after you reply. See `memorymesh/notes.py` and `memorymesh/conflicts.py`.

## Running it

To install MemoryMesh as a plugin (requires [uv](https://docs.astral.sh/uv/) and Python 3.11+), run this inside Claude Code—or in Claude Desktop open **Customize → Plugins → Add** and add `rasagyavatsal/MemoryMesh`:

```text
/plugin install memorymesh --marketplace rasagyavatsal/MemoryMesh
```

To install the CLI or connect Claude Desktop alongside Claude Code, install with `uv` and run `memorymesh install`:

```bash
uv tool install git+https://github.com/rasagyavatsal/MemoryMesh
memorymesh install
```

`memorymesh install` detects Claude Code and Claude Desktop, previews changes, and asks before writing anything; pass `--dry-run`, `--no-auto-memory`, or `--uninstall` as needed (your database stays in `~/.memorymesh/memory.db`). On a headless server signed in only with `CLAUDE_CODE_OAUTH_TOKEN`, Claude Code does not forward that token to hooks, so run `memorymesh sync` periodically or sign in with `/login` inside `claude`.

To explore the interactive demo without touching your personal memory, run `memorymesh ui --demo` (or add `--export` for an offline HTML snapshot). Run `memorymesh --help` for the full CLI, and see `memorymesh/curator.py`, `memorymesh/db.py`, `memorymesh/hook.py`, `memorymesh/sync.py`, and `memorymesh/mcp_server.py` for how reconciliation, database invariants, hooks, session sync, and MCP tools work.

## Python API and development

```python
from memorymesh import Curator, MemoryDB, sync_all

db = MemoryDB("memory.db")
curator = Curator()
curator.curate(db, "Server A migrated to Python 3.12 on 2026-07-01.", project="infra")
print(db.current("server-a", "python_version", project="infra"))
print(db.as_of("server-a", "python_version", "2026-06-15", project="infra"))
sync_all(db, curator)
```

For development, install dev dependencies with `uv sync`, then run `pytest -q`, `ruff check .`, `python demo/load_demo.py`, `python eval/run_eval.py` (add `--curator` for the live Claude Curator), and `python eval/bench_scale.py`. Set `MEMORYMESH_EMBEDDINGS=local` with `sentence-transformers` installed to add local semantic recall (`memorymesh/embeddings.py`). Real-environment testing in Linux containers, exploratory runs and the fixed e2e suite inside them, is documented in [exploratory/README.md](exploratory/README.md).

## How it meets SNH-AI-03

The brief asks memory to decide whether new information replaces, modifies, coexists with or is rejected by what it already holds. MemoryMesh splits that job in two. A Claude-based Curator agent reads each note, chat turn or session against related memories and proposes graph operations: add, reinforce, modify, replace, correct, coexist, reject, dispute, retract or historical (`memorymesh/curator.py`). The database then checks every operation before applying it, keeping one current value per slot and never overwriting history (`MemoryDB.apply_op` in `memorymesh/db.py`).

Each expected output maps to something you can open. The memory graph links facts with supersedes, refines, contradicts, coexists and depends_on edges, and the dashboard draws them. The contradiction engine is the Curator plus those database rules: close calls between equally trusted sources become a question on the Disputes page instead of a guess. Temporal reasoning comes from keeping world time and belief time for every version, so `as_of` and `believed_at` can answer for any past date. Provenance (source, origin, quote, confidence, session and reason) is stored on every version. Retrieval is scoped by project and context and brings in the facts that depend on each match. `memorymesh ui --demo` loads the deliberately conflicting demo.

## Results

In a live run on 8 December 2026, with Claude Opus 5.5 as the Curator, MemoryMesh answered 89 of 100 queries over the 62 conflict scenarios in `eval/scenarios.json`. Latest-write-wins scored 46 and append-only memory 15. On the 28-scenario held-out set, written by someone who had not seen the code, it answered 61 of 66 (92%), against 50% and 24% for the two baselines. One curator call took 3.9 to 5.4 seconds and about 4,000 input and 250 to 430 output tokens. The raw results, every miss and the scripts that produced them are in `submission/measurements`. The older `eval/results.json` files come from the rules engine that the agent-first refactor replaced, so they do not describe the current code. Memory queries need no model: at 100,000 observations, asking what is true now takes about 0.24 ms (`eval/scale_results.json`).

## Submission materials

The slide deck is `submission/MemoryMesh-SNH26.pdf`, built from `submission/slides.html` by `submission/build_slides.py`. The demo video, `submission/MemoryMesh-demo.mp4`, has captions in a strip under the picture; `submission/narration.md` lists the same lines with their times. Its first part is a real Claude Code session with the plugin on an empty memory, recorded by `submission/record_terminal.py` into `submission/claude-code-session.cast` and drawn by `submission/render_terminal.py`. Its second part is the dashboard on demo data, recorded by `submission/record_demo.py` with one live Curator call, and `submission/make_video.py` joins the parts and adds the captions. Answers for the submission form are in `submission/form.md`.

## Third-party tools and AI use

At runtime MemoryMesh calls Claude Opus 5.5 (Anthropic) through the signed-in Claude Code CLI to curate notes, chat turns and session transcripts into memory. It needs no API key. Optional local semantic recall uses the `all-MiniLM-L6-v2` model through sentence-transformers. Storage is SQLite with FTS5; the MCP server uses the Model Context Protocol SDK, and models use Pydantic. The code was written with help from Claude Code. The demo data and eval scenarios were written for this project, every name in them is fictional, and no outside datasets are used.

## License

MIT. See [LICENSE](LICENSE).
