"""Deterministic normalisation, quantity comparison, refinement, and alias-suggestion matching."""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal
from difflib import SequenceMatcher
from itertools import permutations

ATTRIBUTE_SYNONYMS = {
    "python": "python_version", "python_ver": "python_version", "py_version": "python_version",
    "python_runtime": "python_version", "postgres": "postgres_version", "postgresql_version": "postgres_version",
    "pg_version": "postgres_version", "region": "primary_region", "oncall": "on_call",
    "on_call_lead": "on_call", "owner": "owner", "maintainer": "owner",
}
VALUE_SYNONYMS = {
    "yes": "true", "enabled": "true", "no": "false", "disabled": "false", "postgresql": "postgres", "pg": "postgres",
    "k8s": "kubernetes", "mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
    "thu": "thursday", "thur": "thursday", "thurs": "thursday", "fri": "friday", "sat": "saturday", "sun": "sunday",
}
VALUE_STOPWORDS = {"the", "a", "an", "version", "v", "is", "on", "at"}
GENERIC_ATTRIBUTE_WORDS = {"version", "name", "id", "date", "day", "time", "count", "status", "type", "url", "number", "level", "value"}
SUBJECT_SYNONYMS = {"k8s": "kubernetes", "pg": "postgres", "postgresql": "postgres", "db": "database",
                    "prd": "prod", "production": "prod", "stg": "staging", "stage": "staging"}
QUALIFIER_WORDS = set(
    "not no false never except excluding without but instead rolled back rollback reverted revert longer "
    "former formerly previously old deprecated removed dropped retired unsupported planned plan scheduled "
    "proposed pending tentative maybe until cancelled canceled draft alpha beta rc".split())

_UNIT_GROUPS = {
    "bytes": [(1024**5, ("pb", "pib")), (1024**4, ("tb", "tib")), (1024**3, ("gb", "gib")),
              (1024**2, ("mb", "mib")), (1024, ("kb", "kib")), (1, ("b", "byte", "bytes"))],
    "duration": [(604_800_000, ("w", "wk", "wks", "week", "weeks")), (86_400_000, ("d", "day", "days")),
                 (3_600_000, ("h", "hr", "hrs", "hour", "hours")), (60_000, ("min", "mins", "minute", "minutes")),
                 (1000, ("s", "sec", "secs", "second", "seconds")), (1, ("ms", "msec", "msecs", "millisecond", "milliseconds"))],
    "bits": [(1000**i, (f"{p}bit",)) for i, p in reversed(list(enumerate("kmgtp", 1)))] + [(1, ("bit", "bits"))],
    "frequency": [(10**9, ("ghz",)), (10**6, ("mhz",)), (10**3, ("khz",)), (1, ("hz",))],
}
UNITS: dict[str, tuple[str, int]] = {n: (d, f) for d, grp in _UNIT_GROUPS.items() for f, ns in grp for n in ns}
BIT_UNITS = {f"{p}b": ("bits", 1000**i) for i, p in enumerate("KMGTP", 1)}
_CANONICAL_UNITS = {d: [(ns[0], f) for f, ns in grp] for d, grp in _UNIT_GROUPS.items()}
_QUANTITY_TOKEN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?|[a-z]+", re.I)

slug = lambda text: re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
normalize_project = normalize_context = lambda text: slug(text or "")
normalize_subject = lambda subject, aliases=None: (aliases or {}).get(s := slug(subject), s)
scoped = lambda s, p: f"{p}/{s}" if p else s
split_scope = lambda s: (s.rpartition("/")[0], s.rpartition("/")[2])
same_value = lambda a, b: a == b


def normalize_attribute(attribute: str, aliases: dict[str, str] | None = None) -> str:
    a = (aliases or {}).get(raw := slug(attribute).replace("-", "_"), raw)
    return ATTRIBUTE_SYNONYMS.get(a, a)


def value_tokens(value: str | None, attribute_norm: str = "") -> list[str]:
    if value is None:
        return []
    raw = [VALUE_SYNONYMS.get(t, t) for t in re.findall(r"[0-9]+|[a-z]+", str(value).lower())]
    drop = VALUE_STOPWORDS | set(attribute_norm.split("_"))
    return [t for t in raw if t not in drop] or raw


