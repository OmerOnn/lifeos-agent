from __future__ import annotations

import hashlib
import math
import re
from typing import Iterable

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_'-]+")


class HashingEmbedder:
    """Tiny deterministic embedder for local demos.

    This is not meant to beat commercial embedding models. It lets the project run
    immediately without API keys or model downloads. Later you can replace this
    class with OpenAI embeddings or sentence-transformers.
    """

    def __init__(self, dim: int = 384):
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        tokens = TOKEN_PATTERN.findall(text.lower())
        if not tokens:
            return vector

        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign

        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [x / norm for x in vector]

    def embed_many(self, texts: Iterable[str]) -> list[list[float]]:
        return [self.embed(text) for text in texts]
