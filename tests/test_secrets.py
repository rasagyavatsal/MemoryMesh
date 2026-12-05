"""remember refuses values and quotes that look like secrets, and lets ordinary values through."""

import asyncio
import hashlib
import uuid

import pytest
from mcp import Client

from memorymesh import MemoryMesh
from memorymesh.mcp_server import build_server
from memorymesh.sensitive import SecretRefused, find_secret

# Built from parts so no scanner mistakes this file for a leak.
RANDOM = "wJalrXUtnFEMI" + "/K7MDENG/bPxRfiCY" + "9xQ2kLmZ"
SECRETS = {
    "openai": "sk-" + "proj-" + "Q7xK2mPz9LwR4tYv8NcB3jHd6FgS1aE0",
    "anthropic": "sk-" + "ant-api03-" + "Zr8Kq2Lp5Xm9Wv3Ty7Nb1Hc4Gd6Fs0Ae",
    "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "aws": "AKIA" + "IOSFODNN7EXAMPLE",
    "slack": "xoxb-" + "1234567890-abcdefghijkl",
    "stripe": "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "bearer": "Authorization: Bearer " + "abc.def-ghi_jkl123456789",
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0" + ".dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "private key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA",
    "url password": "postgres://app:" + "hunter2" + "@db.internal:5432/shop",
    "random": RANDOM,
}
ORDINARY = ["3.12", "3.12.4", "5432", "8080", "2026-07-14", "2026-07-14T10:00:00",
            str(uuid.UUID(int=0x1234_5678_9abc_def0_1234_5678_9abc_def0)),
            hashlib.sha256(b"docker-compose.yml").hexdigest(),
            hashlib.sha1(b"a commit").hexdigest(),
            "sha512-z4PhNX7vuL3xVChQ1m2AB9Yg5AULVxXcg/SpIdNs6c5H0NE8XYXysP+DGNKHfuwvY7kxvUdBeoGlODJ6+SfaPg==",
            "postgres://app@db.internal/shop", "postgres://app:${DB_PASSWORD}@db/shop",
            "/usr/local/lib/python3.12/site-packages/numpy/core/__init__.py",
            "S3BucketNameForProdDeploymentArtifacts2024", "ghcr.io/acme/api:1.4.2",
            "scikit-learn==1.5.2", "sk-learn", "nginx, redis", "macOS 15.1 Sequoia",
            "arn:aws:iam::123456789012:role/DeployRole"]


def fact(value, **more):
    return {"subject": "shop-api", "attribute": "deploy_key", "value": value, "source": "user",
            "learned_at": "2026-08-01", **more}


@pytest.mark.parametrize("kind", sorted(SECRETS))
def test_a_secret_value_is_refused_and_nothing_is_written(kind):
    m = MemoryMesh()
    with pytest.raises(SecretRefused) as refused:
        m.ingest(fact(SECRETS[kind]))
    message = str(refused.value)
    assert message.startswith("Not stored: the value looks like")
    assert SECRETS[kind] not in message  # only a masked hint of it
    assert m.log() == [] and m.store.rows_at(None) == []


@pytest.mark.parametrize("value", ORDINARY)
def test_ordinary_values_are_stored(value):
    m = MemoryMesh()
    assert m.ingest(fact(value))["action"] == "add"


def test_a_quote_or_derived_from_holding_a_secret_is_refused():
    m = MemoryMesh()
    with pytest.raises(SecretRefused, match="the quote looks like a GitHub token"):
        m.ingest(fact("set", quote=f"export GITHUB_TOKEN={SECRETS['github']}"))
    with pytest.raises(SecretRefused, match="derived_from"):
        m.ingest(fact("set", derived_from=SECRETS["url password"]))
    assert m.log() == []


def test_a_password_attribute_refuses_the_password_but_takes_where_it_is_kept():
    m = MemoryMesh()
    with pytest.raises(SecretRefused, match="the value of 'db_password'"):
        m.ingest({"subject": "shop-db", "attribute": "db_password", "value": "Tr0ub4dor&3",
                  "source": "user"})
    for value in ("in 1Password, item 'shop db'", "${DB_PASSWORD}", "op://vault/shop-db/password"):
        assert find_secret(value, "db_password") is None
    for attribute, value in (("token_limit", "4096"), ("auth_method", "token"),
                             ("password_policy", "12chars"), ("ssh_key", "~/.ssh/id_ed25519")):
        assert find_secret(value, attribute) is None


def test_a_retract_naming_a_secret_points_at_purge():
    with pytest.raises(SecretRefused, match="memorymesh purge"):
        MemoryMesh().retract("shop-api", "deploy_key", SECRETS["aws"], "user")


def test_a_fact_read_from_a_file_keeps_its_hash_and_is_not_refused(tmp_path):
    (tmp_path / "pyproject.toml").write_text('requires-python = ">=3.12"\n')
    m = MemoryMesh()
    out = m.ingest(fact(">=3.12", attribute="python", from_file=str(tmp_path / "pyproject.toml")))
    assert out["action"] == "add" and len(out["belief"]["sources"][0]["file_sha256"]) == 64


def test_remember_over_mcp_says_why_it_refused():
    async def go():
        async with Client(build_server(MemoryMesh(":memory:"))) as client:
            return await client.call_tool("remember", {"subject": "shop-api", "attribute": "key",
                                                       "value": SECRETS["anthropic"]})
    out = asyncio.run(go())
    assert out.is_error
    text = out.content[0].text
    assert "an Anthropic API key" in text and "where the secret is kept" in text
    assert SECRETS["anthropic"] not in text


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_redact_takes_out_each_kind_of_secret_and_keeps_the_words(name):
    from memorymesh.sensitive import REMOVED, redact
    secret = SECRETS[name]
    if name == "private key":  # a key block without its END line is removed to the end of the text
        secret += "\n-----END " + "OPENSSH PRIVATE KEY-----"
    text = redact(f"the key is {secret} for the shop")
    assert REMOVED in text and text.startswith("the key is") and text.endswith("for the shop")
    assert find_secret(text) is None


def test_redact_keeps_the_user_name_in_a_url_and_leaves_ordinary_values_alone():
    from memorymesh.sensitive import redact
    assert redact(SECRETS["url password"]) == "postgres://app:[secret removed]@db.internal:5432/shop"
    for value in ORDINARY:
        assert redact(f"value: {value}") == f"value: {value}"
