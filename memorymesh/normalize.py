"""Normalisation: deciding when two claims talk about the same thing.

Conflict detection is only as good as matching. "Server A", "server-a" and
"server_a" must land in the same slot, and "Python 3.12" must equal "3.12"
for the attribute ``python_version``. Everything here is deterministic and
rule-based so the core works offline and its behaviour is easy to explain.

Values are compared as *token lists*, never as floats: "3.10" and "3.1" are
different Python versions, and float("3.10") == float("3.1") would hide that.
The one exception is a value that is plainly a quantity with a unit, such as
"16GB" or "30 s": it is compared by exact amount, so "16384 MB" equals "16GB".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal
from difflib import SequenceMatcher
from itertools import permutations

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


#: Units of a quantity: name -> (dimension, size in the dimension's smallest unit listed here).
#: Byte sizes are 1024-based whether written GB or GiB, as memory sizes and most operating
#: system tools mean them, so "16GB" == "16384 MB" == "16 GiB". A unit that could mean two
#: things ("m": minutes or metres) is not listed, so it is never converted.
_BYTE_UNITS = {"b": 0, "byte": 0, "bytes": 0, "kb": 1, "kib": 1, "mb": 2, "mib": 2,
               "gb": 3, "gib": 3, "tb": 4, "tib": 4, "pb": 5, "pib": 5}
UNITS: dict[str, tuple[str, int]] = {name: ("bytes", 1024 ** p) for name, p in _BYTE_UNITS.items()}
for _names, _ms in ((("ms", "msec", "msecs", "millisecond", "milliseconds"), 1),
                    (("s", "sec", "secs", "second", "seconds"), 1000),
                    (("min", "mins", "minute", "minutes"), 60_000),
                    (("h", "hr", "hrs", "hour", "hours"), 3_600_000),
                    (("d", "day", "days"), 86_400_000),
                    (("w", "wk", "wks", "week", "weeks"), 604_800_000)):
    UNITS.update({n: ("duration", _ms) for n in _names})
UNITS.update({"hz": ("frequency", 1), "khz": ("frequency", 10 ** 3),
              "mhz": ("frequency", 10 ** 6), "ghz": ("frequency", 10 ** 9)})

#: Bits, 1000-based as network speeds and link sizes are. Spelled with a capital prefix and
#: a small b ("Gb"), or "gbit"; matched before ``UNITS`` because they differ only in case.
BIT_UNITS = {f"{p}b": ("bits", 1000 ** i) for i, p in enumerate("KMGTP", 1)}
UNITS.update({"bit": ("bits", 1), "bits": ("bits", 1)})
UNITS.update({f"{p}bit": ("bits", 1000 ** i) for i, p in enumerate("kmgtp", 1)})

#: The names a quantity is written back in, largest unit first.
_CANONICAL_UNITS = {
    "bytes": [("pb", 1024 ** 5), ("tb", 1024 ** 4), ("gb", 1024 ** 3), ("mb", 1024 ** 2),
              ("kb", 1024), ("b", 1)],
    "duration": [("w", 604_800_000), ("d", 86_400_000), ("h", 3_600_000), ("min", 60_000),
                 ("s", 1000), ("ms", 1)],
    "bits": [("pbit", 1000 ** 5), ("tbit", 1000 ** 4), ("gbit", 1000 ** 3), ("mbit", 1000 ** 2),
             ("kbit", 1000), ("bit", 1)],
    "frequency": [("ghz", 10 ** 9), ("mhz", 10 ** 6), ("khz", 10 ** 3), ("hz", 1)],
}

_QUANTITY_TOKEN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?|[a-z]+", re.IGNORECASE)


def quantity(value: str, attribute_norm: str = "") -> tuple[str, str] | None:
    """The comparison form of a value that is one quantity with a known unit, else None.

    Only a value that is a number and a unit and nothing else counts ("16GB",
    "16,384 MB", "1.5 h"), apart from words of the attribute's own name ("memory:
    16GB" for ``memory``). The quantity is written in the largest unit that keeps
    it a whole number, so equal amounts compare equal however they were stated:
    "16384 MB" and "16 GiB" both become ("gb", "16"), "90 min" and "1.5 h" ("min", "90").
    """
    text = str(value).strip()
    attr_words = {w for w in attribute_norm.split("_") if len(w) >= 3}
    tokens = [t for t in _QUANTITY_TOKEN.findall(text) if t.lower() not in attr_words]
    rest = _QUANTITY_TOKEN.sub(" ", text)
    if len(tokens) != 2 or not tokens[0][0].isdigit() or rest.strip(" :"):
        return None
    number, unit = tokens
    # "Gb" is gigabits, so case decides it before the case-blind lookup reads it as "GB".
    dim = BIT_UNITS.get(unit) or UNITS.get(unit.lower())
    if dim is None:
        return None
    dimension, size = dim
    amount = Decimal(number.replace(",", "")) * size
    for name, factor in _CANONICAL_UNITS[dimension]:
        if amount >= factor and amount % factor == 0:
            return name, str(amount // factor)
    smallest, factor = _CANONICAL_UNITS[dimension][-1]
    return smallest, format((amount / factor).normalize(), "f")


def normalize_value(value: str | None, attribute_norm: str = "") -> str:
    """The form a value is compared in. The value itself is stored and shown as it was stated.

    A quantity with a unit is compared by amount ("16GB" == "16384 MB", see
    ``quantity``); anything else by its tokens (``value_tokens``).
    """
    if value is not None and (q := quantity(value, attribute_norm)):
        unit, amount = q
        return " ".join(re.findall(r"[0-9]+", amount) + [unit])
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


def _value_shape(value: str, attribute_norm: str) -> str:
    """What kind of value it is for an attribute, roughly: a quantity's dimension, a number,
    words, or a mix. Words naming the attribute don't count, so "Python 3.12" is a number
    for ``python_version``."""
    if q := quantity(value, attribute_norm):
        return (BIT_UNITS.get(q[0]) or UNITS[q[0]])[0]
    tokens = value_tokens(value, attribute_norm)
    digits = sum(t.isdigit() for t in tokens)
    return "number" if digits == len(tokens) else "words" if not digits else "mixed"


def similar_attributes(attribute_norm: str, value: str | None, known: Iterable[str],
                       limit: int = 3, elsewhere: dict[str, list[str]] | None = None) -> list[str]:
    """Known attribute names that might mean the same as a new one.

    Only a hint for a person to confirm, never applied automatically. A known
    attribute counts as similar when the names share a meaningful word
    ("python_runtime" / "python_version"), are spelled almost alike apart from
    generic words ("pyhton_version", but not "node_version" / "go_version"), or the
    new value names it ("interpreter" = "Python 3.12" -> "python_version").

    With ``elsewhere`` (each name's values, from other subjects), a shared word or
    a value naming the attribute only counts when a value of the known name looks
    like the new value, a number like a number or a size like a size: other
    subjects have many attributes, and "disk_size" = "512GB" isn't "disk_type" =
    "ssd", nor "python_path" = "/usr/bin/python3" "python_version" = "3.12".
    """
    new_words, new_core = _attribute_words(attribute_norm), _attribute_core(attribute_norm)
    value_words = _attribute_words(value or "")
    scored = []
    for k in set(known) - {attribute_norm}:
        k_words = _attribute_words(k)
        shared, in_value = new_words & k_words, value_words & k_words
        ratio = SequenceMatcher(None, new_core, _attribute_core(k)).ratio()
        if (shared or in_value) and elsewhere is not None:
            shape = _value_shape(value or "", k)
            if not any(_value_shape(v, k) == shape for v in elsewhere.get(k, [])):
                shared = in_value = set()
        if shared or in_value or ratio >= 0.8:
            scored.append((ratio + len(shared) + len(in_value), k))
    return [k for _, k in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


#: Words that name the same thing in subject names: abbreviations the generic rule
#: below doesn't catch (two letters, or not the long word's start or consonants).
SUBJECT_SYNONYMS = {"k8s": "kubernetes", "pg": "postgres", "postgresql": "postgres",
                    "db": "database", "prd": "prod", "production": "prod",
                    "stg": "staging", "stage": "staging"}


def _subject_tokens(name: str) -> list[str]:
    """'srv-a' -> ['srv', 'a']; 'db01' -> ['db', '1']: letters and numbers apart, numbers by value."""
    out = []
    for part in name.split("-"):
        part = SUBJECT_SYNONYMS.get(part, part)
        out += [str(int(t)) if t.isdigit() else SUBJECT_SYNONYMS.get(t, t)
                for t in re.findall(r"[0-9]+|[a-z]+", part)]
    return out


def _abbreviates(short: str, long: str) -> bool:
    """'prod' / 'production', 'srv' / 'server', 'mgmt' / 'management', but not 'api' / 'application'.

    The short form is at least three letters and two shorter than the long word, and
    either starts it or is its first letter and consonants in order: the usual ways a
    word is cut short. 'cat' is not 'cart', a word one letter off.
    """
    if len(short) < 3 or len(long) < len(short) + 2 or short[0] != long[0]:
        return False
    if long.startswith(short):
        return True
    rest = iter(long)
    return not set(short[1:]) & set("aeiou") and all(c in rest for c in short)


def _token_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.isdigit() or b.isdigit():
        return False  # server-1 and server-2 are two servers
    short, long = sorted((a, b), key=len)
    if _abbreviates(short, long):
        return True
    # A typo, in words long enough that one letter doesn't make another word ("api" / "app").
    return len(short) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.85


def _initials(short: str, words: list[str]) -> bool:
    """'lb' for ['load', 'balancer']."""
    return (len(words) >= 2 and all(w.isalpha() for w in words)
            and short == "".join(w[0] for w in words))


def _aligned(a: list[str], b: list[str]) -> bool:
    """Do the token lists name the same thing word for word, in this order?

    Each token pairs with one on the other side (equal, abbreviated or misspelt), or
    a token stands for the initials of several ('lb' / 'load-balancer'). Every token
    must be paired, so 'shop-db' is not 'shop'.
    """
    if not a or not b:
        return not a and not b
    if _token_match(a[0], b[0]) and _aligned(a[1:], b[1:]):
        return True
    for x, y in ((a, b), (b, a)):
        for n in range(2, len(y) + 1):
            if _initials(x[0], y[:n]) and _aligned(x[1:], y[n:]):
                return True
    return False


def _subjects_alike(new: str, known: str) -> bool:
    a, b = _subject_tokens(new), _subject_tokens(known)
    if a == b or new.replace("-", "") == known.replace("-", ""):
        return True  # 'server-01' / 'server-1', 'shopdb' / 'shop-db'
    if _aligned(a, b):
        return True
    # The same words in another order: 'db-prod' / 'prod-db'.
    return len(a) == len(b) and len(a) <= 4 and any(_aligned(list(p), b) for p in permutations(a))


def similar_subjects(subject_norm: str, known: Iterable[str], limit: int = 3) -> list[str]:
    """Known subject names (unscoped slugs) that might name the same thing as a new one.

    Only a hint for a person to confirm. Every word of one name must stand for a
    word of the other: the same word, an abbreviation of it ("srv-a" / "server-a",
    "db" / "database"), initials ("lb" / "load-balancer"), a typo in a longer word
    ("billing-servce"), or the same words in another order ("db-prod" / "prod-db").
    Numbers and single letters must be equal, so "server-a" is not "server-b", and a
    name with a word the other lacks is something else: "shop-db" is not "shop".
    """
    scored = []
    for k in set(known) - {subject_norm}:
        if _subjects_alike(subject_norm, k):
            scored.append((SequenceMatcher(None, subject_norm, k).ratio(), k))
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
