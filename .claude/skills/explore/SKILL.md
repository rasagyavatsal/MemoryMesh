---
name: explore
description: Run an exploratory end-to-end test of MemoryMesh on the Pavilion test server, where Sonnet agents drive real Claude Code sessions with the plugin installed and try to break it. Use when the user asks for an exploratory, overnight, agentic or deeper test run, or to "go test MemoryMesh freely".
---

# Exploratory e2e runs

Exploratory runs sit next to the fixed e2e suite (`e2e/suite/`). The suite is the regression check.
An exploratory run walks whole user flows with no script, changes course as it goes, and watches
Claude's replies, MemoryMesh's hooks and the SQLite database together. Bugs it finds become new
suite tests.

The rules that matter are enforced by `e2e/run.sh explore`. Don't try to get around them:
- Everything runs on Pavilion, never on this Mac. Your own memory database is never touched.
- A run has a hard time limit (1 to 12 hours). Its containers are removed at the deadline even if this session dies.
- Every command and its output is logged in the run folder, with the sign-in token blanked out.
- A finding counts only when `explore verify` reproduces it in a fresh container. An agent saying "found a bug" is not a finding.

Never print or look for the sign-in token. Don't push, file GitHub issues or change code during a
run. Report findings to the user and wait for their OK.

## Commands

Call these from the repo on the Mac through `e2e/remote.sh`, which forwards them over SSH (standard
input included). `RUN` is the id that `start` prints, such as `explore-20261207-230000`.

```bash
e2e/remote.sh explore start 8                  # open a run for the committed HEAD, for 8 hours
e2e/remote.sh explore box RUN disputes          # new container with MemoryMesh installed and warmed up
e2e/remote.sh explore exec RUN disputes box.py ask "..."   # one command in that box
e2e/remote.sh explore exec RUN disputes - < script.sh      # a bash script in that box
e2e/remote.sh explore finding RUN some-id < repro.sh       # save (or replace) a finding
e2e/remote.sh explore verify RUN some-id 3      # run it 3 times in fresh containers
e2e/remote.sh explore list RUN                  # time left, running boxes, findings and verdicts
e2e/remote.sh explore stop RUN                  # remove every container, write report.md
e2e/remote.sh explore report RUN                # rewrite report.md
```

`box` refuses a fourth running container, and `verify` containers count toward that limit (Pavilion has 8 cores and 13 GB). `start` needs a clean,
committed checkout and the `memorymesh-e2e-code` image (`e2e/remote.sh build code`).

Inside a box, `box.py` (in `e2e/explore/`) is on the PATH. It works on one installed environment
with its own Claude Code config, MemoryMesh home and git projects. `box.py --help` lists its
commands. The main ones:
- `box.py ask "prompt" [--project name] [--continue | --resume id]` runs one real `claude -p` session on Haiku and prints the tools used, hook output and reply.
- `box.py facts [--all]` and `box.py sql "SELECT ..."` read the memory database.
- `box.py mm ...` runs the MemoryMesh CLI with the plugin's own interpreter.
- `box.py run -- cmd ...` runs any command with the box's HOME and config (for example `claude plugin ...`).

## Finding scripts

A finding is a bash script that `verify` runs in a brand-new box after `box.py setup`. Its first
lines must be `# Title: ...`, `# Expected: ...` and `# Actual: ...`. It exits **1 when the bug
shows**, 0 when MemoryMesh behaves correctly, and any other code when the script itself fails, for
example 2 when a setup step breaks. Keep it short and self-contained. Check the database or exit
codes rather than the exact wording of Claude's reply, because replies vary from run to run.

## Running one

1. **Pick areas.** Read `git log` since the last run (`ls ~/memorymesh-e2e/runs` on Pavilion) and favour what changed. Fill the rest from: corrections and disputes, refinement and units, facts across projects and the global scope, hooks and the answer note, the background curator and sync, install, upgrade and uninstall, and odd input (long, non-English, secrets, contradictory).
2. **Open the run.** Commit first, then `explore start`. Use the hours the user gave, or 8 for an overnight run and 2 for a deeper check.
3. **Start testers.** For each area (at most 2 at once, so `verify` has room), create a box and start a background Agent with `model: "sonnet"` and the brief below. Use `model: "haiku"` for cheap, repetitive sweeps over many inputs.
4. **Verify everything reported.** When a tester reports a finding, run `explore verify RUN id 3` yourself. Read its `attempt-*/output.log` before you believe the verdict. Treat `flaky` as real but uncertain. Drop `not-reproduced`. Fix or drop `broken`. When a tester finishes and time is left, start another area in a new box.
5. **Close the run.** Run `explore stop RUN` before the deadline, then send the user `report.md` with a sentence of your own per confirmed finding: what's wrong, the likely cause in the code, and a proposed fix. Offer to turn confirmed findings into suite tests and fixes. Don't do either until the user says yes.

## Tester brief

Fill in the brackets and give each tester its own box:

> You are testing MemoryMesh, a memory plugin for Claude Code, on a remote Linux sandbox. Work from
> the MemoryMesh repo root on this Mac and run commands only through
> `e2e/remote.sh explore exec [RUN] [BOX] ...` (one command) or `... exec [RUN] [BOX] - <<'EOF'`
> (a bash script). Your box has MemoryMesh installed in Claude Code. `box.py ask` runs a real
> session as a user would, and `box.py facts`/`sql` show what memory actually stored. Run
> `box.py --help` first. Your area is [AREA]. Act like a real developer using Claude Code on
> projects, then push on edge cases until you find behaviour that is wrong: a wrong fact stored,
> a correction ignored, a missing or false dispute, a crash, a hang, a misleading answer note.
> Read the code in `memorymesh/` to aim your attempts. When you believe you found a bug, write a
> finding script (header lines `# Title:`, `# Expected:`, `# Actual:`; exit 1 when the bug shows,
> 0 when correct, 2 when setup fails) and save it with
> `e2e/remote.sh explore finding [RUN] [short-id] <<'EOF'`. Do not run verify. Never print
> environment variables or look for tokens. Don't edit files in the repo. Stop after [N] minutes
> or [M] findings. Finish with a short list of finding ids, plus anything odd you couldn't pin down.
