# MemoryMesh

An agent-first, conflict-aware bitemporal long-term memory for Claude Code and other AI agents, built for SNH'26 (AI track, problem 03SNH-AI-03).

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

## License

MIT. See [LICENSE](LICENSE).
