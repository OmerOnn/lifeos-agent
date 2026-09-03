"""Chroma-backed semantic memory with hard per-user isolation.

Every write records `user_id`; every read forces a `user_id` filter into the
Chroma `where` clause, so one user's mail can never surface in another user's
retrieval. Chunk ids are deterministic (user + source + chunk index + content
hash), which makes re-indexing the same message a no-op instead of a duplicate.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional

import chromadb

from backend.app.core.config import get_settings
from backend.app.core.logging import get_logger
from backend.app.services.embeddings import collection_name_for, get_embedder

logger = get_logger(__name__)


def chunk_id(user_id: str, source_type: str, source_id: str, index: int, text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{user_id}:{source_type}:{source_id}:{index}:{digest}"


class VectorStore:
    def __init__(self, settings: Optional[Any] = None, embedder: Optional[Any] = None):
        self.settings = settings or get_settings()
        self.embedder = embedder or get_embedder(self.settings)
        self.collection_name = collection_name_for(self.settings.chroma_collection, self.embedder)
        self.client = chromadb.PersistentClient(path=self.settings.chroma_path)
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name, metadata={"hnsw:space": "cosine"}
        )

    # ------------------------------------------------------------------ writes
    def add_chunks(
        self,
        *,
        user_id: str,
        source_type: str,
        source_id: str,
        texts: List[str],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """Upsert chunks for one source. Re-running with identical content is
        a no-op; changed content replaces the old chunks for that source."""
        texts = [text for text in texts if text and text.strip()]
        if not texts:
            return []
        base_metadata = {
            key: value
            for key, value in (metadata or {}).items()
            if isinstance(value, str | int | float | bool) or value is None
        }
        ids = [
            chunk_id(user_id, source_type, source_id, index, text)
            for index, text in enumerate(texts)
        ]
        metadatas = [
            {
                **base_metadata,
                "user_id": user_id,
                "type": source_type,
                "source_id": str(source_id),
                "chunk_index": index,
            }
            for index in range(len(texts))
        ]
        self.delete_source(
            user_id=user_id, source_type=source_type, source_id=source_id, keep_ids=ids
        )
        self.collection.upsert(
            ids=ids,
            documents=texts,
            metadatas=metadatas,
            embeddings=self.embedder.embed_many(texts),
        )
        return ids

    def delete_source(
        self,
        *,
        user_id: str,
        source_type: str,
        source_id: str,
        keep_ids: Optional[List[str]] = None,
    ) -> int:
        """Remove stale chunks for a source (e.g. after an edit shortened it)."""
        try:
            existing = self.collection.get(
                where={
                    "$and": [
                        {"user_id": {"$eq": user_id}},
                        {"type": {"$eq": source_type}},
                        {"source_id": {"$eq": str(source_id)}},
                    ]
                },
                include=[],
            )
        except Exception:
            return 0
        stale = [
            item_id
            for item_id in (existing.get("ids") or [])
            if not keep_ids or item_id not in set(keep_ids)
        ]
        if stale:
            self.collection.delete(ids=stale)
        return len(stale)

    def delete_user(self, user_id: str) -> None:
        self.collection.delete(where={"user_id": {"$eq": user_id}})

    def reset(self, user_id: Optional[str] = None) -> None:
        """Scoped wipe by default; full collection drop only when asked."""
        if user_id:
            self.delete_user(user_id)
            return
        try:
            self.client.delete_collection(self.collection_name)
        except Exception:
            pass
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name, metadata={"hnsw:space": "cosine"}
        )

    # ------------------------------------------------------------------ reads
    def search(
        self,
        query: str,
        *,
        user_id: str,
        top_k: int = 8,
        source_types: Optional[List[str]] = None,
        extra_where: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        conditions: List[Dict[str, Any]] = [{"user_id": {"$eq": user_id}}]
        if source_types:
            conditions.append({"type": {"$in": list(source_types)}})
        if extra_where:
            conditions.append(extra_where)
        where = conditions[0] if len(conditions) == 1 else {"$and": conditions}

        try:
            results = self.collection.query(
                query_embeddings=[self.embedder.embed(query)],
                n_results=max(1, top_k),
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as exc:
            logger.warning("vector search failed", extra={"reason": exc.__class__.__name__})
            return []

        documents = (results.get("documents") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        ids = (results.get("ids") or [[]])[0]
        distances = (results.get("distances") or [[]])[0]

        output: List[Dict[str, Any]] = []
        seen_text = set()
        for item_id, document, metadata, distance in zip(
            ids, documents, metadatas, distances, strict=False
        ):
            fingerprint = hashlib.sha256((document or "").encode("utf-8")).hexdigest()
            if fingerprint in seen_text:  # de-duplicate identical chunks
                continue
            seen_text.add(fingerprint)
            output.append(
                {
                    "id": item_id,
                    "text": document,
                    "metadata": metadata or {},
                    "score": round(1.0 / (1.0 + float(distance or 0.0)), 4),
                }
            )
        return output

    def count(self, user_id: Optional[str] = None) -> int:
        try:
            if user_id:
                return len(
                    (
                        self.collection.get(where={"user_id": {"$eq": user_id}}, include=[]) or {}
                    ).get("ids")
                    or []
                )
            return int(self.collection.count())
        except Exception:
            return 0

    def stats(self) -> Dict[str, Any]:
        return {
            "collection": self.collection_name,
            "embedding_provider": self.embedder.name,
            "embedding_dim": self.embedder.dim,
            "total_chunks": self.count(),
        }
