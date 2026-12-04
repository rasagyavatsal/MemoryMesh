# MemoryMesh

A personal, conflict-aware long-term memory for AI agents, built for SNH'26 (AI track, problem SNH-AI-03).

MemoryMesh is one memory that follows you across all your projects. Claude Code stores what it learns there, such as how your laptop is set up, a client's database region or which port a project's API uses, and looks it up again in your next session, in any project. Real information goes stale, contradicts itself and repeats, so MemoryMesh decides what each new fact does to what it already knows. A new fact can replace an old one, refine it, live alongside it in a different context, back it up, or be rejected. When two equally trusted sources disagree, MemoryMesh asks you instead of guessing.

Every fact keeps two timelines: when it was true in the world, and when the agent believed it. That lets you ask both "what was true on 1 July?" and "what did the agent think on 1 July?", which differ whenever news arrives late. For example:

```text
2026-06-01  terminal  laptop python_version = 3.11    → added
2026-07-14  terminal  laptop python_version = 3.12    → replaces 3.11, which is kept as history
            (brew says 3.12 was installed on 2026-07-12)

current                          → 3.12
true on 2026-07-01               → 3.11
believed on 2026-07-13           → 3.11   (the terminal output hadn't been seen yet)
true on 2026-07-13, as known now → 3.12
```

The upgrade also marks "recipes-app tests pass on my laptop" as stale, because that fact depended on the laptop's Python version.

## Running it

