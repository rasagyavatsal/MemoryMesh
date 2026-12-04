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
from difflib import SequenceMatcher
from typing import Iterable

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


def normalize_project(project: str | None) -> str:
    return slug(project or "")


def scoped(subject_norm: str, project_norm: str) -> str:
    """The slot name of a subject in a project: 'client-api/api'; global subjects stay as they are.

    Slugs never contain '/', so a scoped name can't collide with a subject
    someone typed, and the same name in two projects is two slots.
    """
    return f"{project_norm}/{subject_norm}" if project_norm else subject_norm


def split_scope(subject_norm: str) -> tuple[str, str]:
    """'client-api/api' -> ('client-api', 'api'); 'laptop' -> ('', 'laptop')."""
    project, _, subject = subject_norm.rpartition("/")
    return project, subject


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


#: Words too common in attribute names to suggest two attributes are the same.
GENERIC_ATTRIBUTE_WORDS = {"version", "name", "id", "date", "day", "time", "count", "status",
                           "type", "url", "number", "level", "value"}


def _attribute_words(text: str) -> set[str]:
    words = {w[:-1] if len(w) > 3 and w.endswith("s") else w
             for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 3}
    return words - GENERIC_ATTRIBUTE_WORDS


def _attribute_core(name: str) -> str:
    """The name without its generic words ("node_version" -> "node"), to compare spelling on.

    Otherwise every pair of "<tool>_version" names looks alike, since the shared
    suffix is most of their letters. A name made only of generic words is kept whole.
    """
    words = [w for w in name.split("_")
             if w not in GENERIC_ATTRIBUTE_WORDS and w.removesuffix("s") not in GENERIC_ATTRIBUTE_WORDS]
    return "_".join(words) or name


def similar_attributes(attribute_norm: str, value: str | None, known: Iterable[str],
                       limit: int = 3) -> list[str]:
    """Known attribute names that might mean the same as a new one.

    Only a hint for a person to confirm, never applied automatically. A known
    attribute counts as similar when the names share a meaningful word
    ("python_runtime" / "python_version"), are spelled almost alike apart from
    generic words ("pyhton_version", but not "node_version" / "go_version"), or the
    new value names it ("interpreter" = "Python 3.12" -> "python_version").
    """
    new_words, new_core = _attribute_words(attribute_norm), _attribute_core(attribute_norm)
    value_words = _attribute_words(value or "")
    scored = []
    for k in set(known) - {attribute_norm}:
        k_words = _attribute_words(k)
        shared, in_value = new_words & k_words, value_words & k_words
        ratio = SequenceMatcher(None, new_core, _attribute_core(k)).ratio()
        if shared or in_value or ratio >= 0.8:
            scored.append((ratio + len(shared) + len(in_value), k))
    return [k for _, k in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


#: Words that qualify a value instead of adding detail to it: "3.12 (rolled back)" says
#: 3.12 is gone, not which 3.12 it is. "no" and "disabled" arrive here as "false".
QUALIFIER_WORDS = {
    "not", "no", "false", "never", "except", "excluding", "without", "but", "instead",
    "rolled", "back", "rollback", "reverted", "revert", "longer", "former", "formerly",
    "previously", "old", "deprecated", "removed", "dropped", "retired", "unsupported",
    "planned", "plan", "scheduled", "proposed", "pending", "tentative", "maybe", "until",
    "cancelled", "canceled", "draft", "alpha", "beta", "rc",
}


def refines(specific_norm: str, general_norm: str) -> bool:
    """True if ``specific`` is a strictly more detailed form of ``general``.

    ``specific`` must start with the tokens of ``general``, and every extra token
    must add detail of the same kind: "3 12 4" refines "3 12" (another version
    component), "us east 1" refines "us east" and "europe lisbon" refines
    "europe" (a narrower place). A word after a number is not more of the same
    kind, unless it is a one-letter zone suffix ("us east 1 b"), and a qualifier
    word ("3 12 rolled back", "postgres deprecated") makes a different value.
    "3 12" does NOT refine "3 1" (tokens are whole numbers, not characters).
    """
    s, g = specific_norm.split(), general_norm.split()
    if not (len(s) > len(g) and s[: len(g)] == g):
        return False
    prev = g[-1] if g else ""
    for tok in s[len(g):]:
        if tok in QUALIFIER_WORDS:
            return False
        if not tok.isdigit() and prev.isdigit() and len(tok) > 1:
            return False
        prev = tok
    return True
