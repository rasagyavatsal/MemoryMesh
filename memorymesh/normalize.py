"""Normalisation: deciding when two claims talk about the same thing.

Conflict detection is only as good as matching. "Server A", "server-a" and
"server_a" must land in the same slot, and "Python 3.12" must equal "3.12"
for the attribute ``python_version``. Everything here is deterministic and
rule-based so the core works offline and its behaviour is easy to explain.

Values are compared as *token lists*, never as floats: "3.10" and "3.1" are
different Python versions, and float("3.10") == float("3.1") would hide that.
"""

from __future__ import annotations

import re

# Attribute synonyms -> canonical attribute name. Extend freely; the memory
# also accepts runtime aliases (see MemoryMesh.add_alias).
ATTRIBUTE_SYNONYMS = {
    "python": "python_version",
    "python_ver": "python_version",
    "py_version": "python_version",
    "python_runtime": "python_version",
    "postgres": "postgres_version",
    "postgresql_version": "postgres_version",
    "pg_version": "postgres_version",
    "region": "primary_region",
    "oncall": "on_call",
    "on_call_lead": "on_call",
    "owner": "owner",
    "maintainer": "owner",
}

# Value synonyms, applied after tokenising.
VALUE_SYNONYMS = {
    "yes": "true", "enabled": "true",
    "no": "false", "disabled": "false",
    "postgresql": "postgres", "pg": "postgres",
    "k8s": "kubernetes",
    "mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
    "thu": "thursday", "thur": "thursday", "thurs": "thursday",
    "fri": "friday", "sat": "saturday", "sun": "sunday",
}

# Filler words that never change the meaning of a value.
VALUE_STOPWORDS = {"the", "a", "an", "version", "v", "is", "on", "at"}


def slug(text: str) -> str:
    """'Server A' / 'server_a' / 'SERVER-A' -> 'server-a'."""
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def normalize_subject(subject: str, aliases: dict[str, str] | None = None) -> str:
    s = slug(subject)
    return (aliases or {}).get(s, s)


def normalize_attribute(attribute: str, aliases: dict[str, str] | None = None) -> str:
    a = slug(attribute).replace("-", "_")
    a = (aliases or {}).get(a, a)
    return ATTRIBUTE_SYNONYMS.get(a, a)


def normalize_context(context: str | None) -> str:
    return slug(context or "")


def value_tokens(value: str | None, attribute_norm: str = "") -> list[str]:
    """Split a value into comparable tokens.

    Digits and letters are separated ("16GB" -> ["16", "gb"]), synonyms are
    mapped, filler words dropped, and words that merely repeat the attribute
    name are removed (for ``python_version``, "Python 3.12" -> ["3", "12"]).
    """
    if value is None:
        return []
    raw = re.findall(r"[0-9]+|[a-z]+", str(value).lower())
    attr_words = set(attribute_norm.split("_"))
    out = []
    for tok in raw:
        tok = VALUE_SYNONYMS.get(tok, tok)
        if tok in VALUE_STOPWORDS or tok in attr_words:
            continue
        out.append(tok)
    # If stripping removed everything (e.g. the value *was* the attribute word),
    # fall back to the raw tokens so we never compare empty lists.
    return out or [VALUE_SYNONYMS.get(t, t) for t in raw]


def normalize_value(value: str | None, attribute_norm: str = "") -> str:
    return " ".join(value_tokens(value, attribute_norm))


def same_value(a_norm: str, b_norm: str) -> bool:
    return a_norm == b_norm


def refines(specific_norm: str, general_norm: str) -> bool:
    """True if ``specific`` is a strictly more detailed form of ``general``.

    Token-prefix rule: "3 12 4" refines "3 12"; "postgres 15" refines "postgres".
    "3 12" does NOT refine "3 1" (tokens are whole numbers, not characters).
    """
    s, g = specific_norm.split(), general_norm.split()
    return len(s) > len(g) and s[: len(g)] == g