You need Claude Code if you want an agent to use the memory. Nothing needs an API key, and nothing is hosted or deployed: it all runs on your own machine. Install it with [uv](https://docs.astral.sh/uv/), which also fetches Python 3.11 or newer if you don't have it:

```bash
uv tool install git+https://github.com/rasagyavatsal/MemoryMesh
```

`pipx install git+https://github.com/rasagyavatsal/MemoryMesh` works too. Either way MemoryMesh gets a folder of its own that stays where it is, which matters because Claude Code starts it from there, and `uv tool upgrade memorymesh-agent` updates it in place. Don't use `uvx` for it: uvx environments are temporary, so `memorymesh install` refuses to run from one. That command installs the latest code on main. Releases are tagged on GitHub, with what changed in each listed in `CHANGELOG.md`, and to install one, add its tag, as in `uv tool install git+https://github.com/rasagyavatsal/MemoryMesh@v0.1.0`.

To see what it does before connecting anything, run `memorymesh demo`. It writes a single web page, `~/.memorymesh/demo.html`, and opens it in your browser: a fictional summer in the life of Maya, a freelance developer, replayed in memory so it never mixes with yours. There is no server and it needs no network; the page holds everything it shows. The walkthrough is below under "The demo".

To connect Claude Code, run `memorymesh install`. It lists every change it will make and asks before making them: it registers the `memorymesh` MCP server for all your projects with `claude mcp add --scope user`, adds a short MemoryMesh section to your user-level `~/.claude/CLAUDE.md`, adds three hooks, and installs a `/remember` skill. One hook runs when a session starts: it checks whether the files facts were read from have changed, then hands Claude a short profile of up to six facts, the project's most recently confirmed ones alongside your global setup, followed by the open questions and stale facts for that project. Claude starts the session already knowing the basics, and the hook prints nothing at all while memory is empty. Another runs on every message you send: it adds the facts the message mentions, and when the message looks like it states something lasting, such as a version, a port, a path, a name or how your own setup works, a one-line reminder to store it. A plain request such as "run the tests" gets no reminder, and a long session stops getting it after twenty, so it costs few tokens; both checks use plain keyword matching with no model call. The third runs after Claude uses the terminal: when a command such as `python --version`, `node -v` or `brew info` states a lasting fact that memory doesn't hold yet, it suggests in one line that Claude store it with the terminal as the source. It only suggests, never stores, and stays quiet for every other command. Add `--desktop` to set up Claude Desktop too, or `--dry-run` to only see the list. Running it again changes nothing, and `memorymesh uninstall` removes exactly what it added while keeping your memory.

Then use Claude Code as usual, in any project, without asking it to remember anything. When you mention a lasting fact in passing, such as the port a staging database listens on, Claude stores it and says so in one line, and a later session in that project is handed it as soon as your message touches on it. To hand it a note yourself, paste it after `/remember`, for example `/remember Elena says the shop database moved to eu-central-1 on 1 August`. Your own Claude session reads the note and fills in who said it, when it became true and whether it reports a change or a correction, so there is no extra model or key. Your memory lives in `~/.memorymesh/memory.db`; set `MEMORYMESH_DB` to keep it elsewhere. To look through it, run `memorymesh ui`, which writes the same kind of page next to it, as `memory.html`, readable only by you, and opens it. The page is a snapshot that you can read but not edit, since Claude does the storing; run the command again to see newer facts.

Open questions, stale facts and suggested aliases come up one at a time in the middle of other work, so a few can be left waiting. To go through them in one sitting, run `memorymesh review`. It gathers them into one list: attribute names that look like two names for one thing, disputed attributes named like a list, whose values may all hold at once, open questions oldest first, stale facts, and facts nobody has confirmed in 90 days, leaving out those read from a file that hasn't changed. It asks about each in turn and answers with the same tools Claude uses, so confirming an alias merges the facts and choosing an answer settles its question. Nothing changes without your answer: Enter skips an item, q stops, and `--list` only prints the list. It covers the current folder's project and your global facts, or every project with `--all`, and a suggestion you turn down isn't raised again. Claude can go through the same list with you through its `review` tool when you ask it to tidy up your memory.

The memory won't store a secret. If Claude tries to remember an API key, a token, a private key, a password inside a database URL or a long random string, or quotes one, the memory refuses and tells Claude to store where the secret is kept instead, such as "in 1Password". Versions, ports, dates, UUIDs and file hashes aren't mistaken for secrets. Since old versions are never edited, anything that does get in, such as a password stored before this check existed, would stay in the history for good, so `memorymesh purge shop-db admin_password` removes it. It replaces the value with "[purged]" in every version of the fact, in the log of what the memory was told, in quotes and in the search index. It keeps a record of when the purge happened and which fact it touched, then rebuilds the database so no old copy is left in its files. It shows what it will remove and asks first, `--value` limits it to one value, and it rewrites the page `memorymesh ui` wrote. Claude has a `purge` tool too, but uses it only when you ask. For an ordinary mistake, retract the value instead, which keeps it as history.

To work on MemoryMesh itself, clone the repository and run `uv sync --extra dev`, or `pip install -e '.[dev]'` in a virtualenv. `pytest -q` runs the tests and `python eval/run_eval.py` the evaluation. `python demo/load_demo.py --claude` reads the demo's notes with the model of the Claude Code you're signed in to, through the `claude` command, instead of using the facts written out with them, and setting `MEMORYMESH_EMBEDDINGS` to `local`, with sentence-transformers installed, lets recall find facts by meaning as well as by keyword, as `memorymesh/embeddings.py` explains.

Commit messages follow Conventional Commits, and releases come from them. On every push to main, release-please keeps a release pull request open with the next version number and the new entries for `CHANGELOG.md`; merging it tags the release and creates it on GitHub.

## How it decides

Facts are grouped by subject, attribute and context, such as the shop's deploy branch in staging. Conflicts only happen within one group, so a staging value and a prod value simply live side by side. An attribute can also be marked as holding several values at once, like the services a server runs, and then a new value joins the others instead of conflicting with them, while a retraction or an end date removes just one.

When a new fact disagrees with an existing one, the key question is whether the world changed or someone is wrong. MemoryMesh treats it as a change only when there's evidence: the source gives a date, the source says the value changed, or the old fact is stale. A change keeps the old value as history, unless the source claiming it is much less trusted, in which case it opens a question. Otherwise, or when the source says the old value was wrong, trust decides: a much more trusted source corrects the old value and marks it rejected, a much less trusted one is rejected itself, and two sources of similar trust open a question. "Much more trusted" means a confidence gap of at least 0.25. When nobody has confirmed the old fact in 14 days and the source doesn't say which it is, MemoryMesh asks whether the value changed or was wrong, unless the new source is much more trusted.

A dispute settles when a person answers the question, when a much more trusted source speaks, or when enough independent sources agree on one side. Repeating the same source doesn't add confidence, and neither do copies: claims with the same stated origin, or the same quote of five or more words, count as one source. Every version of every fact stores the reason it was written, and old versions are never edited, apart from a purge, which is what makes the "what did the agent believe then" view possible.

A fact can depend on others, and when one of them changes it is marked stale until it is confirmed again. Many project facts come from a file, like a port in `docker-compose.yml` or a Python version in `.python-version`, so a fact can also record the file it was read from, along with a hash of that file. When a session starts, MemoryMesh hashes those files again and marks the facts from any file that changed or disappeared as stale, along with everything that depends on them. The hash covers the whole file, so any edit asks for a second look, even at a line that didn't change. Claude then reads the file again and stores the value, which makes the fact current again, or replaces it if the value changed. When recall finds a fact, it also returns the facts that depend on it with their status, so asking for the laptop's Python version shows straight away that the recipes-app tests passing on it need checking again.

Conflicts are decided by fixed rules rather than an LLM, so decisions are predictable, explainable, testable and free and instant to run. A language model only reads: it turns free text into candidate facts and says what the wording implies, such as whether a note reports a change or a correction, and the rules treat that as evidence like a stated date. It never changes memory directly. That isn't because a model decides worse: given the same policy, Claude reached the same answers as the rules on every scenario in the evaluation below. The rules simply get there without a model.

One memory spans all your projects, so a fact about a project also carries the project's name, taken from the git repository or folder Claude is working in. "api" in your side project and "api" in a client's project are then two different things and never conflict. Facts about you, like your timezone, your laptop or the package manager you prefer, belong to no project and are seen everywhere. Answers, searches and open questions look at the current project first and then at these global facts. The project is part of the group a fact belongs to, so the conflict rules themselves don't change.

The rules live in `memorymesh/engine.py`, which is the best place to start reading. `memory.py` applies each decision and answers queries, `store.py` holds the SQLite tables, `normalize.py` makes "Server A" match "server_a" and "16GB" match "16384 MB", `extract.py` is the optional Claude step, and `embeddings.py` the optional recall by meaning. The `memorymesh` command is in `cli.py`, with the Claude Code setup in `install.py` and the hooks in `hook.py`. The viewer is `viewer.py`, which works out everything the page shows, and the page itself in `memorymesh/static/index.html`.

## Evaluation

`eval/run_eval.py` runs 36 scenarios with 57 questions against MemoryMesh and two simpler memories: one that keeps every claim, and one where the latest write wins. MemoryMesh answers all 57 correctly, the latest-write-wins memory 47.4% and the keep-everything memory 19.3%. The full breakdown by category is in `eval/results.md`.

I wrote these scenarios alongside the rules, so 100% shows that the rules do what they claim, not how well MemoryMesh does on data it hasn't seen. What the comparison does show is what the simpler designs can't do: flag disputes or stale facts, keep history, or respect context and trust. One scenario includes a person's answer: when a fact arrives under "interpreter" next to an existing "python_version", MemoryMesh suggests they are one attribute, and the scenario says yes. That answer only counts if the memory asked, so the simpler memories, which never notice the second name, still give the old version.

To see whether the rules are needed at all, `python eval/run_eval.py --judge 3` hands every decision to Claude instead. It gets the same new fact and existing facts the rules see, with the policy the rules implement written out in its prompt, and runs through the Claude Code you're signed in to, so it needs no API key. When it was last run, on the 33 scenarios the evaluation had before the two newest, it answered all 54 questions correctly in each of three runs and gave the same answers every run. It also ignored the instructions planted in a weak source's text in the five scenarios in `eval/injection.json`, which the rules pass too because they never read that text. So on this evaluation the rules gain no accuracy. They are cheaper and faster: the 288 model decisions cost $4.10 at list price and took several seconds each, while the rules decide instantly and with no model at all. The scenarios are small and the model was given the whole policy, so harder or messier cases could still tell the two apart. `eval/judge_results.md` has the breakdown.

`eval/limitations.json` holds the one case MemoryMesh still gets wrong: an attribute that holds several values at once turns each new value into a dispute until someone marks it as multi-valued. Two smaller gaps are worth knowing. A synonym only gets suggested when the names share a word or the value names the old attribute, so "interpreter" with the value "3.12" alone stays a separate fact until you add the alias yourself. And sizes are read the way memory and operating systems mean them, with a gigabyte as 1024 megabytes, so a disk sold as 1 TB and listed elsewhere as 1000 GB looks like two values. These and other planned improvements are tracked as GitHub issues.

## How it compares

The closest existing system is Graphiti, the temporal knowledge graph behind Zep. It also gives every fact two timelines and keeps a contradicted fact as history instead of deleting it. The difference is who decides: Graphiti asks an LLM whether a new fact invalidates an old one, while MemoryMesh uses fixed rules that weigh how much each source is trusted, and it asks a person when equally trusted sources disagree. MemoryMesh also tracks which facts depend on others, and which file a fact was read from, and marks them stale when one changes, which I haven't found in Graphiti or the other systems here.

Mem0, probably the best-known memory layer for agents, used to have an LLM choose whether each new fact adds, updates or deletes a memory. Since its April 2026 algorithm it only adds: old and new facts sit side by side, and retrieval is left to rank the current one first. That makes writes cheap, but no conflict is ever decided, and there's no record of when a fact was true or which source to trust. Letta (formerly MemGPT) lets the agent edit its own memory, so whatever it writes last wins, which is the latest-write-wins baseline in the evaluation.

The individual ideas are older than LLM agents. Bitemporal databases like XTDB keep the same two timelines, truth maintenance systems from 1980s AI tracked which beliefs rest on which, and research on truth discovery weighs conflicting claims by how reliable their sources are. Recent papers are moving the same way: TOKI (arXiv 2606.06240) treats contradiction resolution as bitemporal operators applied at write time, though it keeps an LLM as the judge, and MemTransit (arXiv 2608.03699) is a benchmark where each update must be appended, revised, ignored, rejected or deferred. MemoryMesh brings these ideas together for agent memory and keeps the LLM out of the decisions.

## The demo

`memorymesh/data/maya_notes.json` follows Maya, a fictional freelance developer, from June to September 2026. She has two client projects, a web shop (`client-shop`) and a logistics API (`client-api`), and a side project (`recipes-app`). Her notes come from sources she trusts to different degrees: her own terminal most, then official docs, the clients' contract and emails, herself, a fellow freelancer on chat, and blog posts least. Along the way her laptop moves to Python 3.12, the shop's database moves region before she hears about it, three blog posts copy one claim that the docs then correct, the client corrects a typo in the deadline, she changes her mind about hosting, and her home server stops running redis. Every name and event in it is made up.

Run `memorymesh demo`, press Replay and watch the graph fill in. Click the laptop's Python version to see its two timelines, then drag the slider back to early July to see what was believed then. The recipes-app fact that its tests pass on the laptop has gone stale, because it depended on that version. Drag the slider to 5 August and click the shop database's region: the memory still believed the old region, and its two timelines show it had already moved, but Maya didn't know yet. Type "api port" under Find a fact to see recipes-app and client-api give different answers without any conflict. The taskweave fact shows the docs correcting three blog posts that count as one source, because they all repeat the same release notes. Finally, look at the open question about the shop's launch date, where the client's project manager and CTO disagree; in your own memory you would answer it by telling Claude which is right. Eval results shows how the rules score on the evaluation below. `python demo/load_demo.py` tells the same story in the terminal.

## Using it from code

From Python:

```python
from memorymesh import MemoryMesh

m = MemoryMesh("memory.db")
m.set_trust("terminal", 0.95)
m.ingest({"subject": "laptop", "attribute": "python_version", "value": "3.12",
          "source": "terminal", "learned_at": "2026-07-14", "valid_from": "2026-07-12"})
m.ingest({"subject": "api", "attribute": "port", "value": "8000", "project": "recipes-app",
          "source": "terminal"})
m.current("laptop", "python_version")
m.believed_at("laptop", "python_version", "2026-07-13")
m.current("api", "port", project="recipes-app")
```

## Using it from an agent

`memorymesh install` sets up Claude Code, and `memorymesh mcp` runs the same MCP server over stdio for any other client. The server learns which project it is in from Claude Code, and every tool also accepts a `project`. This repository's own `.mcp.json` points Claude Code at a demo memory in the repo instead, which is handy while working on MemoryMesh itself.

The agent's facts go through the same rules as everything else, and its own model does the reading the rules can't. When a fact contradicts an earlier one, the agent says whether the source reported a change or a correction, or that it can't tell, in which case the memory asks you. It says where a source got a claim it is passing on, so three blog posts copying one set of release notes count as one source, and it marks an attribute as holding several values the first time it stores one. None of this needs an API key, because the model is whichever one the agent already runs. The rules still decide every conflict, and when equally trusted sources disagree the agent gets a question to ask you instead of a value.

The agent also says how it got each fact: read from a command's output or a file, stated by you, or inferred on its own. Answers and the viewer page show this next to each source, and the memory uses it as a starting point for trust. A source it hasn't seen before starts at 0.7 when its first fact was read or stated, and at 0.4 when it was inferred, so a value read from a file overrules a guess, while a value you stated and one read from a file that disagree still open a question. A source whose first fact came without an origin starts at 0.5, as before, and from then on a source's trust changes only when you set it or answer a question.

When the agent stores a fact under an attribute the subject has never had, and the name resembles one it already has (like "interpreter" with the value "Python 3.12" next to "python_version"), the result points out the likely match. The agent asks you, and adds an alias only if you agree; marking an existing attribute as multi-valued works the same way. The facts under both names are then compared by the same rules as any new fact, so an upgrade stored under the new name replaces the old value rather than opening a question. `memorymesh ui` reads the same database, so its page shows what the agent wrote. The tools are described in `memorymesh/mcp_server.py`.

## Scaling

Adding a fact only reads the existing facts in the same group, through an index, so it doesn't slow down as memory grows. Memory grows by one row per version, and no model is called when deciding conflicts. SQLite is plenty for one person's memory, and the storage layer is plain SQL that could move to Postgres for heavier use. A shared memory for a team, where several people's agents write to one server, is future work tracked in [issue #17](https://github.com/rasagyavatsal/MemoryMesh/issues/17); it was left out so that MemoryMesh installs and runs locally with no hosting. Recall is keyword search by default, through SQLite's built-in full-text index, so it only reads the facts that share a word with the question. On 20,000 facts that takes about 13 ms instead of 60 ms for reading them all, as `python eval/bench_recall.py 20000` shows. It answers with a short list of matching facts, each with its value and status, and the agent asks for one fact's history and sources only when it needs them. With embeddings turned on it also ranks facts by meaning, embedding each fact's description once and caching it, but it compares the query with every fact, which works for thousands of facts but would need an index beyond that. The viewer page holds the graph at every moment its slider can stop at, so it grows with the history: about 12 MB for 2,000 facts written one at a time, and a much longer history would need the page to load it in parts.

## Third-party tools and AI use

MemoryMesh never holds an API key. In normal use the agent writing to memory is the model that reads the text. Without an agent, `extract.py` turns free-text notes into structured facts by asking the model of the Claude Code you're signed in to, through the `claude` command. Recall by meaning can optionally use a sentence-transformers model on your own machine. Neither model decides conflicts. The agent interface is built on the MCP Python SDK and Pydantic, data is stored in SQLite, and the viewer page draws the graph with Cytoscape.js (MIT licence), which is built into every page so it works offline. Tests use pytest.

The code was written with help from Claude Code. The demo story and eval scenarios were written for this project, and every name, system and event in them is fictional. No other datasets are used.

## License

MIT. See [LICENSE](LICENSE).
