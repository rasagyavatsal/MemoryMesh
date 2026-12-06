"""Tests for optional local embedding recall fusion with MemoryDB."""

from __future__ import annotations

from memorymesh.db import MemoryDB
from memorymesh.embeddings import cosine, fuse


class FakeEmbedder:
    name = "fake:v1"

    def __init__(self):
        self.calls = 0

    def embed(self, texts, kind):
        self.calls += 1
        out = []
        for t in texts:
            low = t.lower()
            v = [
                1.0 if any(w in low for w in ("python", "interpreter", "3.12")) else 0.0,
                1.0 if any(w in low for w in ("region", "frankfurt", "eu-central-1", "location")) else 0.0,
                0.1,
            ]
            out.append(v)
        return out


def test_cosine_and_rrf_fuse():
    assert round(cosine([1, 0], [1, 0]), 4) == 1.0
    assert cosine([1, 0], [0, 1]) == 0.0
    assert fuse(["a", "b", "c"], ["b", "a"])[:2] in (["a", "b"], ["b", "a"])


def test_semantic_search_finds_paraphrased_facts_and_caches_vectors():
    emb = FakeEmbedder()
    db = MemoryDB(":memory:", embedder=emb)
    db.apply_op({"action": "add", "subject": "laptop", "attribute": "python_version", "value": "3.12", "source": "terminal"})
    db.apply_op({"action": "add", "subject": "shop-db", "attribute": "primary_region", "value": "eu-central-1", "source": "docs"})

    # No exact keyword overlap between "which interpreter" and "laptop python_version 3.12"
    hits = db.search("which interpreter is installed", limit=1)
    assert len(hits) == 1 and hits[0]["value"] == "3.12"
    first_calls = emb.calls

    # Second search reuses cached document embeddings (only embeds the query)
    hits2 = db.search("where is the location", limit=1)
    assert len(hits2) == 1 and hits2[0]["value"] == "eu-central-1"
    assert emb.calls == first_calls + 1
