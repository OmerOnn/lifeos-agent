"""Embedding providers.

Two implementations behind one interface:

  * `HashingEmbedder` - deterministic 384-dim signed hash. No model, no
    network, no API key. Retrieval quality is roughly lexical overlap. This is
    the offline/demo/test default and it is honest about what it is.
  * `OpenAIEmbedder`  - real semantic embeddings when EMBEDDING_PROVIDER=openai
    and OPENAI_API_KEY is set.

Because the two produce different dimensions, the Chroma collection name
carries the provider and dimension (`lifeos_knowledge__openai_1536`). Switching
providers therefore starts a *new* collection instead of corrupting the old
one, and switching back finds the previous vectors intact.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Iterable, List, Optional, Protocol

from backend.app.core.config import get_settings
from backend.app.core.errors import ConfigurationError
from backend.app.core.logging import get_logger

logger = get_logger(__name__)
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_'\-֐-׿]+")

OPENAI_DIMENSIONS = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


class EmbeddingProvider(Protocol):
    name: str
    dim: int

    def embed_many(self, texts: Iterable[str]) -> List[List[float]]: ...

    def embed(self, text: str) -> List[float]: ...


class HashingEmbedder:
    """Deterministic local embedder. Lexical, not semantic - by design."""

    name = "hash"

    def __init__(self, dim: int = 384):
        self.dim = dim

    def embed(self, text: str) -> List[float]:
        vector = [0.0] * self.dim
        tokens = TOKEN_PATTERN.findall((text or "").lower())
        if not tokens:
            return vector
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            vector[index] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    def embed_many(self, texts: Iterable[str]) -> List[List[float]]:
        return [self.embed(text) for text in texts]


class OpenAIEmbedder:
    """Real embeddings. Raises on failure - it must not silently produce
    vectors from a different model than the collection was built with."""

    name = "openai"
    BATCH = 64

    def __init__(self, model: str, api_key: str):
        if not api_key:
            raise ConfigurationError(
                "EMBEDDING_PROVIDER=openai requires OPENAI_API_KEY. "
                "Set it, or use EMBEDDING_PROVIDER=local."
            )
        self.model = model
        self.dim = OPENAI_DIMENSIONS.get(model, 1536)
        self._api_key = api_key

    def _client(self):
        from openai import OpenAI

        return OpenAI(api_key=self._api_key)

    def embed_many(self, texts: Iterable[str]) -> List[List[float]]:
        items = [text or " " for text in texts]
        if not items:
            return []
        vectors: List[List[float]] = []
        client = self._client()
        for start in range(0, len(items), self.BATCH):
            batch = items[start : start + self.BATCH]
            response = client.embeddings.create(model=self.model, input=batch)
            vectors.extend([record.embedding for record in response.data])
        return vectors

    def embed(self, text: str) -> List[float]:
        return self.embed_many([text])[0]


def get_embedder(settings: Optional[Any] = None) -> EmbeddingProvider:
    settings = settings or get_settings()
    provider = (settings.embedding_provider or "local").lower()
    if provider in {"openai", "remote"}:
        return OpenAIEmbedder(settings.openai_embedding_model, settings.openai_api_key or "")
    if provider not in {"local", "hash", "hashing"}:
        raise ConfigurationError(
            f"EMBEDDING_PROVIDER must be 'local' or 'openai', got '{provider}'."
        )
    return HashingEmbedder()


def collection_name_for(base: str, embedder: EmbeddingProvider) -> str:
    """Version the collection by provider+dimension so vectors never mix."""
    return f"{base}__{embedder.name}_{embedder.dim}"
