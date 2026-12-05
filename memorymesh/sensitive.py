"""Telling a secret from an ordinary value, so the memory can refuse to store one.

A memory keeps everything it is told, in every version, so a password or an API
key stored by mistake would stay in its history (``MemoryMesh.purge`` is the way
out). It is better not to take one in at all. ``find_secret`` looks for what is
almost always a secret:

* API keys with a well-known prefix (``sk-``, ``ghp_``, ``AKIA``, ``xoxb-`` ...)
* bearer tokens and JSON Web Tokens
* private key blocks (``-----BEGIN ... PRIVATE KEY-----``)
* passwords inside a URL (``postgres://app:hunter2@db``)
* a long string that is random rather than words: mixed case and digits and
  high entropy, like a generated key
* a password, token or secret given as the value of an attribute named so
  (``password``, ``api_token``, ``client_secret``), unless the value only says
  where the secret is kept

Ordinary values that look a little random are left alone: versions, ports,
dates, UUIDs and hex digests (a file's SHA-256, a git commit), because hex and
UUIDs are never treated as random keys, and the attribute rule only takes a
single word that isn't a reference to where the secret is kept.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Optional

# Prefix, then the characters that follow it, as each issuer formats its keys.
_PREFIXED = [
    ("an Anthropic API key", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("an OpenAI-style API key", r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"),
    ("a Stripe secret key", r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("a GitHub token", r"gh[pousr]_[A-Za-z0-9]{30,}"),
    ("a GitHub token", r"github_pat_[A-Za-z0-9_]{40,}"),
    ("a GitLab token", r"glpat-[A-Za-z0-9_-]{20,}"),
    ("an AWS access key", r"(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}"),
    ("a Slack token", r"xox[abeoprs]-[A-Za-z0-9-]{10,}"),
    ("a Slack token", r"xapp-[A-Za-z0-9-]{10,}"),
    ("a Google API key", r"AIza[A-Za-z0-9_-]{35}"),
    ("a Google OAuth token", r"ya29\.[A-Za-z0-9_-]{20,}"),
    ("a Hugging Face token", r"hf_[A-Za-z0-9]{30,}"),
    ("an npm token", r"npm_[A-Za-z0-9]{36}"),
    ("a PyPI token", r"pypi-[A-Za-z0-9_-]{50,}"),
    ("a SendGrid key", r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ("a Shopify token", r"shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}"),
    ("a DigitalOcean token", r"do[opr]_v1_[a-f0-9]{64}"),
]
_PREFIXED_RE = [(what, re.compile(r"(?<![A-Za-z0-9])" + pattern)) for what, pattern in _PREFIXED]

_OTHER = [
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("a JSON Web Token", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("a bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE)),
]

# scheme://user:password@host, where the password isn't a placeholder.
_URL_PASSWORD = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:([^/\s@]+)@", re.IGNORECASE)

# Long runs of the characters keys are made of; '/' only inside, so a path splits at it
# unless it is glued to random characters.
_RUN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_HEX_OR_UUID = re.compile(r"[0-9a-fA-F-]+")
# Subresource-integrity and similar digests: 'sha512-<base64>', 'sha256:<hex>'.
_DIGEST = re.compile(r"(?:sha1|sha224|sha256|sha384|sha512|md5)[-:]", re.IGNORECASE)

# Attributes whose value is the secret itself: the last word of the name.
_SECRET_WORDS = {"password", "passwd", "pwd", "passphrase", "secret", "token", "apikey",
                 "api_key", "access_key", "secret_key", "private_key", "credentials"}
# Values that only say where a secret is kept, or stand in for one.
_REFERENCE = re.compile(
    r"^(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|<[^>]*>|\{\{.*\}\}|%[A-Za-z_]+%|[*xX.]+|"
    r"(?:op|vault|keychain|env|arn|sm|secret|gcp|azure|bw|pass)://\S*|"
    r"(?:env|vault|keychain|arn|op):\S*|[~./]\S*|none|null|unset|empty|n/?a|tbd|redacted)$",
    re.IGNORECASE)


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _is_random(text: str, run: re.Match) -> bool:
    """Whether one long run of key characters in ``text`` reads as random rather than as words."""
    start = run.start()
    if _HEX_OR_UUID.fullmatch(run.group()) or _DIGEST.search(text[max(0, start - 7):start + 7]):
        return False
    body = run.group().strip("=")
    lower = re.findall("[a-z]+", body)
    # Words in camelCase or snake_case have long lowercase runs; random characters
    # rarely put more than two lowercase letters in a row.
    return bool(lower and re.search("[A-Z]", body) and re.search("[0-9]", body)
                and sum(map(len, lower)) / len(lower) <= 2.5 and _entropy(body) >= 4.0)


def _random_run(text: str) -> bool:
    """A long string of key characters that reads as random rather than as words."""
    return any(_is_random(text, run) for run in _RUN.finditer(text))


def _secret_attribute(attribute: str) -> bool:
    words = re.sub(r"[^a-z0-9]+", "_", attribute.lower()).strip("_").split("_")
    return words[-1] in _SECRET_WORDS or "_".join(words[-2:]) in _SECRET_WORDS


def find_secret(text: Optional[str], attribute: str = "") -> Optional[str]:
    """What kind of secret ``text`` looks like ("a GitHub token"), or None for an ordinary value.

    With ``attribute``, ``text`` is that attribute's value, and a single word stored
    as a password, token or secret counts too.
    """
    if not text:
        return None
    for what, pattern in _PREFIXED_RE + _OTHER:
        if pattern.search(text):
            return what
    for password in _URL_PASSWORD.findall(text):
        if not _REFERENCE.match(password):
            return "a password inside a URL"
    if _random_run(text):
        return "a long random string, like a generated key"
    value = text.strip()
    if (attribute and _secret_attribute(attribute) and len(value) >= 4 and not re.search(r"\s", value)
            and not _REFERENCE.match(value)):
        return f"the value of '{attribute}'"
    return None


REMOVED = "[secret removed]"
_KEY_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?"
                        r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.DOTALL)


def redact(text: str) -> str:
    """``text`` with everything ``find_secret`` would flag replaced by ``REMOVED``.

    For free text read from elsewhere, such as old session transcripts, that is passed
    on to a model: the words stay, the keys, tokens and passwords in them don't.
    """
    if not text:
        return text
    text = _KEY_BLOCK.sub(REMOVED, text)
    for _, pattern in _PREFIXED_RE + _OTHER:
        text = pattern.sub(REMOVED, text)

    def password(m: re.Match) -> str:
        if _REFERENCE.match(m.group(1)):
            return m.group()
        return m.group()[:m.start(1) - m.start()] + REMOVED + "@"
    text = _URL_PASSWORD.sub(password, text)
    return _RUN.sub(lambda m: REMOVED if _is_random(text, m) else m.group(), text)


def mask(text: str) -> str:
    """Enough of a value to recognise it by, never the whole of a secret."""
    text = text.strip()
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}…{text[-2:]} ({len(text)} characters)"


class SecretRefused(ValueError):
    """A claim was turned away because it looks like it holds a secret."""


def check(value: Optional[str], attribute: str, quote: str = "", derived_from: str = "") -> None:
    """Raise ``SecretRefused`` if the value or the text given with it looks like a secret.

    The message says what was found, shows only a masked hint of it, and says what
    to store instead, so the model that sent it can correct itself.
    """
    for field, text, attr in (("value", value, attribute), ("quote", quote, ""),
                              ("derived_from", derived_from, "")):
        what = find_secret(text, attr)
        if what:
            instead = ("Store where the secret is kept instead, such as '1Password: Stripe live "
                       "key' or 'the STRIPE_KEY environment variable', not the secret itself."
                       if field == "value" else f"Leave the secret out of the {field}.")
            raise SecretRefused(
                f"Not stored: the {field} looks like {what} ({mask(text)}). MemoryMesh doesn't "
                f"keep secrets, because everything it stores stays in its history. {instead} "
                f"If one was stored by mistake earlier, `memorymesh purge` removes it.")
