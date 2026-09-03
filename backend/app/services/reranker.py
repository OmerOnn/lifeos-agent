from __future__ import annotations

import re
from collections import Counter
from typing import Any

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_'-]+")


def _tokens(text: str) -> Counter[str]:
    return Counter(TOKEN_PATTERN.findall(text.lower()))


class SimpleReRanker:
    """Fast local reranker.

    In production, replace this with a cross-encoder reranker. For the MVP it
    demonstrates the right pipeline: retrieve broadly, then rerank more carefully.
    """

    def rerank(
        self, query: str, candidates: list[dict[str, Any]], top_k: int = 5
    ) -> list[dict[str, Any]]:
        q = _tokens(query)
        q_terms = set(q.keys())
        reranked: list[dict[str, Any]] = []
        for candidate in candidates:
            c_terms = set(_tokens(candidate.get("text", "")).keys())
            overlap = len(q_terms & c_terms) / max(1, len(q_terms))
            base_score = float(candidate.get("score", 0.0))
            final_score = 0.7 * base_score + 0.3 * overlap
            updated = dict(candidate)
            updated["score"] = round(final_score, 4)
            reranked.append(updated)
        return sorted(reranked, key=lambda x: x["score"], reverse=True)[:top_k]
