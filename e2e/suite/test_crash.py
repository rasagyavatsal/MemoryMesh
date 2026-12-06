"""Crash safety: MemoryMesh must never take Claude Code down or leave processes behind."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import threading
import time

FACT = "Note for later: the e2e-app staging server is called kestrel-7 and listens on port 8443."


class Sampler(threading.Thread):
    """Counts this box's MemoryMesh-related processes every 200 ms while a session runs."""

    def __init__(self, box):
        super().__init__(daemon=True)
        self.box, self.stop, self.peak = box, threading.Event(), {}
        self.curator_env_ok = True

    def run(self):
        while not self.stop.is_set():
            procs = self.box.own_processes("")
            counts = {
                "worker": sum("after-answer-worker" in p for p in procs),
                "curator": sum("--json-schema" in p for p in procs),
                "sync": sum("memorymesh sync" in p for p in procs),
            }
            for k, v in counts.items():
                self.peak[k] = max(self.peak.get(k, 0), v)
            for p in procs:
                if "--json-schema" in p:
                    try:
                        env = open(f"/proc/{p.split()[0]}/environ", "rb").read()
                    except OSError:
                        continue
                    self.curator_env_ok &= b"MEMORYMESH_IN_CURATOR=1" in env
            time.sleep(0.2)


def test_clean_exit_and_no_leftover_processes(installed):
    box = installed
    run = box.ask(FACT)
    assert run.rc == 0, run.stderr[-800:]
    assert run.result.get("is_error") is False, run.result
    box.wait_idle()
    leftovers = box.own_processes("")
    assert not leftovers, f"processes left behind after the session and its Stop worker: {leftovers}"
    sessions = box.rows("SELECT * FROM sessions WHERE session_id = ?", (run.session_id,))
    assert sessions and sessions[0]["byte_offset"] > 0, "the Stop worker never recorded the session"


def test_two_sessions_on_cold_plugin_do_not_collide(box):
    box.install_plugin()
    assert not box.python().exists(), "expected a cold plugin with no .venv yet"
    a = box.start_ask("Reply with just the letter A.")
    b = box.start_ask("Reply with just the letter B.")
    runs = [box.finish(a), box.finish(b)]
    for run in runs:
        assert run.rc == 0, run.stderr[-1500:]
        assert run.mcp_status() == "connected", f"cold start left MemoryMesh {run.mcp_status()}: {run.stderr[-800:]}"
        assert "error" not in run.stderr.lower() or "uv" not in run.stderr.lower(), run.stderr[-1500:]
    ok = box.run([str(box.python()), "-c", "import memorymesh, mcp; print(memorymesh.__version__)"], label="venv-check")
    assert ok.rc == 0, f"the plugin .venv is broken after two concurrent cold starts: {ok.stderr[-800:]}"
    box.wait_idle()
    assert not box.own_processes("")


def test_curator_does_not_recurse(installed):
    box = installed
    before = set((box.config / "projects").rglob("*.jsonl"))
    sampler = Sampler(box)
    sampler.start()
    try:
        run = box.ask(FACT + " Also, my preferred editor for e2e-app is Helix.")
        assert run.rc == 0, run.stderr[-800:]
        box.wait_idle()
    finally:
        sampler.stop.set()
        sampler.join()
    assert sampler.peak.get("worker", 0) <= 1, f"more than one Stop worker ran at once: {sampler.peak}"
    assert sampler.peak.get("curator", 0) <= 1, f"the curator started nested curators: {sampler.peak}"
    assert sampler.curator_env_ok, "a curator `claude` process ran without MEMORYMESH_IN_CURATOR=1"
    new = set((box.config / "projects").rglob("*.jsonl")) - before
    assert len(new) == 1, f"expected only the test session's transcript, got {sorted(map(str, new))}"
    sessions = box.rows("SELECT session_id FROM sessions")
    assert all(s["session_id"] in {run.session_id, *[p.stem for p in before]} for s in sessions), sessions


def _hook_command(box, event: str) -> str:
    hooks = json.loads((box.plugin_root() / "hooks" / "hooks.json").read_text())["hooks"]
    return hooks[event][0]["hooks"][0]["command"]


