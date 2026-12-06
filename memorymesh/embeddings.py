"""Optional local embeddings for semantic recall fusion."""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Sequence
from typing import Protocol

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str
    def embed(self, texts: Sequence[str], kind: str) -> list[list[float]]: ...


class LocalEmbedder:
    def __init__(self, model: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer
        self.model, self.name = SentenceTransformer(model), f"local:{model}"

    def embed(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        return [list(map(float, v)) for v in self.model.encode(list(texts))]


def from_env() -> Embedder | None:
    choice = os.environ.get("MEMORYMESH_EMBEDDINGS", "").strip().lower()
    if not choice:
        return None
    if choice != "local":
        raise ValueError("MEMORYMESH_EMBEDDINGS must be 'local' or unset")
    try:
        return LocalEmbedder(os.environ.get("MEMORYMESH_EMBED_MODEL") or "all-MiniLM-L6-v2")
    except ImportError:
        log.warning("MEMORYMESH_EMBEDDINGS=local needs sentence-transformers; using keyword recall only")
        return None


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def fuse(*rankings: list, k: int = 60) -> list:
    score: dict = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            score[key] = score.get(key, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score, key=lambda key: -score[key])
