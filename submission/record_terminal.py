"""Record a real Claude Code session with the MemoryMesh plugin, on a separate demo memory, as an asciicast.

Claude Code runs in a pseudo-terminal in a throwaway folder; MEMORYMESH_HOME points at a fresh demo memory and
background session sync is off, so the recording never touches personal memory. Render with render_terminal.py.
Run: uv run python submission/record_terminal.py OUT.cast WORKDIR
"""

import codecs
import fcntl
import json
import os
import pty
import select
import shutil
import struct
import sys
import tempfile
import termios
import time
from pathlib import Path

COLS, ROWS = 110, 32
MM_TOOLS = ["search_memory", "update_memory", "inspect_memory"]


class Term:
    def __init__(self, argv: list[str], cwd: str, env: dict[str, str], cast: list):
        self.cast, self.t0 = cast, cast[0]["t0"]
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.buf = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.last = time.time()

    def pump(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                try:
                    data = self.decoder.decode(os.read(self.fd, 65536))
                except OSError:
                    return
                if not data:
                    return
                self.cast.append([round(time.time() - self.t0, 3), "o", data])
                self.buf = (self.buf + data)[-200_000:]
                self.last = time.time()

    def idle(self, quiet: float, timeout: float) -> None:
        end = time.time() + timeout
        self.last = time.time()
        while time.time() < end:
            self.pump(0.2)
            if time.time() - self.last >= quiet:
                return

    def type(self, text: str, delay: float = 0.035) -> None:
        for ch in text:
            os.write(self.fd, ch.encode())
            self.pump(delay)

    def enter(self) -> None:
        os.write(self.fd, b"\r")
        self.pump(0.3)

    def close(self) -> None:
        try:
            os.kill(self.pid, 15)
        except OSError:
            pass
        self.pump(1)


def session(cast: list, workdir: str, env: dict[str, str], prompts: list[str]) -> None:
    claude = shutil.which("claude") or "claude"
    allowed = ",".join(f"mcp__plugin_memorymesh_memorymesh__{t}" for t in MM_TOOLS)
    term = Term([claude, "--allowedTools", allowed, "--disallowedTools", "Bash,Edit,Write"], workdir, env, cast)
    term.idle(quiet=3, timeout=40)
    for text in prompts:
        term.type(text)
        term.pump(0.6)
        term.enter()
        term.idle(quiet=12, timeout=240)  # reply, Stop hook and any follow-up note
    term.type("/exit")
    term.pump(0.5)
    term.enter()
    term.close()


def main(out: str, workdir: str) -> None:
    home = tempfile.mkdtemp(prefix="mm-demo-home-")
    # Start from a clean environment, as a fresh terminal would (no variables from a parent Claude session).
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "MEMORYMESH"))}
    env = {**base, "MEMORYMESH_HOME": home, "MEMORYMESH_NO_BG_SYNC": "1", "TERM": "xterm-256color",
           "COLUMNS": str(COLS), "LINES": str(ROWS)}
    Path(workdir).mkdir(parents=True, exist_ok=True)
    cast: list = [{"version": 2, "width": COLS, "height": ROWS, "t0": time.time()}]

    session(cast, workdir, env, [
        "Server A has run Python 3.10 since June, and the payments-app tests pass on it.",
        "Update: we migrated Server A to Python 3.12 today.",
    ])
    cast.append([round(time.time() - cast[0]["t0"], 3), "m", "new-session"])
    time.sleep(25)  # let the background save of the last turn finish
    session(cast, workdir, env, [
        "Which Python does Server A run now, and can I trust the payments-app test result?",
    ])

    header = {k: v for k, v in cast[0].items() if k != "t0"}
    with open(out, "w", encoding="utf-8") as f:
        f.write(json.dumps(header) + "\n")
        for ev in cast[1:]:
            f.write(json.dumps(ev) + "\n")
    print(out, "memory:", home)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
