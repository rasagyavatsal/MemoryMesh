"""Facts read from a file, and whether that file has changed since.

Many project facts live in a file: a port in docker-compose.yml, a Python
version in .python-version. A fact stored with ``from_file`` keeps the file's
path and a SHA-256 hash of its bytes among its sources. ``MemoryMesh.check_files``
hashes the file again, and when it differs or is gone the fact is marked stale,
like a fact whose dependency changed. Reading the file again and storing the
value with ``from_file`` records the new hash and makes the fact current again.

The hash covers the whole file, so any edit to it asks for the facts read from
it to be re-confirmed, even facts on lines that didn't change. A stale fact
only costs a second look; a missed change would leave a wrong answer.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable, Optional


def resolve(path: str, base: Optional[str] = None) -> str:
    """The absolute path of ``path``; a relative one is taken from ``base`` (default: here)."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(base or os.getcwd()) / p
    return str(p.resolve())


def fingerprint(path: str) -> Optional[str]:
    """SHA-256 of the file's bytes, or None when it can't be read (gone, a folder, no access)."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def latest_reads(sources: Iterable[dict]) -> dict[str, Optional[str]]:
    """For each file a belief was read from, the hash its latest read recorded."""
    reads = sorted((s for s in sources if s.get("file")), key=lambda s: s.get("learned_at") or "")
    return {s["file"]: s.get("file_sha256") for s in reads}
