from __future__ import annotations

import uuid
from typing import Any, Optional
import chromadb
from backend.app.core.config import get_settings
from backend.app.services.embeddings import HashingEmbedder


class VectorStore:
    def __init__(self):
        settings = get_settings()
        self.embedder = HashingEmbedder()
        self.client = chromadb.PersistentClient(path=settings.chroma_path)
        self.collection = self.client.get_or_create_collection(name=settings.chroma_collection)

    def add_texts(self, texts: list[str], metadatas: list[dict[str, Any]]) -> list[str]:
        ids = [str(uuid.uuid4()) for _ in texts]
        embeddings = self.embedder.embed_many(texts)
        if texts:
            self.collection.add(ids=ids, documents=texts, metadatas=metadatas, embeddings=embeddings)
        return ids

    def reset(self) -> None:
        settings = get_settings()
        try:
            self.client.delete_collection(settings.chroma_collection)
        except Exception:
            pass
        self.collection = self.client.get_or_create_collection(name=settings.chroma_collection)

    def search(self, query: str, top_k: int = 8, where: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        query_embedding = self.embedder.embed(query)
        results = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=top_k,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        docs = results.get("documents", [[]])[0]
        metas = results.get("metadatas", [[]])[0]
        ids = results.get("ids", [[]])[0]
        distances = results.get("distances", [[]])[0]
        output: list[dict[str, Any]] = []
        for item_id, doc, meta, distance in zip(ids, docs, metas, distances):
            output.append(
                {
                    "id": item_id,
                    "text": doc,
                    "metadata": meta or {},
                    "score": round(1.0 / (1.0 + float(distance or 0.0)), 4),
                }
            )
        return output