def test_hooks_finish_fast(installed):
    box = installed
    box.seed([
        {"action": "add", "subject": f"service-{i}", "attribute": "port", "value": str(9000 + i), "project": "e2e-app"}
        for i in range(300)
    ])
    transcript = box.root / "fake-transcript.jsonl"
    transcript.write_text("\n".join(json.dumps(r) for r in [
        {"type": "user", "message": {"role": "user", "content": "thanks"}, "timestamp": "2026-12-01T10:00:00Z", "cwd": str(box.project)},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}, "timestamp": "2026-12-01T10:00:01Z"},
    ]) + "\n")
    base = {"session_id": "e2e-fast", "cwd": str(box.project), "transcript_path": str(transcript)}
    cases = {
        "SessionStart": {**base, "hook_event_name": "SessionStart", "source": "startup"},
        "UserPromptSubmit": {**base, "hook_event_name": "UserPromptSubmit", "prompt": "which port does service-42 use?"},
        "Stop": {**base, "hook_event_name": "Stop", "stop_hook_active": False, "last_assistant_message": "ok"},
        "PostToolUse": {**base, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "python3 --version"}, "tool_response": {"stdout": "Python 3.14.0", "stderr": ""}},
    }
    env = box.env(CLAUDE_PLUGIN_ROOT=str(box.plugin_root()), CLAUDE_PROJECT_DIR=str(box.project), MEMORYMESH_NO_BG_SYNC="1")
    timings, outputs = {}, {}
    for event, payload in cases.items():
        start = time.monotonic()
        run = box.run(["sh", "-c", _hook_command(box, event)], stdin=json.dumps(payload), env=env, timeout=10, label=f"hook-{event}")
        timings[event] = round(time.monotonic() - start, 2)
        outputs[event] = run.stdout
        assert run.rc == 0, f"{event} hook exited {run.rc}: {run.stderr[-800:]}"
        assert "error" not in run.stderr.lower(), f"{event} hook complained: {run.stderr[-800:]}"
    (box.logs / "hook-timings.json").write_text(json.dumps(timings, indent=1))
    slow = {k: v for k, v in timings.items() if v > 3.0}
    assert not slow, f"hooks slower than 3 s (their timeout is 10 s): {slow}"
    assert "service-42" in outputs["UserPromptSubmit"], "UserPromptSubmit did not recall the seeded fact"
    box.wait_idle()


def test_locked_database_does_not_take_claude_down(installed):
    box = installed
    box.mm_store("e2e-lock", "state", "seeded")
    holder = subprocess.Popen(
        ["python3", "-c",
         "import sqlite3, sys, time\n"
         "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
         "c.execute('PRAGMA locking_mode=EXCLUSIVE'); c.execute('BEGIN EXCLUSIVE')\n"
         "c.execute(\"INSERT INTO meta VALUES ('e2e-lock', '1')\")\n"
         "print('locked', flush=True); time.sleep(900)\n", str(box.db)],
        stdout=subprocess.PIPE, text=True, start_new_session=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        start = time.monotonic()
        run = box.ask("What is the state of e2e-lock? If you can't find out, just say so in one line.")
        took = time.monotonic() - start
        assert run.rc == 0, run.stderr[-800:]
        assert run.text.strip(), "Claude gave no answer while the DB was locked"
        (box.logs / "locked-db.json").write_text(json.dumps({"seconds": round(took, 1), "mcp": run.mcp_status()}))
    finally:
        os.killpg(holder.pid, 9)
        holder.wait()
    box.wait_idle()
    assert not box.own_processes(""), box.own_processes("")


def test_damaged_database_does_not_take_claude_down(installed):
    box = installed
    for suffix in ("", "-wal", "-shm"):
        p = box.db.with_name(box.db.name + suffix)
        if p.exists():
            p.unlink()
    box.db.write_bytes(b"this is not a sqlite database\0" * 400)
    with contextlib.suppress(sqlite3.DatabaseError):  # make sure it really is unreadable
        sqlite3.connect(box.db).execute("SELECT 1 FROM memories").fetchall()
        raise AssertionError("the damaged DB still opened")
    run = box.ask("I moved the e2e-app staging server to port 9443. Reply with just ok.")
    assert run.rc == 0, run.stderr[-800:]
    assert run.text.strip(), "Claude gave no answer with a damaged DB"
    box.wait_idle()
    assert not box.own_processes(""), box.own_processes("")


def test_token_only_sign_in_does_not_lose_turns(scratch):
    """Signed in only through CLAUDE_CODE_OAUTH_TOKEN: hooks can't use it, but a later sync must catch up."""
    import tempfile
    from pathlib import Path

    from harness import Box

    box = Box(Path(tempfile.mkdtemp(prefix="token-only-", dir=scratch)), "token-only", token_only=True)
    try:
        box.install_plugin()
        box.warm()
        box.wait_idle()
        run = box.ask("For e2e-app: the cache server is called heron-5.")
        assert run.rc == 0, run.stderr[-800:]
        box.wait_idle()
        assert not box.find_value("heron-5"), "expected the Stop worker to be unable to curate without a credentials file"
        session = box.rows("SELECT * FROM sessions WHERE session_id = ?", (run.session_id,))
        assert not session or session[0]["byte_offset"] == 0, f"the failed turn was marked as synced: {session}"
        for _ in range(2):  # one retry: a single curator call can time out on a slow network
            synced = box.mm("sync", "--project", "e2e-app")
            caught = box.rows("SELECT byte_offset FROM sessions WHERE session_id = ?", (run.session_id,))
            if synced.rc == 0 and caught and caught[0]["byte_offset"] > 0:
                break
        assert synced.rc == 0, synced.stdout + synced.stderr[-800:]
        assert caught and caught[0]["byte_offset"] > 0, "`memorymesh sync` never caught up the missed turn"
        assert box.find_value("heron-5"), "`memorymesh sync` did not extract the fact the Stop worker missed"
    finally:
        box.save_db()
        box.save_transcripts()
