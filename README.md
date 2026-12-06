# MemoryMesh

An agent-first, conflict-aware bitemporal long-term memory for Claude Code and other AI agents, built for SNH'26 (AI track, problem 03SNH-AI-03).

MemoryMesh gives your AI agent one personal memory graph that follows you across all your projects without API keys or hosted servers. It automatically reads your past Claude Code sessions in `~/.claude/`, checks for updates after every reply in the background, and surfaces relevant facts before Claude even starts answering. Because real-world facts change, contradict each other, and depend on other facts, MemoryMesh never blindly appends text or overwrites history. Instead, a lightweight Curator agent reconciles each new claim against what you already know, deciding whether to add, reinforce, refine, coexist, replace, correct, reject, retract, or ask you to settle a dispute.

Every memory keeps two timelines: world time (when a fact was true in reality) and belief time (when the agent learned or superseded that version). That lets you ask what is true today, what was true on a past date using everything known now, and what the agent believed at a past moment before late news arrived. For example:

```text
2026-06-01  terminal     server-a python_version = 3.10     -> added
2026-07-01  terminal     server-a python_version = 3.12     -> replaces 3.10 (kept as historical)
                         payments-app tests_pass = true     -> marked stale (depended on python_version)

2026-06-06  contract     shop-db primary_region = eu-west-1 -> added
2026-08-10  elena-email  shop-db primary_region = eu-central-1 (moved on 2026-08-01)

as_of 2026-08-05       -> eu-central-1  (what was true in reality)
believed_at 2026-08-05 -> eu-west-1     (what the agent knew before Elena's email arrived)
```

## Running it

To install MemoryMesh directly in-app as a plugin (requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer), run this inside Claude Code—or in the Claude Desktop app open **Customize → Plugins → Add** and add `rasagyavatsal/MemoryMesh`:

```text
/plugin install memorymesh --marketplace rasagyavatsal/MemoryMesh
```

To install the CLI too—or to connect Claude Desktop alongside Claude Code—install permanently with `uv` and run `memorymesh install`:

```bash
uv tool install git+https://github.com/rasagyavatsal/MemoryMesh
memorymesh install
```

`memorymesh install` auto-detects Claude Code and Claude Desktop on your machine, previews every change, and asks before configuring them. For Claude Code it registers the `memorymesh` MCP server, adds a short section to `~/.claude/CLAUDE.md`, installs the `/remember` skill, and wires four hooks in `~/.claude/settings.json`; for Claude Desktop it connects the same shared `~/.memorymesh/memory.db` graph with proactive instructions, a startup briefing resource, and a `remember` prompt. Add `--dry-run` to preview without changing anything, or `--uninstall` to cleanly remove everything it added while keeping your database in `~/.memorymesh/memory.db`.

Claude Code has its own auto-memory (MEMORY.md files), which can keep the same facts in a second place. `memorymesh install` offers to turn it off; add `--no-auto-memory` to do that without asking, and `--uninstall` offers to turn it back on. On a headless server signed in only with `CLAUDE_CODE_OAUTH_TOKEN`, Claude Code doesn't pass that token to hooks, so facts aren't saved after each reply. Nothing is lost: run `memorymesh sync` now and then, or sign in with `/login` inside `claude` so saving happens automatically.

To try the interactive SNH'26 demo without touching your personal memory, run `memorymesh ui --demo`. It opens a live local web dashboard where you can explore the memory graph, scrub the timeline replay slider, run `Current`, `As-Of`, and `Believed-At` time-travel queries, ingest new claims live, resolve open disputes with one click, and browse synced Claude sessions. Add `--export` to write a standalone offline HTML snapshot instead (for either your personal memory or `--demo`).

## How it works automatically

At the start of each Claude Code session, the `SessionStart` hook checks watched source files for edits, kicks off a background catch-up sync of any unsynced transcripts in `~/.claude/projects/`, and hands Claude a short briefing of active project facts, global preferences, recent session continuity, stale facts, and open disputes. On every message you send, the `UserPromptSubmit` hook searches memory (using SQLite FTS5 and optional local embeddings) and injects matching facts, their dependents, and any stale or disputed warnings directly into Claude's context before it responds.

After every Claude reply, the `Stop` hook reads only the newest turn since the session's saved byte offset, skips trivial chitchat in a few milliseconds, and spawns a detached background worker so Claude never lags. That worker runs the Curator agent through your signed-in `claude` CLI to extract any lasting facts, reconcile conflicts against existing memories, and advance the session checkpoint. A `PostToolUse` hook also spots version and configuration outputs from Bash commands and immediately marks watched memories stale when you edit their source files. You can also run `memorymesh sync` anytime to incrementally extract all historical sessions in `~/.claude/` oldest-first without ever reprocessing already-synced bytes; see `memorymesh/sync.py` and `memorymesh/hook.py` for details.

## How conflicts and safety are handled

Instead of maintaining dozens of brittle syntactic rules for synonyms, unit conversions, multi-valued lists, or refinements, MemoryMesh splits the work cleanly between the agent and the database. The Curator agent in `memorymesh/curator.py` applies five plain-English principles against relevant existing memories, naturally recognizing that `16GB` matches `16384 MB`, `AWS Frankfurt` matches `eu-central-1`, `3.12.4` refines `3.12`, and `server-a` can run both `nginx` and `redis`.

The SQLite graph store in `memorymesh/db.py` enforces four hard invariants in code regardless of what any model proposes. History is strictly append-only so old versions are retired rather than overwritten. Secrets such as API keys, tokens, private keys, URL passwords, and high-entropy keys are refused before storage by `memorymesh/sensitive.py` (and `memorymesh purge <subject> <attribute>` permanently scrubs and vacuums a value if needed). Dependency edges (`depends_on`) and watched file hashes (`from_file`) cascade `stale` automatically in SQL. Finally, weak sources cannot silently overwrite high-trust active memories or close open disputes, protecting memory against prompt injection.

Pending disputes, stale facts, and facts unconfirmed for over 90 days can be settled from the live web dashboard (`memorymesh ui`), through Claude's `resolve_dispute` MCP tool (`memorymesh/mcp_server.py`), or interactively in the terminal with `memorymesh review`.

## Using it from Python and running evaluations

```python
from memorymesh import Curator, MemoryDB, sync_all

db = MemoryDB("memory.db")
curator = Curator()
curator.curate(db, "Server A migrated to Python 3.12 on 2026-07-01.", project="infra")
print(db.current("server-a", "python_version", project="infra"))
print(db.as_of("server-a", "python_version", "2026-06-15", project="infra"))
sync_all(db, curator)
```

For development, clone the repository and install dev dependencies (`uv sync`), then run `pytest -q`, `ruff check .`, `python demo/load_demo.py`, `python eval/run_eval.py` (add `--curator` to score the live Claude Curator against naive baselines), and `python eval/bench_scale.py`. Setting `MEMORYMESH_EMBEDDINGS=local` with `sentence-transformers` installed adds local semantic recall fused with FTS5 keyword search (`memorymesh/embeddings.py`).

Tests that install MemoryMesh into real Claude Code and Claude Desktop on a Linux test server are described in [e2e/README.md](e2e/README.md).

## License

MIT. See [LICENSE](LICENSE).