def quantity(value: str, attribute_norm: str = "") -> tuple[str, str] | None:
    text = str(value).strip()
    attr_words = {w for w in attribute_norm.split("_") if len(w) >= 3}
    tokens = [t for t in _QUANTITY_TOKEN.findall(text) if t.lower() not in attr_words]
    if len(tokens) != 2 or not tokens[0][0].isdigit() or _QUANTITY_TOKEN.sub(" ", text).strip(" :"):
        return None
    if (dim := BIT_UNITS.get(tokens[1]) or UNITS.get(tokens[1].lower())) is None:
        return None
    dimension, size = dim
    amount = Decimal(tokens[0].replace(",", "")) * size
    for name, factor in _CANONICAL_UNITS[dimension]:
        if amount >= factor and amount % factor == 0:
            return name, str(amount // factor)
    smallest, factor = _CANONICAL_UNITS[dimension][-1]
    return smallest, format((amount / factor).normalize(), "f")


def normalize_value(value: str | None, attribute_norm: str = "") -> str:
    if value is not None and (q := quantity(value, attribute_norm)):
        return " ".join(re.findall(r"[0-9]+", q[1]) + [q[0]])
    return " ".join(value_tokens(value, attribute_norm))


def _attr_words(text: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 3} - GENERIC_ATTRIBUTE_WORDS


def _attr_core(name: str) -> str:
    return "_".join(w for w in name.split("_") if w.removesuffix("s") not in GENERIC_ATTRIBUTE_WORDS) or name


def _value_shape(value: str, attribute_norm: str) -> str:
    if q := quantity(value, attribute_norm):
        return (BIT_UNITS.get(q[0]) or UNITS[q[0]])[0]
    toks = value_tokens(value, attribute_norm)
    digits = sum(t.isdigit() for t in toks)
    return "number" if digits == len(toks) else "words" if not digits else "mixed"


def similar_attributes(attribute_norm: str, value: str | None, known: Iterable[str],
                       limit: int = 3, elsewhere: dict[str, list[str]] | None = None) -> list[str]:
    new_w, new_c, val_w = _attr_words(attribute_norm), _attr_core(attribute_norm), _attr_words(value or "")
    scored = []
    for k in set(known) - {attribute_norm}:
        kw = _attr_words(k)
        shared, in_val, ratio = new_w & kw, val_w & kw, SequenceMatcher(None, new_c, _attr_core(k)).ratio()
        if (shared or in_val) and elsewhere is not None:
            shape = _value_shape(value or "", k)
            if not any(_value_shape(v, k) == shape for v in elsewhere.get(k, [])):
                shared = in_val = set()
        if shared or in_val or ratio >= 0.8:
            scored.append((ratio + len(shared) + len(in_val), k))
    return [k for _, k in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


def _token_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.isdigit() or b.isdigit():
        return False
    short, long = sorted((a, b), key=len)
    if len(short) >= 3 and len(long) >= len(short) + 2 and short[0] == long[0]:
        it = iter(long)
        if long.startswith(short) or (not set(short[1:]) & set("aeiou") and all(c in it for c in short)):
            return True
    return len(short) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.85


def _aligned(a: list[str], b: list[str]) -> bool:
    if not a or not b:
        return not a and not b
    if _token_match(a[0], b[0]) and _aligned(a[1:], b[1:]):
        return True
    return any(all(w.isalpha() for w in y[:n]) and x[0] == "".join(w[0] for w in y[:n]) and _aligned(x[1:], y[n:])
               for x, y in ((a, b), (b, a)) for n in range(2, len(y) + 1))


def similar_subjects(subject_norm: str, known: Iterable[str], limit: int = 3) -> list[str]:
    toks = lambda s: [str(int(t)) if t.isdigit() else SUBJECT_SYNONYMS.get(t, t)
                      for part in s.split("-") for t in re.findall(r"[0-9]+|[a-z]+", SUBJECT_SYNONYMS.get(part, part))]
    a = toks(subject_norm)
    alike = lambda k, b: a == b or subject_norm.replace("-", "") == k.replace("-", "") or _aligned(a, b) or (
        len(a) == len(b) <= 4 and any(_aligned(list(p), b) for p in permutations(a)))
    scored = [(SequenceMatcher(None, subject_norm, k).ratio(), k) for k in set(known) - {subject_norm} if alike(k, toks(k))]
    return [k for _, k in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


def refines(specific_norm: str, general_norm: str) -> bool:
    s, g = specific_norm.split(), general_norm.split()
    if not (len(s) > len(g) and s[:len(g)] == g):
        return False
    prev = g[-1] if g else ""
    for tok in s[len(g):]:
        if tok in QUALIFIER_WORDS or (not tok.isdigit() and prev.isdigit() and len(tok) > 1):
            return False
        prev = tok
    return True
