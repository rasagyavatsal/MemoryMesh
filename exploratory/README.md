# Real-environment tests

These tests install MemoryMesh into real Claude Code and Claude Desktop inside throwaway Linux Docker containers signed in with your own Claude account. They are separate from `tests/` and refuse to run on macOS; see `e2e/suite/` for what each module checks.

## Running them

Run `e2e/run.sh` on the Linux test server (`build`, `code`, `desktop`, `all`, `desktop-setup`, `desktop-clean`, or `token`). Each run tests the checked-out commit in a fresh container using Haiku with hard timeouts, and writes logs, databases, and failure screenshots to `~/memorymesh-e2e/runs/`.

From your workstation, `e2e/remote.sh` sends the checked-out commit to the server over SSH and runs `e2e/run.sh` there (configure the host once with `git config e2e.host user@server`). From GitHub Actions, trigger **E2E on pavilion** manually; Desktop artifacts stay on the server unless you opt in because they can show your account.

## Exploratory runs

Next to the fixed suite, `e2e/run.sh explore` opens a time-limited sandbox on the server where Claude agents drive real Claude Code sessions with the plugin installed and try to break it, the way a person would test by hand. Containers are removed at the run's deadline, every command an agent runs is logged in the run folder, and a reported bug only counts once `explore verify` reproduces it in a fresh container. Ask Claude for an exploratory or overnight run; the playbook it follows is [the explore skill](../.claude/skills/explore/SKILL.md), and the per-box helper is `e2e/explore/box.py`. Confirmed bugs are meant to become new tests in `e2e/suite/`.

## One-time setup

The server needs Docker (with your user in the `docker` group) and Tailscale. Register the self-hosted `pavilion` runner with `e2e/setup-runner.sh`, then run `e2e/run.sh token` to save `claude setup-token` into `~/.config/memorymesh-e2e/env` with owner-only permissions.

For Desktop app tests, run `e2e/run.sh desktop-setup`, connect over VNC on Tailscale, sign in via email code (the Google button requires a browser not present in the container), ask Claude to use MemoryMesh and click "Always allow", then run `e2e/run.sh desktop-setup stop`. Desktop tests delete only chats starting with their own marker prefix (clean leftovers with `e2e/run.sh desktop-clean`), and run Claude Desktop with `--no-sandbox` because Chromium cannot create namespaces inside an unprivileged container.
