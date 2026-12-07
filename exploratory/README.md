# Exploratory testing

Everything here tests MemoryMesh in real Claude Code and Claude Desktop, inside throwaway Linux Docker containers on the test server, signed in with your own Claude account. It is separate from `tests/` and refuses to run on macOS. Exploratory testing is the umbrella: Claude agents walk whole user flows and try to break MemoryMesh, and the fixed end-to-end suite in `e2e/` runs inside each exploratory run as its repeatable regression check. Bugs that exploration confirms become new tests in `e2e/`.

## Exploratory runs

Ask Claude for an exploratory, overnight or deeper test run. It follows [the explore skill](../.claude/skills/explore/SKILL.md), which leads Sonnet tester agents through `run.sh`. `run.sh start` opens a run for the checked-out commit with a deadline of 1 to 12 hours. `box` starts containers with the plugin installed, which agents drive with `exec` and the helper `box.py`. `suite` runs the fixed e2e suite inside the run, and `stop` removes every container and writes `report.md`.

The skill is only a playbook, so the rules are enforced in `run.sh` itself. Containers are removed at the deadline even if the session has died. Every command and its output is logged in the run folder with the sign-in token blanked out. A reported bug counts only once `verify` reproduces it in fresh containers.

## The fixed e2e suite

`e2e/` holds pytest tests that install the plugin, check it doesn't crash Claude Code, walk scripted memory stories and drive the Claude Desktop app. They run on Haiku with hard timeouts, and the code each module checks is in its docstring. Run them inside an exploratory run with `suite`, or on their own with `run.sh code`, `desktop` or `all`. From GitHub Actions, trigger **E2E on pavilion** manually. Desktop artifacts stay on the server unless you opt in, because they can show your account.

## Running from your workstation

`remote.sh` takes the same commands as `run.sh`. It sends the checked-out commit to the server over SSH and runs it there (configure the host once with `git config e2e.host user@server`). Commands on an open run go to that run's own copy of the scripts, so later checkouts don't change it. Results go to `~/memorymesh-e2e/runs/` on the server.

## One-time setup

The server needs Docker (with your user in the `docker` group) and Tailscale. Register the self-hosted `pavilion` runner with `setup-runner.sh`, then run `run.sh token` to save `claude setup-token` into `~/.config/memorymesh-e2e/env` with owner-only permissions. Build the images with `run.sh build`.

For Desktop app tests, run `run.sh desktop-setup`, connect over VNC on Tailscale, sign in via email code (the Google button requires a browser not present in the container), ask Claude to use MemoryMesh and click "Always allow", then run `run.sh desktop-setup stop`. Desktop tests delete only chats starting with their own marker prefix (clean leftovers with `run.sh desktop-clean`), and run Claude Desktop with `--no-sandbox` because Chromium cannot create namespaces inside an unprivileged container.
