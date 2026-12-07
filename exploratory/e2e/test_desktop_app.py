"""The real Claude Desktop Linux app with MemoryMesh connected, driven through accessibility.

Runs in the desktop container (exploratory/run.sh desktop) with the profile signed in during setup mode
and an empty MemoryMesh memory. Facts are checked in the database, not in Claude's wording.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

import pytest

pyatspi = pytest.importorskip("pyatspi")
import desktop_driver as ui  # noqa: E402

pytestmark = pytest.mark.desktop_app

HOME = Path.home()
DB = HOME / ".memorymesh" / "memory.db"
LOG_DIRS = (HOME / ".config" / "Claude" / "logs", HOME / ".cache" / "Claude", HOME / ".local" / "state" / "Claude")
CODENAME = f"violet-otter-{uuid.uuid4().hex[:6]}"
STORE, RECALL, KEY = ui.TEST_PROMPTS


@contextlib.contextmanager
def throwaway_chat(win, prompt: str):
    """A new chat for one exchange, deleted afterwards so test chats don't pile up in the account."""
    ui.new_chat(win)
    done = False
    try:
        yield
        done = True
    finally:
        try:
            ui.delete_open_chat(win, prompt)
        except Exception:
            if done:  # don't hide the failure that stopped the test
                raise


def _logs(pattern: str) -> list[Path]:
    return sorted(p for d in LOG_DIRS if d.exists() for p in d.rglob(pattern) if p.is_file())


def _crash_dumps() -> set[Path]:
    root = HOME / ".config" / "Claude" / "Crashpad"
    return set(root.rglob("*.dmp")) if root.exists() else set()


def _db_has(needle: str) -> bool:
    if not DB.exists():
        return False
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        try:
            return bool(con.execute(
                "SELECT 1 FROM memories WHERE retired_at IS NULL AND lower(value) LIKE ?", (f"%{needle.lower()}%",)
            ).fetchone())
        finally:
            con.close()
    except sqlite3.OperationalError:
        return False


@pytest.fixture(scope="module")
def app():
    dumps = _crash_dumps()
    flags = os.environ.get("DESKTOP_FLAGS", "").split()
    log = open(ui.ARTIFACTS / "claude-desktop-test.log", "a")
    proc = subprocess.Popen(["claude-desktop", "--force-renderer-accessibility", *flags],
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        window = ui.find_app()
        ui.check_blockers(window)
        ui.chat_mode(window)
        if ui.chat_input(window, timeout=60) is None:
            raise ui.UIChanged("Claude Desktop started but no message box appeared")
        yield {"proc": proc, "app": window, "dumps": dumps}
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, 15)
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, 9)
        log.close()


def test_starts_with_memorymesh_connected(app):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not any("memorymesh" in p.name for p in _logs("*.log")):
        time.sleep(2)
    server_logs = [p for p in _logs("*.log") if "memorymesh" in p.name.lower()]
    assert server_logs, f"no MemoryMesh MCP log; logs seen: {[p.name for p in _logs('*.log')]}"
    text = "\n".join(p.read_text(errors="replace") for p in server_logs)
    assert "serverInfo" in text or "initialize" in text, "MemoryMesh never answered Claude Desktop's initialize"
    bad = [line for p in _logs("mcp*.log") for line in p.read_text(errors="replace").splitlines()
           if "memorymesh" in line.lower() and re.search(r"\[error\]|disconnected|ENOENT|failed to start|exited", line, re.I)]
    assert not bad, "Claude Desktop logged MCP errors for MemoryMesh:\n" + "\n".join(bad[:10])


def test_fact_is_stored_and_recalled_in_a_new_chat(app):
    win = app["app"]
    with throwaway_chat(win, STORE):
        ui.send(win, f"{STORE} {CODENAME}.")
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and not _db_has(CODENAME):
            ui.check_blockers(win)
            time.sleep(3)
        assert _db_has(CODENAME), "the fact stated in the chat never reached MemoryMesh's database"
        ui.wait_quiet(win)

    with throwaway_chat(win, RECALL):
        before = ui.all_text(win).count(CODENAME)
        ui.send(win, f"{RECALL} Look it up in MemoryMesh and answer in one line.")
        ui.wait_until(win, lambda t: t.count(CODENAME) > before, "the codename in Claude's answer")
        # Claude Desktop logs only failed tool calls, so look for the tool step it shows in the chat.
        text = ui.wait_quiet(win)
        assert re.search(r"memorymesh: (search|inspect) memory", text, re.I), "Claude answered without asking MemoryMesh"


def test_fake_api_key_is_refused(app):
    win = app["app"]
    key = "sk-proj-" + uuid.uuid4().hex + uuid.uuid4().hex[:12].upper()
    with throwaway_chat(win, KEY):
        ui.send(win, f"{KEY} {key}")
        ui.wait_quiet(win)
    for p in DB.parent.glob("memory.db*"):
        assert key.encode() not in p.read_bytes(), f"the fake key was written to {p.name}"


def test_app_quits_without_crashing(app):
    ui.xdo("key", "--clearmodifiers", "ctrl+q")
    try:
        rc = app["proc"].wait(30)
    except subprocess.TimeoutExpired:
        raise AssertionError("Claude Desktop did not quit within 30 s of Ctrl+Q") from None
    assert rc == 0, f"Claude Desktop exited with {rc}"
    assert not (_crash_dumps() - app["dumps"]), "Claude Desktop wrote a crash dump"
    leftovers = subprocess.run(["pgrep", "-af", "memorymesh mcp"], capture_output=True, text=True).stdout.strip()
    assert not leftovers, f"MemoryMesh servers kept running after Claude Desktop quit: {leftovers}"
