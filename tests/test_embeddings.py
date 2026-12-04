"""Recall by meaning, with a fake embedder standing in for a real model."""

import pytest

from memorymesh import MemoryMesh
from memorymesh import embeddings
from memorymesh.embeddings import cosine, fuse

# Each word maps to a concept; a text's vector counts its concepts.
CONCEPTS = {"python": 0, "interpreter": 0, "version": 0, "runtime": 0,
            "port": 1, "listen": 1, "listens": 1, "socket": 1,
            "owner": 2, "team": 2, "owns": 2, "responsible": 2}


class FakeEmbedder:
    name = "fake"

    def __init__(self):
        self.calls = []

    def embed(self, texts, kind):
        self.calls.append((kind, list(texts)))
        out = []
        for t in texts:
            v = [0.0, 0.0, 0.0, 0.01]
            for w in t.lower().replace(":", " ").replace("-", " ").split():
                if w in CONCEPTS:
                    v[CONCEPTS[w]] += 1
            out.append(v)
        return out


class BrokenEmbedder(FakeEmbedder):
    def embed(self, texts, kind):
        raise ConnectionError("provider down")


def facts(m):
    m.ingest({"subject": "server-a", "attribute": "python_version", "value": "3.12",
              "source": "cmdb", "learned_at": "2026-06-01"})
    m.ingest({"subject": "payments-db", "attribute": "port", "value": "5432",
              "source": "cmdb", "learned_at": "2026-06-02"})
    m.ingest({"subject": "billing-api", "attribute": "owner", "value": "team-x",
              "source": "cmdb", "learned_at": "2026-06-03"})


def test_keyword_recall_misses_a_differently_worded_question():
    m = MemoryMesh()
    facts(m)
    assert m.recall("which interpreter is installed") == []


def test_recall_by_meaning_finds_it_and_caches_vectors():
    fake = FakeEmbedder()
    m = MemoryMesh(embedder=fake)
    facts(m)
    hits = m.recall("which interpreter is installed", limit=1)
    assert hits[0]["attribute"] == "python_version" and hits[0]["value"] == "3.12"
    assert hits[0]["similarity"] > 0.9
    docs = [texts for kind, texts in fake.calls if kind == "document"]
    assert len(docs) == 1 and len(docs[0]) == 3
    # Descriptions are cached; only the new value of a changed fact is embedded again.
    m.recall("who is responsible for billing")
    m.ingest({"subject": "billing-api", "attribute": "owner", "value": "team-y",
              "source": "cmdb", "learned_at": "2026-06-04", "valid_from": "2026-06-04"})
    m.recall("who is responsible for billing")
    docs = [texts for kind, texts in fake.calls if kind == "document"]
    assert len(docs) == 2 and docs[1] == ["billing-api owner: team-y"]


def test_keyword_hits_still_come_first_when_both_agree():
    m = MemoryMesh(embedder=FakeEmbedder())
    facts(m)
    hits = m.recall("payments-db port")
    assert hits[0]["subject"] == "payments-db" and hits[0]["score"] > 0


def test_embedding_failure_falls_back_to_keywords():
    m = MemoryMesh(embedder=BrokenEmbedder())
    facts(m)
    assert m.recall("server-a python")[0]["value"] == "3.12"
    assert m.recall("which interpreter is installed") == []


def test_from_env(monkeypatch):
    monkeypatch.delenv("MEMORYMESH_EMBEDDINGS", raising=False)
    assert embeddings.from_env() is None
    monkeypatch.setenv("MEMORYMESH_EMBEDDINGS", "voyage")
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    assert embeddings.from_env() is None
    monkeypatch.setenv("VOYAGE_API_KEY", "test-key")
    assert embeddings.from_env().name == "voyage:voyage-3.5"
    monkeypatch.setenv("MEMORYMESH_EMBEDDINGS", "bogus")
    with pytest.raises(ValueError):
        embeddings.from_env()


def test_helpers():
    assert cosine([1, 0], [1, 0]) == 1.0 and cosine([0, 0], [1, 0]) == 0.0
    assert fuse(["a", "b"], ["b", "c"])[0] == "b"
