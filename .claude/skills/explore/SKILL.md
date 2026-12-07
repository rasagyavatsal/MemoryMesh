---
name: explore
description: Run an exploratory test of MemoryMesh on the Pavilion test server. The fixed e2e suite runs inside the run, and Sonnet agents drive real Claude Code sessions with the plugin installed and try to break it. Use when the user asks for an exploratory, overnight, agentic or deeper test run, or to "go test MemoryMesh freely".
---

# Exploratory runs

Exploratory testing is the umbrella for all real-environment testing of MemoryMesh
(`exploratory/`). A run walks whole user flows with no script, changes course as it goes, and
watches Claude's replies, MemoryMesh's hooks and the SQLite database together. The fixed e2e suite
(`exploratory/e2e/`) runs inside each run as its regression check. Bugs a run confirms become new
tests in that suite.

The rules that matter are enforced by `exploratory/run.sh`. Don't try to get around them:
- Everything runs on Pavilion, never on this Mac. Your own memory database is never touched.
- A run has a hard time limit (1 to 12 hours). Its containers are removed at the deadline even if this session dies.
- Every command and its output is logged in the run folder, with the sign-in token blanked out.
- A finding counts only when `verify` reproduces it in a fresh container. An agent saying "found a bug" is not a finding.
- A run has at most 3 containers at once, counting boxes, `verify` and `suite` (Pavilion has 8 cores and 13 GB).

Never print or look for the sign-in token. Don't push, file GitHub issues or change code during a
run. Report findings to the user and wait for their OK.

## Commands

Call these from the repo on the Mac through `exploratory/remote.sh`, which forwards them over SSH
(standard input included). `RUN` is the id that `start` prints, such as `explore-20261207-230000`.

```bash
exploratory/remote.sh start 8                     # open a run for the committed HEAD, for 8 hours
exploratory/remote.sh suite RUN code              # the fixed e2e suite on the run's commit (code, desktop or all)
exploratory/remote.sh box RUN disputes            # new container with MemoryMesh installed and warmed up
exploratory/remote.sh exec RUN disputes box.py ask "..."   # one command in that box
exploratory/remote.sh exec RUN disputes - < script.sh      # a bash script in that box
exploratory/remote.sh finding RUN some-id < repro.sh       # save (or replace) a finding
exploratory/remote.sh verify RUN some-id 3        # run it 3 times in fresh containers
exploratory/remote.sh list RUN                    # time left, containers, suite results, findings
exploratory/remote.sh stop RUN                    # remove every container, write report.md
exploratory/remote.sh report RUN                  # rewrite report.md
```

`start` needs a clean, committed checkout and the `memorymesh-e2e-code` image
(`exploratory/remote.sh build code`). The suite's Desktop part also needs the signed-in Desktop
profile described in `exploratory/README.md`.

Inside a box, `box.py` (`exploratory/box.py`) is on the PATH. It works on one installed environment
with its own Claude Code config, MemoryMesh home and git projects. `box.py --help` lists its
commands. The main ones:
- `box.py ask "prompt" [--project name] [--continue | --resume id]` runs one real `claude -p` session on Haiku and prints the tools used, hook output and reply.
- `box.py facts [--all]` and `box.py sql "SELECT ..."` read the memory database.
- `box.py mm ...` runs the MemoryMesh CLI with the plugin's own interpreter.
- `box.py run -- cmd ...` runs any command with the box's HOME and config (for example `claude plugin ...`).

A box can also run single fixed tests as a starting point for exploring around them:
`cd /src/exploratory/e2e && python -m pytest -c pytest.ini test_memory.py -k correction`.

## Finding scripts

A finding is a bash script that `verify` runs in a brand-new box after `box.py setup`. Its first
lines must be `# Title: ...`, `# Expected: ...` and `# Actual: ...`. It exits **1 when the bug
shows**, 0 when MemoryMesh behaves correctly, and any other code when the script itself fails, for
example 2 when a setup step breaks. Keep it short and self-contained. Check the database or exit
codes rather than the exact wording of Claude's reply, because replies vary from run to run.

## Running one

1. **Pick areas.** Read `git log` since the last run (`ls ~/memorymesh-e2e/runs` on Pavilion) and favour what changed. Fill the rest from: corrections and disputes, refinement and units, facts across projects and the global scope, hooks and the answer note, the background curator and sync, install, upgrade and uninstall, and odd input (long, non-English, secrets, contradictory).
2. **Open the run.** Commit first, then `start`. Use the hours the user gave, or 8 for an overnight run and 2 for a deeper check.
3. **Run the fixed suite first.** Start `suite RUN all` in the background (`code` when no Desktop profile exists). It takes a large container, so start at most one box while it runs. Every failing suite test is a regression to report, and its area is a good place to explore.
4. **Start testers.** For each area, create a box and start a background Agent with `model: "sonnet"` and the brief below. Run at most 2 boxes at once, so `verify` has room. Use `model: "haiku"` for cheap, repetitive sweeps over many inputs.
5. **Verify everything reported.** When a tester reports a finding, run `verify RUN id 3` yourself. Read its `attempt-*/output.log` before you believe the verdict. Treat `flaky` as real but uncertain. Drop `not-reproduced`. Fix or drop `broken`. When a tester finishes and time is left, start another area in a new box.
6. **Close the run.** Run `stop RUN` before the deadline, then send the user `report.md` with a sentence of your own per suite failure and confirmed finding: what's wrong, the likely cause in the code, and a proposed fix. Offer to turn confirmed findings into suite tests and fixes. Don't do either until the user says yes.

## Tester brief

Fill in the brackets and give each tester its own box:

> You are testing MemoryMesh, a memory plugin for Claude Code, on a remote Linux sandbox. Work from
> the MemoryMesh repo root on this Mac and run commands only through
> `exploratory/remote.sh exec [RUN] [BOX] ...` (one command) or `... exec [RUN] [BOX] - <<'EOF'`
> (a bash script). Your box has MemoryMesh installed in Claude Code. `box.py ask` runs a real
> session as a user would, and `box.py facts`/`sql` show what memory actually stored. Run
> `box.py --help` first. Your area is [AREA]. Act like a real developer using Claude Code on
> projects, then push on edge cases until you find behaviour that is wrong: a wrong fact stored,
> a correction ignored, a missing or false dispute, a crash, a hang, a misleading answer note.
> Read the code in `memorymesh/` and the fixed tests in `exploratory/e2e/` to aim your attempts.
> When you believe you found a bug, write a finding script (header lines `# Title:`,
> `# Expected:`, `# Actual:`; exit 1 when the bug shows, 0 when correct, 2 when setup fails) and
> save it with `exploratory/remote.sh finding [RUN] [short-id] <<'EOF'`. Do not run verify. Never
> print environment variables or look for tokens. Don't edit files in the repo. Stop after [N]
> minutes or [M] findings. Finish with a short list of finding ids, plus anything odd you
> couldn't pin down.
