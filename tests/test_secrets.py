"""Tests for secret detection, redaction, and refusal in MemoryDB."""

from __future__ import annotations

import hashlib
import uuid

import pytest

from memorymesh.db import MemoryDB
from memorymesh.sensitive import REMOVED, SecretRefused, find_secret, redact

RANDOM = "wJalrXUtnFEMI" + "/K7MDENG/bPxRfiCY" + "9xQ2kLmZ"
SECRETS = {
    "anthropic": "sk-ant-" + "api03-A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5",
    "openai": "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
    "stripe": "sk_live_" + "A1b2C3d4E5f6G7h8I9j0",
    "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "aws": "AKIA" + "IOSFODNN7EXAMPLE",
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3OCJ9" + ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6y",
    "private key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nabcdef",
    "url password": "postgres://admin:" + "s3cr3tPass@db.internal:5432/shop",
    "random key": RANDOM,
}


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_secrets_are_blocked_in_values_and_quotes(name):
    db = MemoryDB(":memory:")
    with pytest.raises(SecretRefused):
        db.apply_op({"action": "add", "subject": "app", "attribute": "config", "value": SECRETS[name], "source": "user"})
    with pytest.raises(SecretRefused):
        db.apply_op({"action": "add", "subject": "app", "attribute": "config", "value": "ok", "quote": SECRETS[name], "source": "user"})


def test_secret_attribute_blocks_raw_values_but_allows_references():
    db = MemoryDB(":memory:")
    with pytest.raises(SecretRefused):
        db.apply_op({"action": "add", "subject": "shop-db", "attribute": "admin_password", "value": "hunter2", "source": "user"})
    for safe in ("in 1Password: shop DB", "$SHOP_DB_PASSWORD", "op://Work/ShopDB/password"):
        res = db.apply_op({"action": "add", "subject": "shop-db", "attribute": "admin_password", "value": safe, "source": "user"})
        assert res["action"] == "add"


def test_ordinary_identifiers_and_hashes_are_allowed():
    db = MemoryDB(":memory:")
    for val in ("3.12.4", "5432", "2026-09-01", str(uuid.uuid4()), hashlib.sha256(b"x").hexdigest()):
        res = db.apply_op({"action": "add", "subject": "box", "attribute": "info", "value": val, "source": "user"})
        assert res["action"] == "add"


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_redact_strips_secrets_cleanly(name):
    secret = SECRETS[name]
    if name == "private key":
        secret += "\n-----END " + "OPENSSH PRIVATE KEY-----"
    cleaned = redact(f"before {secret} after")
    assert REMOVED in cleaned and cleaned.startswith("before") and cleaned.endswith("after")
    assert find_secret(cleaned) is None


def test_purge_scrubs_edge_reasons(tmp_path):
    secret = "sensitive-internal-code-42"
    with MemoryDB(str(tmp_path / "edge_purge.db")) as db:
        m = db.apply_op({"action": "add", "subject": "svc", "attribute": "note", "value": "draft", "source": "user", "learned_at": "2026-06-01"})
        db.apply_op({"action": "modify", "target_id": m["memory_id"], "value": secret, "source": "user", "learned_at": "2026-06-02"})
        assert any(secret in e["reason"] for e in db.all_edges())

        db.purge("svc", "note")
        assert all(secret not in e["reason"] for e in db.all_edges())
        assert all(secret not in r.value for r in db.all_rows())
