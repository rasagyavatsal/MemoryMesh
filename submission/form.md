# SNH'26 submission form answers

Text to paste into the form at https://snh.hiringspectov.com/submission/. Fill in Registration ID, Project ID, name, email and mobile yourself.

## Problem Statement

SNH-AI-03, MemoryMesh: Conflict-Aware Long-Term AI Memory. Most AI agent memory is Store → Retrieve → Generate: it appends every new statement and retrieves all of them. When "Server A uses Python 3.10" is followed by "Server A migrated to Python 3.12", the agent gets both and has to guess. Memories go out of date, contradict each other, repeat in new words, hold only in one context, or come from unreliable sources. Without validity periods, provenance, confidence and dependencies, an agent acts on stale facts and can't say when something was true or what it believed at the time.

## Proposed Solution

MemoryMesh is a conflict-aware, bitemporal long-term memory for AI agents. It ships as a Claude Code plugin and an MCP server, and it runs on local SQLite with no API key or hosted server. A Claude-based Curator agent reads new information (chat turns, terminal output, session transcripts, notes) against related memories. It returns structured graph operations, choosing one of 10 actions: add, reinforce, modify, replace, correct, coexist, reject, dispute, retract, historical. The database validates every operation and keeps each fact's two timelines: world time (when it was true) and belief time (when the agent learned or retired it). It also keeps the fact's sources, quote, confidence, context and dependencies. Old values stay as history, facts that depended on a changed value are marked stale, and close calls between equally trusted sources become a question for the user. Agents can ask what is true now, what was true on a date, and what memory believed at a past moment. Claude Code hooks recall relevant facts before each prompt and check each answer against memory afterwards. A dashboard shows the memory graph, disputes, provenance and a replay slider. `memorymesh ui --demo` runs a demo with deliberately conflicting information.

## Technologies Used

Python 3.11+, SQLite with FTS5, Pydantic, Model Context Protocol (MCP), Claude Code CLI and plugin hooks, Anthropic Claude Opus 5.5 (Curator agent, structured JSON output), optional sentence-transformers (all-MiniLM-L6-v2) for local semantic recall, HTML/CSS/JavaScript dashboard, pytest, ruff, uv, GitHub Actions, Docker (Linux end-to-end tests).

## Links

- PPT (Drive link): upload `submission/MemoryMesh-SNH26.pdf` to Google Drive and share it as "Anyone with the link can view".
- GitHub: https://github.com/rasagyavatsal/MemoryMesh
- Demo video: upload `submission/MemoryMesh-demo.mp4` (under 5 minutes) to Drive or YouTube (unlisted) and paste the link.
