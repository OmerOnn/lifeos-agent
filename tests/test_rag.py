"""RAG: embedding-provider abstraction, collection versioning, isolation, reindex."""

from __future__ import annotations

import pytest

from backend.app.core.errors import ConfigurationError
from backend.app.services.embeddings import (
    HashingEmbedder,
    OpenAIEmbedder,
    collection_name_for,
    get_embedder,
)
from backend.app.services.ingestion import IngestionService
from backend.app.services.reranker import SimpleReRanker
from backend.app.services.vector_store import VectorStore, chunk_id


# ------------------------------------------------------------------ providers
def test_local_provider_is_the_default(settings):
    embedder = get_embedder(settings)
    assert isinstance(embedder, HashingEmbedder)
    assert embedder.dim == 384
    assert embedder.name == "hash"


def test_hashing_embedder_is_deterministic_and_normalised():
    embedder = HashingEmbedder()
    first = embedder.embed("signed form before Friday")
    assert first == embedder.embed("signed form before Friday")
    assert abs(sum(value * value for value in first) - 1.0) < 1e-6
    assert embedder.embed("") == [0.0] * 384


def test_openai_provider_is_selected_by_configuration(settings, monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    embedder = get_embedder(settings)
    assert isinstance(embedder, OpenAIEmbedder)
    assert embedder.dim == 1536


def test_openai_provider_without_a_key_fails_loudly(settings, monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "")
    with pytest.raises(ConfigurationError):
        get_embedder(settings)


def test_unknown_provider_is_rejected(settings, monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "magic")
    with pytest.raises(ConfigurationError):
        get_embedder(settings)


def test_collections_are_versioned_by_provider_and_dimension():
    """Switching providers must not mix incompatible vectors."""
    local = collection_name_for("lifeos", HashingEmbedder())
    remote = collection_name_for("lifeos", OpenAIEmbedder("text-embedding-3-small", "sk-x"))
    assert local == "lifeos__hash_384"
    assert remote == "lifeos__openai_1536"
    assert local != remote


def test_large_embedding_model_dimension_is_known():
    assert OpenAIEmbedder("text-embedding-3-large", "sk-x").dim == 3072


# ------------------------------------------------------------------- storage
def test_chunk_ids_are_deterministic():
    first = chunk_id("u1", "email", "m1", 0, "hello")
    assert first == chunk_id("u1", "email", "m1", 0, "hello")
    assert first != chunk_id("u2", "email", "m1", 0, "hello")
    assert first != chunk_id("u1", "email", "m1", 0, "different")


def test_reindexing_shorter_content_removes_stale_chunks(user_id):
    store = VectorStore()
    long_text = " ".join(f"word{index}" for index in range(900))
    store.add_chunks(
        user_id=user_id,
        source_type="document",
        source_id="d1",
        texts=[long_text[:2000], long_text[2000:4000], long_text[4000:6000]],
    )
    assert store.count(user_id) == 3

    store.add_chunks(user_id=user_id, source_type="document", source_id="d1", texts=["short"])
    assert store.count(user_id) == 1


def test_delete_source_removes_only_that_source(user_id):
    store = VectorStore()
    store.add_chunks(user_id=user_id, source_type="document", source_id="a", texts=["alpha"])
    store.add_chunks(user_id=user_id, source_type="document", source_id="b", texts=["beta"])
    store.delete_source(user_id=user_id, source_type="document", source_id="a")

    remaining = store.search("alpha beta", user_id=user_id, top_k=10)
    assert [item["text"] for item in remaining] == ["beta"]


def test_search_is_filtered_by_user(user_id, second_user_id):
    store = VectorStore()
    store.add_chunks(user_id=user_id, source_type="note", source_id="n1", texts=["mine only"])
    store.add_chunks(
        user_id=second_user_id, source_type="note", source_id="n2", texts=["theirs only"]
    )

    mine = [item["text"] for item in store.search("only", user_id=user_id, top_k=10)]
    assert mine == ["mine only"]


def test_search_can_filter_by_source_type(user_id):
    ingestion = IngestionService()
    ingestion.index_email(
        user_id,
        {
            "provider": "demo",
            "provider_message_id": "m1",
            "sender": "a@b.c",
            "subject": "budget report",
            "body": "the budget report is attached",
        },
    )
    ingestion.index_document(
        user_id, "budget.txt", "the budget report details", source_type="document"
    )

    emails_only = VectorStore().search(
        "budget report", user_id=user_id, top_k=10, source_types=["email"]
    )
    assert emails_only
    assert all(item["metadata"]["type"] == "email" for item in emails_only)


def test_identical_chunks_are_deduplicated_in_results(user_id):
    store = VectorStore()
    store.add_chunks(user_id=user_id, source_type="note", source_id="n1", texts=["same text"])
    store.add_chunks(user_id=user_id, source_type="note", source_id="n2", texts=["same text"])
    results = store.search("same text", user_id=user_id, top_k=10)
    assert len(results) == 1


def test_user_reset_leaves_other_users_untouched(user_id, second_user_id):
    store = VectorStore()
    store.add_chunks(user_id=user_id, source_type="note", source_id="n1", texts=["mine"])
    store.add_chunks(user_id=second_user_id, source_type="note", source_id="n2", texts=["theirs"])
    store.reset(user_id=user_id)
    assert store.count(user_id) == 0
    assert store.count(second_user_id) == 1


def test_stats_report_the_active_provider(user_id):
    stats = VectorStore().stats()
    assert stats["embedding_provider"] == "hash"
    assert stats["embedding_dim"] == 384
    assert stats["collection"].endswith("__hash_384")


# ------------------------------------------------------------------ reranker
def test_reranker_prefers_stronger_term_overlap():
    candidates = [
        {"id": "a", "text": "completely unrelated content", "score": 0.9, "metadata": {}},
        {"id": "b", "text": "signed form before friday meeting", "score": 0.5, "metadata": {}},
    ]
    ranked = SimpleReRanker().rerank("signed form before friday", candidates, top_k=2)
    assert ranked[0]["id"] == "b"


def test_document_tool_returns_grounded_sources(user_id, demo_mode):
    from backend.app.tools.tool_hub import ToolHub

    IngestionService().index_document(
        user_id,
        "electricity.txt",
        "Electricity bill for August, due on the 15th.",
        source_type="document",
    )
    result = ToolHub(user_id).call(
        "documents.search_documents", {"query": "electricity bill", "top_k": 3}
    )
    assert result["ok"] is True
    assert result["items"]
    top = result["items"][0]
    assert top["metadata"]["file_name"] == "electricity.txt"
    assert top["metadata"]["user_id"] == user_id
    assert "score" in top
