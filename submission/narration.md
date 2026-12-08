# Narration for MemoryMesh-demo.mp4

Total length 4:28. The same lines are shown as captions; each starts at the time given.

**0:00** MemoryMesh keeps an AI coding assistant's memory up to date when facts change: it knows what is true now, what was true before, and when two sources disagree.

**0:09** Part one: real use in Claude Code.

**0:13** This is a real Claude Code session with the MemoryMesh plugin, starting from an empty memory. I tell Claude that Server A runs Python 3.10 and that the payments tests pass on it.

**0:28** Claude saved both facts through MemoryMesh and tried to link the test result to the Python version it ran on. It says plainly that it could not confirm the link yet.

**0:50** Next I said Server A moved to Python 3.12. Claude replaced 3.10 but kept it as history, and marked the test result stale, since it was only true on 3.10. So the link did work.

**1:03** This is a brand-new session. There is no chat history, only what MemoryMesh remembered.

**1:18** Claude answers 3.12 and warns that the test result is out of date and should be re-run.

**1:30** Part two: the dashboard, on demo data with deliberate conflicts.

**1:34** The demo memory holds deliberately conflicting facts from two projects: an infra server and a client shop.

**1:42** Selecting server-a gathers its links: payments-app depends on Server A's Python version.

**1:51** Python 3.10 → 3.12 was a replace: 3.12.4 is current and 3.10 is kept as historical, not deleted.

**1:57** Every fact has two timelines (world time and when it was learned) and its sources with quotes and confidence.

**2:05** The version history shows 3.12 refined to 3.12.4 from the terminal: more detail, not a conflict.

**2:19** “Tests pass” was measured on Python 3.10. When 3.10 was replaced, this fact was marked stale automatically.

**2:33** Elena's email arrived on Aug 10: the DB moved to eu-central-1 on Aug 1. A low-trust wiki saying us-east-1 was rejected.

**2:47** Different contexts don't conflict: the storefront deploys develop to staging and main to prod. They coexist.

**2:56** The PM and the CTO gave different launch dates with equal trust. MemoryMesh doesn't guess: it asks the user.

**3:06** Temporal queries. What was Server A's Python on Jun 15? 3.10, true at the time.

**3:13** Where was shop-db on Aug 5 in reality? eu-central-1: it moved on Aug 1.

**3:19** What did the agent believe on Aug 5? eu-west-1: the email hadn't arrived yet. Both answers are kept.

**3:28** Replay rebuilds memory event by event, as it stood at each moment.

**3:39** Now a live update: Claude (the Curator agent) reconciles new text against memory.

**3:51** Claude reads the note with the related memories and returns structured graph operations…

**4:02** Claude chose replace: 3.13 is now current and 3.12.4 moved into history, with its reason and the quote recorded.

**4:11** The Activity log keeps every decision, including the one Claude just made.

**4:19** It installs as a Claude Code plugin with one command, and everything stays in a local SQLite file. The code is on GitHub.
