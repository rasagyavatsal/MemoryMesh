#!/usr/bin/env python3
"""Validate Conventional Commits v1.0.0 messages for git hooks and CI."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore", "revert")
SUBJECT_RE = re.compile(
    rf"^(?:{'|'.join(TYPES)})(?:\([a-z0-9._/-]+\))?!?: [^\s].*$"
)
MAX_SUBJECT_LEN = 100


def validate_message(message: str, *, allow_merge: bool = False) -> list[str]:
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    if not lines or not lines[0].strip():
        return ["commit message must not be empty"]
    subject = lines[0].rstrip()
    if allow_merge and subject.startswith(("Merge ", "Revert \"")):
        return []
    errors: list[str] = []
    if not SUBJECT_RE.match(subject):
        errors.append(
            f"subject {subject!r} does not match '<type>[optional scope]: <description>' "
            f"with lowercase type in {{{', '.join(TYPES)}}}"
        )
    if len(subject) > MAX_SUBJECT_LEN:
        errors.append(f"subject is {len(subject)} chars (max {MAX_SUBJECT_LEN})")
    if len(lines) > 1 and lines[1].strip():
        errors.append("second line must be blank between subject and body")
    return errors


def check_range(rev_range: str) -> int:
    revs = subprocess.check_output(["git", "rev-list", rev_range], text=True).splitlines()
    failed = 0
    for rev in revs:
        msg = subprocess.check_output(["git", "log", "-1", "--format=%B", rev], text=True)
        if errs := validate_message(msg, allow_merge=True):
            failed += 1
            print(f"{rev[:10]}: {'; '.join(errs)}", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check Conventional Commits v1.0.0 messages.")
    p.add_argument("path", nargs="?", help="Path to commit message file (for commit-msg hook).")
    p.add_argument("--range", dest="rev_range", help="Git revision range to validate (for CI).")
    args = p.parse_args(argv)
    if args.rev_range:
        return check_range(args.rev_range)
    if not args.path:
        p.error("provide a commit message file path or --range")
    msg = Path(args.path).read_text(encoding="utf-8")
    if errs := validate_message(msg):
        for err in errs:
            print(f"commit-msg: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
