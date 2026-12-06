"""Drives the real Claude Desktop Linux app through the AT-SPI accessibility tree and xdotool.

Nothing here clicks a permission dialog or signs in: those are the user's to do in setup mode.
When the UI is not what the driver expects it raises `UIChanged`, and the test fails with a
screenshot and an accessibility dump instead of guessing.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pyatspi

ARTIFACTS = Path(os.environ.get("E2E_ARTIFACTS", "/artifacts"))
APP_NAME = re.compile(r"claude", re.I)
PERMISSION = re.compile(r"\b(allow once|always allow|allow for this chat|deny)\b", re.I)
SIGN_IN = re.compile(r"^(continue with google|continue with email|get started)$|^sign in or create an account", re.I)


class UIChanged(AssertionError):
    pass


def screenshot(name: str) -> Path:
    out = ARTIFACTS / "screens" / f"{re.sub(r'[^A-Za-z0-9_.-]+', '-', name)}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["import", "-window", "root", str(out)], timeout=30, check=False)
    return out


def _children(node):
    try:
        return [node.getChildAtIndex(i) for i in range(node.childCount)]
    except Exception:
        return []


def walk(node, limit: int = 30000):
    stack, seen = [node], 0
    while stack and seen < limit:
        cur = stack.pop()
        if cur is None:
            continue
        seen += 1
        yield cur
        stack.extend(reversed(_children(cur)))


def _role(node) -> str:
    try:
        return node.getRoleName()
    except Exception:
        return "?"


def _name(node) -> str:
    try:
        return node.name or ""
    except Exception:
        return ""


def _text(node) -> str:
    try:
        return node.queryText().getText(0, -1)
    except Exception:
        return ""


def _states(node) -> set:
    try:
        return set(node.getState().getStates())
    except Exception:
        return set()


def find_app(timeout: float = 90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        desktop = pyatspi.Registry.getDesktop(0)
        for app in _children(desktop):
            if APP_NAME.search(_name(app)) and app.childCount:
                return app
        time.sleep(1)
    raise UIChanged(f"Claude Desktop never showed up on the accessibility bus within {timeout:.0f}s")


def dump(node, name: str) -> Path:
    out = ARTIFACTS / "screens" / f"{re.sub(r'[^A-Za-z0-9_.-]+', '-', name)}.a11y.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for n in walk(node):
        text = _text(n)[:120].replace("\n", " ")
        lines.append(f"{_role(n)} | {_name(n)[:120]!r} | {text!r}")
    out.write_text("\n".join(lines))
    return out


def all_text(app) -> str:
    parts = []
    for n in walk(app):
        if t := _text(n):
            parts.append(t)
        elif nm := _name(n):
            parts.append(nm)
    return "\n".join(parts)


def _extents(node):
    try:
        e = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
        return e.x, e.y, e.width, e.height
    except Exception:
        return None


def chat_input(app, timeout: float = 30):
    """The prompt box: the lowest visible editable text field."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = []
        for n in walk(app):
            if _role(n) == "entry" and re.search(r"prompt", _name(n), re.I) and pyatspi.STATE_SHOWING in _states(n):
                return n
            st = _states(n)
            if (pyatspi.STATE_EDITABLE in st and pyatspi.STATE_SHOWING in st and not re.search(r"mail|password|search", _name(n), re.I)
                    and (ext := _extents(n)) and ext[2] > 100):
                found.append((ext[1], n))
        if found:
            return max(found, key=lambda f: f[0])[1]
        time.sleep(1)
    return None


def check_blockers(app) -> None:
    for n in walk(app):
        role, name = _role(n), _name(n)
        if role in ("push button", "button") and PERMISSION.search(name):
            raise UIChanged("Claude Desktop is asking for permission to use a MemoryMesh tool. The tests never approve "
                            "that themselves: run e2e/run.sh desktop-setup and choose 'Always allow' for MemoryMesh.")
        if role in ("push button", "button", "document web") and SIGN_IN.search(name):
            raise UIChanged("Claude Desktop is not signed in: run e2e/run.sh desktop-setup and sign in.")


def xdo(*args: str) -> None:
    subprocess.run(["xdotool", *args], check=True, timeout=60)


def focus(node) -> None:
    try:
        node.queryComponent().grabFocus()
    except Exception:
        pass
    if ext := _extents(node):
        x, y, w, h = ext
        xdo("mousemove", str(x + w // 2), str(y + h // 2), "click", "1")
    time.sleep(0.3)


def chat_mode(app, timeout: float = 90) -> None:
    """The app can open on its Code tab; the tests talk to Claude on the chat ('Claude') tab."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check_blockers(app)
        for n in walk(app):
            if _role(n) == "radio button" and _name(n) == "Claude":
                if pyatspi.STATE_CHECKED not in _states(n):
                    n.queryAction().doAction(0)
                    time.sleep(3)
                return
        time.sleep(2)
    raise UIChanged(f"could not find Claude Desktop's 'Claude' (chat) tab within {timeout:.0f}s")


def new_chat(app) -> None:
    """Open a fresh conversation through the app's own 'New' control, or its keyboard shortcut."""
    chat_mode(app)
    for n in walk(app):
        if _role(n) in ("push button", "button", "link") and re.search(r"^new$|\bnew chat\b", _name(n), re.I):
            try:
                n.queryAction().doAction(0)
            except Exception:
                focus(n)
            time.sleep(2)
            return
    xdo("key", "--clearmodifiers", "ctrl+shift+o")
    time.sleep(2)


def send(app, message: str) -> None:
    box = chat_input(app)
    if box is None:
        raise UIChanged("could not find Claude Desktop's message box")
    focus(box)
    xdo("type", "--delay", "15", "--", message)
    time.sleep(0.5)
    xdo("key", "Return")


def wait_until(app, predicate, what: str, timeout: float = 240, every: float = 2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check_blockers(app)
        if value := predicate(all_text(app)):
            return value
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


def wait_quiet(app, seconds: float = 8, timeout: float = 240) -> str:
    """Wait until the window's text stops changing (Claude finished answering)."""
    deadline = time.monotonic() + timeout
    last, since = None, time.monotonic()
    while time.monotonic() < deadline:
        check_blockers(app)
        now = all_text(app)
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since >= seconds:
            return now
        time.sleep(1)
    raise AssertionError(f"Claude Desktop kept changing for {timeout:.0f}s")
