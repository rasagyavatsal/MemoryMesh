"""Where MemoryMesh keeps its files, and which project the agent is working in.

One personal memory lives in the home folder and follows the person across
every project. The demo lives in a database of its own, so it never fills a
real memory.

Environment:
    MEMORYMESH_HOME   folder for MemoryMesh's files (default: ~/.memorymesh)
    MEMORYMESH_DB     the personal memory (default: $MEMORYMESH_HOME/memory.db)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from .normalize import slug


def home() -> Path:
    return Path(os.environ.get("MEMORYMESH_HOME") or "~/.memorymesh").expanduser()


def default_personal_db() -> str:
    return str(home() / "memory.db")


def personal_db() -> str:
    """The personal memory: ``MEMORYMESH_DB`` if set, else the default. Its folder is created."""
    path = os.environ.get("MEMORYMESH_DB")
    if path:
        return path
    home().mkdir(parents=True, exist_ok=True)
    return default_personal_db()


def is_personal(db: str) -> bool:
    """Is ``db`` the personal memory in the home folder? The demo must never go there."""
    return same_file(db, default_personal_db())


def demo_db() -> str:
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder / "demo.db")


def same_file(a: str, b: str) -> bool:
    if ":memory:" in (a, b):
        return False
    return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()


def detect_project(folder: Optional[str] = None) -> str:
    """The project an agent works in: the git repository's folder name, else the folder's name.

    Facts about a project are kept apart from the same names in other
    projects. The home folder and the filesystem root are no project, so
    what is said there is about the person.
    """
    start = folder or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        path = Path(start).expanduser().resolve()
    except OSError:
        return ""
    for p in (path, *path.parents):
        if (p / ".git").exists():
            path = p
            break
    if path == Path.home().resolve() or path == Path(path.anchor):
        return ""
    return slug(path.name)
