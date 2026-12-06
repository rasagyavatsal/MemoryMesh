"""Helpers that drive a real Claude Code install with MemoryMesh inside a throwaway container.

Every test gets its own `Box`: a fresh CLAUDE_CONFIG_DIR, MEMORYMESH_HOME, HOME and project folder,
plus its own copy of the checkout to install the plugin from. Nothing here prints the environment,
because it carries the Claude sign-in token.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SRC = Path(os.environ.get("E2E_SRC", "/src"))
ARTIFACTS = Path(os.environ.get("E2E_ARTIFACTS", "/artifacts"))
MODEL = os.environ.get("E2E_MODEL", "haiku")
CLAUDE_TIMEOUT = float(os.environ.get("E2E_CLAUDE_TIMEOUT", "300"))
WORKER_TIMEOUT = float(os.environ.get("E2E_WORKER_TIMEOUT", "300"))
MARKET = "memorymesh"
PLUGIN = f"memorymesh@{MARKET}"
_counter = itertools.count(1)


class ClaudeTimeout(AssertionError):
    pass


@dataclass
class Run:
    """One finished `claude` call."""

    args: list[str]
    rc: int
    stdout: str
    stderr: str
    seconds: float
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def init(self) -> dict[str, Any]:
        return next((e for e in self.events if e.get("type") == "system" and e.get("subtype") == "init"), {})

    @property
    def result(self) -> dict[str, Any]:
        return next((e for e in reversed(self.events) if e.get("type") == "result"), {})

    @property
    def text(self) -> str:
        return str(self.result.get("result") or "")

    @property
    def session_id(self) -> str:
        return str(self.init.get("session_id") or self.result.get("session_id") or "")

    def mcp_status(self, name: str = "memorymesh") -> str:
        for s in self.init.get("mcp_servers") or []:
            if name in str(s.get("name", "")):
                return str(s.get("status", ""))
        return "missing"

    def hooks(self) -> list[dict[str, Any]]:
        """Hook lifecycle events (from --include-hook-events)."""
        return [e for e in self.events if e.get("type") == "system" and str(e.get("subtype", "")).startswith("hook")]

    def hook_outputs(self, event: str) -> str:
        out = []
        for e in self.hooks():
            if event in json.dumps({k: e.get(k) for k in ("hook_event", "hook_event_name", "hook_name", "event")}):
                out.append(str(e.get("output") or e.get("stdout") or ""))
        return "\n".join(out)

    def tool_calls(self, name_part: str = "") -> list[dict[str, Any]]:
        calls = []
        for e in self.events:
            if e.get("type") != "assistant":
                continue
            for block in (e.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use" and name_part in str(block.get("name", "")):
                    calls.append(block)
        return calls


def _kill_group(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue


class Box:
    """An isolated Claude Code + MemoryMesh environment inside the container."""

    def __init__(self, root: Path, name: str, *, token_only: bool = False):
        self.root, self.name, self.token_only = root, name, token_only
        self.home = root / "home"
        self.config = root / "claude-config"
        self.mm_home = root / "memorymesh"
        self.checkout = root / "checkout"
        self.logs = ARTIFACTS / "tests" / name
        for p in (self.home, self.config, self.mm_home, self.logs):
            p.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SRC, self.checkout, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.db*"))
        self.project = self.make_project("e2e-app")
        self._plugin_root: Path | None = None
        if not token_only:
            self._sign_in()

    def _sign_in(self) -> None:
        """Sign in the way `/login` leaves things: a credentials file in the config folder.

        Claude Code withholds CLAUDE_CODE_OAUTH_TOKEN from hooks, so with the variable alone the
        curator that MemoryMesh's Stop hook starts is not signed in. The token is copied from the
        environment into the file without being shown anywhere.
        """
        token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
        if not token:
            return
        creds = {"claudeAiOauth": {"accessToken": token, "refreshToken": None,
                                   "expiresAt": int((time.time() + 300 * 86400) * 1000), "scopes": ["user:inference"]}}
        fd = os.open(self.config / ".credentials.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(creds, f)

    # ---- environment -------------------------------------------------------------------------
    @property
    def db(self) -> Path:
        return self.mm_home / "memory.db"

    def env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            HOME=str(self.home),
            CLAUDE_CONFIG_DIR=str(self.config),
            MEMORYMESH_HOME=str(self.mm_home),
            MEMORYMESH_CURATOR_MODEL=os.environ.get("MEMORYMESH_CURATOR_MODEL", MODEL),
            UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR", "/home/tester/.cache/uv"),
            DISABLE_AUTOUPDATER="1",
            # `claude -p` otherwise starts answering before MCP servers connect and kills a server
            # that is still building its .venv when a short session ends; tests need it connected.
            MCP_CONNECTION_NONBLOCKING="false",
            E2E_BOX=self.name,
        )
        if not self.token_only:
            env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        env.update(extra)
        return env

    def make_project(self, name: str) -> Path:
        path = self.root / "projects" / name
        path.mkdir(parents=True, exist_ok=True)
        if not (path / ".git").exists():
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        return path

    # ---- running things ----------------------------------------------------------------------
    def run(self, cmd: list[str], *, timeout: float = 120, cwd: Path | None = None, env: dict | None = None,
            stdin: str | None = None, label: str = "") -> Run:
        """Run a command with a hard timeout; save its output under the test's artifact folder."""
        n = next(_counter)
        tag = f"{n:03d}-{label or Path(cmd[0]).name}"
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, cwd=str(cwd or self.project), env=env or self.env(), text=True,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            out, err = proc.communicate()
            self._save(tag, cmd, out, err, None)
            raise ClaudeTimeout(f"{' '.join(cmd[:3])} … did not finish within {timeout:.0f}s") from None
        run = Run(cmd, proc.returncode, out, err, time.monotonic() - start)
        self._save(tag, cmd, out, err, proc.returncode)
        return run

    def _save(self, tag: str, cmd: list[str], out: str | None, err: str | None, rc: int | None) -> None:
        (self.logs / f"{tag}.cmd").write_text(json.dumps({"cmd": cmd, "rc": rc}, indent=1))
        (self.logs / f"{tag}.out").write_text(out or "")
        (self.logs / f"{tag}.err").write_text(err or "")

    def claude(self, *args: str, timeout: float = 120, **kw) -> Run:
        return self.run(["claude", *args], timeout=timeout, label="claude-" + (args[0] if args else ""), **kw)

    def ask(self, prompt: str, *, cwd: Path | None = None, extra: tuple[str, ...] = (), timeout: float | None = None,
            env: dict | None = None) -> Run:
        """One real `claude -p` session, streamed as JSON with hook events."""
        cmd = [
            "claude", "-p", prompt, "--model", MODEL,
            "--output-format", "stream-json", "--verbose", "--include-hook-events",
            "--permission-mode", "bypassPermissions", *extra,
        ]
        run = self.run(cmd, cwd=cwd, env=env, timeout=timeout or CLAUDE_TIMEOUT, label="ask")
        self._parse(run)
        return run

    def _parse(self, run: Run) -> None:
        for line in run.stdout.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    run.events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        for p in run.init.get("plugins") or []:
            if p.get("name") == "memorymesh" and p.get("path"):
                self._plugin_root = Path(p["path"])

    def start_ask(self, prompt: str, *, cwd: Path | None = None) -> subprocess.Popen:
        """Start a session without waiting (for concurrency tests). Call `finish` on it."""
        cmd = [
            "claude", "-p", prompt, "--model", MODEL, "--output-format", "stream-json", "--verbose",
            "--include-hook-events", "--permission-mode", "bypassPermissions",
        ]
        return subprocess.Popen(cmd, cwd=str(cwd or self.project), env=self.env(), text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)

    def finish(self, proc: subprocess.Popen, timeout: float | None = None) -> Run:
        timeout = timeout or CLAUDE_TIMEOUT
        start = time.monotonic()
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            out, err = proc.communicate()
            raise ClaudeTimeout(f"concurrent claude session did not finish within {timeout:.0f}s") from None
        run = Run(list(proc.args), proc.returncode, out, err, time.monotonic() - start)
        self._save(f"{next(_counter):03d}-ask-concurrent", run.args, out, err, proc.returncode)
        self._parse(run)
        return run

    # ---- plugin ------------------------------------------------------------------------------
    def install_plugin(self) -> None:
        add = self.claude("plugin", "marketplace", "add", str(self.checkout))
        assert add.rc == 0, f"marketplace add failed: {add.stderr[-800:]}{add.stdout[-800:]}"
        inst = self.claude("plugin", "install", PLUGIN)
        assert inst.rc == 0, f"plugin install failed: {inst.stderr[-800:]}{inst.stdout[-800:]}"

    def plugin_root(self) -> Path:
        """Where Claude Code really runs the plugin from, as its last session reported."""
        if self._plugin_root is None:
            # A plugin from a local-path marketplace runs in place, from the checkout.
            return self.checkout
        return self._plugin_root

    def python(self) -> Path:
        return self.plugin_root() / ".venv" / "bin" / "python"

    def warm(self) -> Run:
        """First session after install: the MCP server builds the plugin's .venv."""
        run = self.ask("Reply with just the word ready.")
        assert run.rc == 0, f"warm-up session failed: {run.stderr[-800:]}"
        deadline = time.monotonic() + 180
        while not self.python().exists() and time.monotonic() < deadline:
            time.sleep(1)
        assert self.python().exists(), "the plugin's .venv was never built"
        return run

    def mm(self, *args: str, timeout: float = 300, stdin: str | None = None, **kw) -> Run:
        """Run `python -m memorymesh …` with the plugin's own interpreter."""
        return self.run([str(self.python()), "-m", "memorymesh", *args], timeout=timeout, stdin=stdin,
                        label="memorymesh-" + args[0], **kw)

    def mm_store(self, subject: str, attribute: str, value: str, **op: Any) -> dict[str, Any]:
        """Seed one fact straight into the DB with the plugin's own code (no Claude call)."""
        return self.seed([{"action": "add", "subject": subject, "attribute": attribute, "value": value, **op}])[0]

    def seed(self, ops: list[dict[str, Any]], code: str | None = None) -> list[dict[str, Any]]:
        code = code or (
            "import json, sys\n"
            "from memorymesh import paths\n"
            "from memorymesh.db import MemoryDB\n"
            "db = MemoryDB(paths.personal_db())\n"
            "print(json.dumps([db.apply_op(o) for o in json.loads(sys.stdin.read())]))\n"
            "db.close()\n"
        )
        run = self.run([str(self.python()), "-c", code], stdin=json.dumps(ops), label="seed")
        assert run.rc == 0, run.stderr[-1500:]
        return json.loads(run.stdout)

    def query(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call a MemoryDB method (e.g. as_of) with the plugin's own code and return its JSON result."""
        code = (
            "import json, sys\n"
            "from memorymesh import paths\n"
            "from memorymesh.db import MemoryDB\n"
            "m, a, k = json.loads(sys.stdin.read())\n"
            "db = MemoryDB(paths.personal_db())\n"
            "print(json.dumps(getattr(db, m)(*a, **k), default=str))\n"
            "db.close()\n"
        )
        run = self.run([str(self.python()), "-c", code], stdin=json.dumps([method, args, kwargs]), label="query")
        assert run.rc == 0, run.stderr[-1500:]
        return json.loads(run.stdout)

    # ---- database ----------------------------------------------------------------------------
    def rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        if not self.db.exists():
            return []
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, params).fetchall()]
        finally:
            con.close()

    def live(self, subject: str | None = None, attribute: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memories WHERE retired_at IS NULL"
        args: list[str] = []
        if subject:
            sql += " AND subject = ?"
            args.append(subject)
        if attribute:
            sql += " AND attribute = ?"
            args.append(attribute)
        return self.rows(sql, tuple(args))

    def find_value(self, needle: str, statuses: tuple[str, ...] = ("active", "stale", "disputed")) -> list[dict[str, Any]]:
        marks = ",".join("?" * len(statuses))
        return self.rows(
            f"SELECT * FROM memories WHERE retired_at IS NULL AND status IN ({marks}) AND lower(value) LIKE ?",
            (*statuses, f"%{needle.lower()}%"),
        )

    def wait_for(self, check, what: str, timeout: float = WORKER_TIMEOUT, every: float = 2.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = check()
            except sqlite3.OperationalError:
                last = None
            if last:
                return last
            time.sleep(every)
        raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")

    # ---- processes ---------------------------------------------------------------------------
    def own_processes(self, pattern: str = "memorymesh") -> list[str]:
        """Live processes started for this box whose command line mentions `pattern`."""
        found = []
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                cmd = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                environ = (proc / "environ").read_bytes()
                state = (proc / "stat").read_text().split(") ", 1)[1][:1]
            except OSError:
                continue
            if state == "Z" or pattern not in cmd or f"E2E_BOX={self.name}".encode() not in environ:
                continue
            found.append(f"{proc.name} {cmd}")
        return found

    def wait_idle(self, timeout: float = WORKER_TIMEOUT) -> None:
        """Wait for background MemoryMesh workers (Stop worker, sync) of this box to finish."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.own_processes("memorymesh"):
                return
            time.sleep(1)
        raise AssertionError(f"MemoryMesh processes still running after {timeout:.0f}s: {self.own_processes()}")

    def save_db(self) -> None:
        if self.db.exists():
            con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=30)
            try:
                dest = sqlite3.connect(self.logs / "memory.db")
                con.backup(dest)
                dest.close()
            except sqlite3.DatabaseError:
                shutil.copy2(self.db, self.logs / "memory.db.raw")
            finally:
                con.close()

    def save_transcripts(self) -> None:
        src = self.config / "projects"
        if src.exists():
            shutil.copytree(src, self.logs / "transcripts", dirs_exist_ok=True)
