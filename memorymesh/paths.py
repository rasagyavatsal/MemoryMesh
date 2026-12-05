"""Database paths, project detection, and file-fingerprint helpers."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable
from pathlib import Path


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def home() -> Path:
    return Path(os.environ.get("MEMORYMESH_HOME") or "~/.memorymesh").expanduser()


def default_personal_db() -> str:
    return str(home() / "memory.db")


def personal_db() -> str:
    if path := os.environ.get("MEMORYMESH_DB"):
        return path
    home().mkdir(parents=True, exist_ok=True)
    return default_personal_db()


def same_file(a: str, b: str) -> bool:
    return ":memory:" not in (a, b) and Path(a).expanduser().resolve() == Path(b).expanduser().resolve()


def is_personal(db: str) -> bool:
    return same_file(db, default_personal_db())


def detect_project(folder: str | None = None) -> str:
    start = folder or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        path = Path(start).expanduser().resolve()
    except OSError:
        return ""
    path = next((p for p in (path, *path.parents) if (p / ".git").exists()), path)
    return "" if path in (Path.home().resolve(), Path(path.anchor)) else _slug(path.name)


def resolve(path: str, base: str | None = None) -> str:
    p = Path(path).expanduser()
    return str((p if p.is_absolute() else Path(base or os.getcwd()) / p).resolve())


def fingerprint(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return None


def latest_reads(sources: Iterable[dict]) -> dict[str, str | None]:
    reads = sorted((s for s in sources if s.get("file")), key=lambda s: s.get("learned_at") or "")
    return {s["file"]: s.get("file_sha256") for s in reads}
