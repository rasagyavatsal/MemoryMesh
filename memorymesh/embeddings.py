"""Optional: find facts by meaning in recall, not only by keyword.

Keyword recall misses a question worded differently from the stored fact
("which interpreter does server-a use?" vs ``python_version``), and an agent
that finds nothing stores a duplicate instead of updating what is known. With
an embedder, recall also ranks facts by how close their meaning is to the
query and merges the two rankings.

Embeddings only help *find* facts. They never decide conflicts or match
facts into one slot, so the rules stay deterministic and MemoryMesh still
runs without any model. Choose a provider with ``MEMORYMESH_EMBEDDINGS``:

    voyage   Voyage AI over HTTP; needs VOYAGE_API_KEY (model: MEMORYMESH_EMBED_MODEL,
             default voyage-3.5)
    local    sentence-transformers on this machine, if installed (model:
             MEMORYMESH_EMBED_MODEL, default all-MiniLM-L6-v2)
    (unset)  keyword recall only

Any object with ``name`` and ``embed(texts, kind)`` works, which is how the
tests plug in a fake one.
"""

from __future__ import annotations

import logging
import math
import os
from typing import Optional, Protocol, Sequence

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str  # identifies the model, so cached vectors from another model are not reused

    def embed(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        """Embed ``texts``; ``kind`` is "document" for stored facts, "query" for questions."""
        ...


class VoyageEmbedder:
    URL = "https://api.voyageai.com/v1/embeddings"

    def __init__(self, api_key: str, model: str = "voyage-3.5"):
        self.api_key, self.model = api_key, model
        self.name = f"voyage:{model}"

    def embed(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        import httpx
        out: list[list[float]] = []
        for i in range(0, len(texts), 128):
            r = httpx.post(self.URL, timeout=30,
                           headers={"Authorization": f"Bearer {self.api_key}"},
                           json={"input": list(texts[i:i + 128]), "model": self.model,
                                 "input_type": kind})
            r.raise_for_status()
            out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
        return out


class LocalEmbedder:
    def __init__(self, model: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(model)
        self.name = f"local:{model}"

    def embed(self, texts: Sequence[str], kind: str) -> list[list[float]]:
        return [list(map(float, v)) for v in self.model.encode(list(texts))]


def from_env() -> Optional[Embedder]:
    """The embedder ``MEMORYMESH_EMBEDDINGS`` asks for, or None for keyword-only recall."""
    choice = os.environ.get("MEMORYMESH_EMBEDDINGS", "").strip().lower()
    model = os.environ.get("MEMORYMESH_EMBED_MODEL")
    if not choice:
        return None
    if choice == "voyage":
        key = os.environ.get("VOYAGE_API_KEY")
        if not key:
            log.warning("MEMORYMESH_EMBEDDINGS=voyage but VOYAGE_API_KEY is not set; "
                        "using keyword recall only")
            return None
        return VoyageEmbedder(key, model or "voyage-3.5")
    if choice == "local":
        try:
            return LocalEmbedder(model or "all-MiniLM-L6-v2")
        except ImportError:
            log.warning("MEMORYMESH_EMBEDDINGS=local needs sentence-transformers; "
                        "using keyword recall only")
            return None
    raise ValueError("MEMORYMESH_EMBEDDINGS must be 'voyage', 'local' or unset")


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def fuse(*rankings: list, k: int = 60) -> list:
    """Reciprocal rank fusion: merge rankings without comparing their raw scores."""
    score: dict = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            score[key] = score.get(key, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score, key=lambda key: -score[key])
