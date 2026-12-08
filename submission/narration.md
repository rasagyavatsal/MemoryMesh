# Narration for MemoryMesh-demo.mp4

Total length 4:41. Times are where each line should start; the screen is silent, so read at your own pace.

**0:00** MemoryMesh keeps an AI coding assistant's memory up to date when facts change: it knows what is true now, what was true before, and when two sources disagree.

**0:05** Part one: real use in Claude Code.

**0:09** This is a real Claude Code session with the MemoryMesh plugin, starting from an empty memory. I tell Claude that Server A runs Python 3.10 and that the payments tests pass on it.

**0:36** Claude saved both facts through MemoryMesh and tried to link the test result to the Python version it ran on. It says plainly that it could not confirm the link yet.

**0:59** Next I said we moved Server A to Python 3.12. Claude replaced 3.10 but kept it as history, and marked the test result as stale, because that result was only true on 3.10. That also shows the link from the first step worked.

**1:10** This is a brand-new session. There is no chat history, only what MemoryMesh remembered.

**1:34** Claude answers 3.12 and warns that the test result is out of date and should be re-run.

**1:46** Part two: the dashboard, on demo data with deliberate conflicts.

**1:50** The demo memory holds deliberately conflicting facts from two projects: an infra server and a client shop.

**1:58** Selecting server-a gathers its links: payments-app depends on Server A's Python version.

**2:07** Python 3.10 → 3.12 was a replace: 3.12.4 is current and 3.10 is kept as historical, not deleted.

**2:13** Every fact has two timelines (world time and when it was learned) and its sources with quotes and confidence.

**2:21** The version history shows 3.12 refined to 3.12.4 from the terminal: more detail, not a conflict.

**2:34** “Tests pass” was measured on Python 3.10. When 3.10 was replaced, this fact was marked stale automatically.

**2:49** Elena's email arrived on Aug 10: the DB moved to eu-central-1 on Aug 1. A low-trust wiki saying us-east-1 was rejected.

**3:03** Different contexts don't conflict: the storefront deploys develop to staging and main to prod. They coexist.

**3:12** The PM and the CTO gave different launch dates with equal trust. MemoryMesh doesn't guess: it asks the user.

**3:22** Temporal queries. What was Server A's Python on Jun 15? 3.10, true at the time.

**3:29** Where was shop-db on Aug 5 in reality? eu-central-1: it moved on Aug 1.

**3:35** What did the agent believe on Aug 5? eu-west-1: the email hadn't arrived yet. Both answers are kept.

**3:44** Replay rebuilds memory event by event, as it stood at each moment.

**3:55** Now a live update: Claude (the Curator agent) reconciles new text against memory.

**4:07** Claude reads the note with the related memories and returns structured graph operations…

**4:18** Claude chose replace: 3.13 is now current and 3.12.4 moved into history, with its reason and the quote recorded.

**4:27** The Activity log keeps every decision, including the one Claude just made.

**4:35** It installs as a Claude Code plugin with one command, and everything stays in a local SQLite file. The code is on GitHub.
