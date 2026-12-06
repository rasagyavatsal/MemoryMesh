# Real-environment tests

These tests install MemoryMesh into a real Claude Code and a real Claude Desktop, signed in with your own Claude account, and check what ends up in the memory database. They are separate from the unit tests in `tests/`: `pytest -q` and the normal CI never touch them. They only run on a Linux test server, inside throwaway Docker containers, and refuse to start on a Mac.

## What they cover

The Claude Code tests install the plugin from the checkout through a local marketplace, check that the MCP server connects and that the hooks and the `/remember` skill are registered, try the standalone `memorymesh install` route, and uninstall again while keeping the database. They check crash safety: clean exits, no processes left behind, two sessions starting at once on a cold plugin, a curator that doesn't call itself, fast hooks, and Claude staying up when the database is locked or damaged. They also run memory stories through real sessions, such as a fact changing over time, two sources disagreeing, a fake API key being refused and an edited file making a fact stale, and an old database from MemoryMesh 0.18 opening cleanly.

The Desktop tests start the MCP server with the exact command `memorymesh install` writes for Claude Desktop and talk to it with the `mcp` client library. A second set drives the actual Claude Desktop Linux beta on a virtual screen through the accessibility tree: it states a fact in one chat, asks for it in a new chat, tries a fake key and quits the app. When the app's screens change, those tests fail with a screenshot rather than guess.

## Running them

Everything goes through `e2e/run.sh` on the server. `e2e/run.sh build` builds both images, `e2e/run.sh code` runs the Claude Code and Desktop MCP tests, `e2e/run.sh desktop` runs the Desktop app tests, and `e2e/run.sh all` runs both. Each run tests the commit that is checked out, starts a brand-new container that is deleted afterwards, and keeps logs, transcripts, a copy of the database and, for failures, screenshots under `~/memorymesh-e2e/runs/`. Sessions and the background curator use Haiku to keep subscription use low, and every `claude` call has a hard timeout.

From your own machine, `e2e/remote.sh` does the same for whatever commit is checked out, from any worktree: it sends that commit to the server over SSH and runs `e2e/run.sh` there, `all` unless you name another command, such as `e2e/remote.sh code -k memory`. Commit first, since it tests commits. Tell it the server once with `git config e2e.host user@server`. Runs from different sessions take turns on the server.

From GitHub, open Actions, pick "E2E on pavilion" and press "Run workflow". It only ever runs when someone starts it by hand, on the self-hosted runner labelled `pavilion`. Claude Code results are attached to the run; Desktop logs and screenshots stay on the server unless you tick the upload box, because they can show your account.

## One-time setup

The server needs Docker, with your user in the `docker` group, and Tailscale. Register the GitHub runner with `e2e/setup-runner.sh` and start it as a service. Then run `e2e/run.sh token`: it runs `claude setup-token` in a container and saves the token to `~/.config/memorymesh-e2e/env` with permissions only you can read. The suite only hands that file to containers and checks that the token never lands in saved logs.

For the Desktop app tests, run `e2e/run.sh desktop-setup` once. It starts Claude Desktop on a virtual screen and prints a VNC address on your Tailscale network and a password. Connect, sign in with your email and the code Claude sends you (the Google button needs a browser, which the container doesn't have), ask Claude to look something up in MemoryMesh and choose "Always allow" for its tools, then run `e2e/run.sh desktop-setup stop`. The tests reuse that saved profile but start every run with empty memory, and they never sign in or approve a permission themselves.

The Desktop app tests send a few short messages from your account and delete each chat when its test is done, but only chats whose first message is one of the tests' prompts. If a run stops before cleaning up, `e2e/run.sh desktop-clean` deletes the leftovers the same way. Claude Desktop runs with `--no-sandbox` there, because Chromium's own sandbox can't start inside an unprivileged container; the container takes its place.
