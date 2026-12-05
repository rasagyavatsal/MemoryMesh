"""Secret detection and redaction so credentials are never stored in memory."""

from __future__ import annotations

import math
import re
from collections import Counter

REMOVED = "[secret removed]"
_PATTERNS = [
    ("an Anthropic API key", r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}"),
    ("an OpenAI-style API key", r"(?<![A-Za-z0-9])sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"),
    ("a Stripe secret key", r"(?<![A-Za-z0-9])[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("a GitHub token", r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    ("a GitLab token", r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{20,}"),
    ("an AWS access key", r"(?<![A-Za-z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}"),
    ("a Slack token", r"(?<![A-Za-z0-9])(?:xox[abeoprs]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,})"),
    ("a Google API key", r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{35}"),
    ("a Google OAuth token", r"(?<![A-Za-z0-9])ya29\.[A-Za-z0-9_-]{20,}"),
    ("a Hugging Face token", r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}"),
    ("an npm token", r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36}"),
    ("a PyPI token", r"(?<![A-Za-z0-9])pypi-[A-Za-z0-9_-]{50,}"),
    ("a SendGrid key", r"(?<![A-Za-z0-9])SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ("a Shopify token", r"(?<![A-Za-z0-9])shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}"),
    ("a DigitalOcean token", r"(?<![A-Za-z0-9])do[opr]_v1_[a-f0-9]{64}"),
    ("a private key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
    ("a JSON Web Token", r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("a bearer token", r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
]
_COMPILED = [(what, re.compile(pat)) for what, pat in _PATTERNS]
_URL_PASSWORD = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:([^/\s@]+)@", re.IGNORECASE)
_RUN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_HEX_OR_UUID = re.compile(r"[0-9a-fA-F-]+")
_DIGEST = re.compile(r"(?:sha1|sha224|sha256|sha384|sha512|md5)[-:]", re.IGNORECASE)
_KEY_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.DOTALL)
_SECRET_WORDS = {"password", "passwd", "pwd", "passphrase", "secret", "token", "apikey", "api_key", "access_key", "secret_key", "private_key", "credentials"}
_REFERENCE = re.compile(
    r"^(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|<[^>]*>|\{\{.*\}\}|%[A-Za-z_]+%|[*xX.]+|"
    r"(?:op|vault|keychain|env|arn|sm|secret|gcp|azure|bw|pass)://\S*|"
    r"(?:env|vault|keychain|arn|op):\S*|[~./]\S*|none|null|unset|empty|n/?a|tbd|redacted)$", re.IGNORECASE)


def _is_random(text: str, run: re.Match) -> bool:
    s = run.start()
    if _HEX_OR_UUID.fullmatch(run.group()) or _DIGEST.search(text[max(0, s - 7):s + 7]):
        return False
    body = run.group().strip("=")
    lower = re.findall("[a-z]+", body)
    entropy = -sum(n / len(body) * math.log2(n / len(body)) for n in Counter(body).values())
    return bool(lower and re.search("[A-Z]", body) and re.search("[0-9]", body)
                and sum(map(len, lower)) / len(lower) <= 2.5 and entropy >= 4.0)


def find_secret(text: str | None, attribute: str = "") -> str | None:
    if not text:
        return None
    for what, pat in _COMPILED:
        if pat.search(text):
            return what
    if any(not _REFERENCE.match(pw) for pw in _URL_PASSWORD.findall(text)):
        return "a password inside a URL"
    if any(_is_random(text, r) for r in _RUN.finditer(text)):
        return "a long random string, like a generated key"
    val = text.strip()
    words = re.sub(r"[^a-z0-9]+", "_", attribute.lower()).strip("_").split("_")
    if attribute and (words[-1] in _SECRET_WORDS or "_".join(words[-2:]) in _SECRET_WORDS) and len(val) >= 4 and not re.search(r"\s", val) and not _REFERENCE.match(val):
        return f"the value of '{attribute}'"
    return None


def redact(text: str) -> str:
    if not text:
        return text
    text = _KEY_BLOCK.sub(REMOVED, text)
    for _, pat in _COMPILED:
        text = pat.sub(REMOVED, text)
    text = _URL_PASSWORD.sub(lambda m: m.group() if _REFERENCE.match(m.group(1)) else m.group()[:m.start(1) - m.start()] + REMOVED + "@", text)
    return _RUN.sub(lambda m: REMOVED if _is_random(text, m) else m.group(), text)


def mask(text: str) -> str:
    text = text.strip()
    return "*" * len(text) if len(text) <= 8 else f"{text[:4]}…{text[-2:]} ({len(text)} characters)"


class SecretRefused(ValueError):
    pass


def check(value: str | None, attribute: str, quote: str = "", derived_from: str = "") -> None:
    for field, text, attr in (("value", value, attribute), ("quote", quote, ""), ("derived_from", derived_from, "")):
        if what := find_secret(text, attr):
            instead = ("Store where the secret is kept instead, such as '1Password: Stripe live key' or 'the STRIPE_KEY environment variable'."
                       if field == "value" else f"Leave the secret out of the {field}.")
            raise SecretRefused(f"Not stored: the {field} looks like {what} ({mask(text)}). MemoryMesh doesn't keep secrets. "
                                f"{instead} If one was stored earlier, `memorymesh purge` removes it.")
