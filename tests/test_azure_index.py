"""Azure code paths that can be checked without a live service."""

import pytest

pytest.importorskip("azure.search.documents")

from manualrag.retrieval.azure_index import EMBED_DIMS, build_index_definition, to_document  # noqa: E402


def test_index_definition_has_hybrid_and_semantic_config():
    idx = build_index_definition("technical-manuals")
    names = {f.name for f in idx.fields}
    assert {"chunk_id", "content", "content_vector", "doc_id", "chunk_type", "is_safety_critical"} <= names
    vec = next(f for f in idx.fields if f.name == "content_vector")
    assert vec.vector_search_dimensions == EMBED_DIMS
    assert idx.semantic_search.configurations[0].name == "manuals-semantic"


def test_document_mapping(chunks):
    doc = to_document(chunks[0], [0.0] * EMBED_DIMS)
    assert doc["chunk_id"] == chunks[0].chunk_id
    assert doc["chunk_type"] == chunks[0].chunk_type.value
    assert len(doc["content_vector"]) == EMBED_DIMS
