"""Azure AI Search backend: index schema, upload and hybrid (BM25 + vector +
semantic ranker) query.

Authentication uses an admin/query key when AZURE_SEARCH_API_KEY is set,
otherwise Microsoft Entra ID (DefaultAzureCredential / managed identity).
"""

from __future__ import annotations

import logging

from manualrag.config import Settings
from manualrag.llm import embed
from manualrag.models import Chunk
from manualrag.retrieval.local_index import Hit

log = logging.getLogger(__name__)
EMBED_DIMS = 1536  # text-embedding-3-small
SEMANTIC_CONFIG = "manuals-semantic"


def _credential(s: Settings):
    if s.azure_search_api_key:
        from azure.core.credentials import AzureKeyCredential

        return AzureKeyCredential(s.azure_search_api_key)
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential()


def build_index_definition(name: str):
    from azure.search.documents.indexes.models import (
        HnswAlgorithmConfiguration,
        SearchableField,
        SearchField,
        SearchFieldDataType,
        SearchIndex,
        SemanticConfiguration,
        SemanticField,
        SemanticPrioritizedFields,
        SemanticSearch,
        SimpleField,
        VectorSearch,
        VectorSearchProfile,
    )

    s = SearchFieldDataType
    fields = [
        SimpleField(name="chunk_id", type=s.String, key=True),
        SearchableField(name="content", type=s.String, analyzer_name="en.microsoft"),
        SearchableField(name="doc_title", type=s.String),
        SearchableField(name="section", type=s.String),
        SimpleField(name="doc_id", type=s.String, filterable=True, facetable=True),
        SimpleField(name="revision", type=s.String, filterable=True),
        SimpleField(name="page", type=s.Int32, filterable=True),
        SimpleField(name="chunk_type", type=s.String, filterable=True, facetable=True),
        SimpleField(name="extraction", type=s.String, filterable=True),
        SimpleField(name="is_safety_critical", type=s.Boolean, filterable=True),
        SimpleField(name="source_file", type=s.String),
        SimpleField(name="source_sha256", type=s.String),
        SimpleField(name="figure_path", type=s.String),
        SimpleField(name="ocr_confidence", type=s.Double),
        SearchField(
            name="content_vector",
            type=s.Collection(s.Single),
            searchable=True,
            vector_search_dimensions=EMBED_DIMS,
            vector_search_profile_name="hnsw-profile",
        ),
    ]
    vector = VectorSearch(
        algorithms=[HnswAlgorithmConfiguration(name="hnsw")],
        profiles=[VectorSearchProfile(name="hnsw-profile", algorithm_configuration_name="hnsw")],
    )
    semantic = SemanticSearch(
        configurations=[
            SemanticConfiguration(
                name=SEMANTIC_CONFIG,
                prioritized_fields=SemanticPrioritizedFields(
                    title_field=SemanticField(field_name="section"),
                    content_fields=[SemanticField(field_name="content")],
                    keywords_fields=[SemanticField(field_name="doc_title")],
                ),
            )
        ]
    )
    return SearchIndex(name=name, fields=fields, vector_search=vector, semantic_search=semantic)


def to_document(c: Chunk, vector: list[float]) -> dict:
    return {
        "chunk_id": c.chunk_id,
        "content": c.content,
        "doc_title": c.doc_title,
        "section": c.section,
        "doc_id": c.doc_id,
        "revision": c.revision,
        "page": c.page,
        "chunk_type": c.chunk_type.value,
        "extraction": c.extraction.value,
        "is_safety_critical": c.is_safety_critical,
        "source_file": c.source_file,
        "source_sha256": c.source_sha256,
        "figure_path": c.figure_path or "",
        "ocr_confidence": c.ocr_confidence,
        "content_vector": vector,
    }


def push_to_azure(chunks: list[Chunk], s: Settings) -> int:
    from azure.search.documents import SearchClient
    from azure.search.documents.indexes import SearchIndexClient

    cred = _credential(s)
    SearchIndexClient(s.azure_search_endpoint, cred).create_or_update_index(
        build_index_definition(s.azure_search_index)
    )
    vectors = embed([f"{c.section}\n{c.content}" for c in chunks], s)
    client = SearchClient(s.azure_search_endpoint, s.azure_search_index, cred)
    docs = [to_document(c, v) for c, v in zip(chunks, vectors, strict=True)]
    uploaded = 0
    for i in range(0, len(docs), 500):
        results = client.merge_or_upload_documents(docs[i : i + 500])
        failed = [r.key for r in results if not r.succeeded]
        if failed:
            raise RuntimeError(f"{len(failed)} documents failed to upload, e.g. {failed[:3]}")
        uploaded += len(results)
    return uploaded


class AzureSearchIndex:
    """Hybrid query: keyword + vector, re-ranked by the semantic ranker."""

    def __init__(self, s: Settings):
        from azure.search.documents import SearchClient

        self.s = s
        self.client = SearchClient(s.azure_search_endpoint, s.azure_search_index, _credential(s))

    def search(self, query: str, top_k: int = 6, chunk_types: set[str] | None = None) -> list[Hit]:
        from azure.search.documents.models import VectorizedQuery

        vector = embed([query], self.s)[0]
        flt = None
        if chunk_types:
            flt = " or ".join(f"chunk_type eq '{t}'" for t in sorted(chunk_types))
        results = self.client.search(
            search_text=query,
            vector_queries=[VectorizedQuery(vector=vector, k_nearest_neighbors=50, fields="content_vector")],
            query_type="semantic",
            semantic_configuration_name=SEMANTIC_CONFIG,
            filter=flt,
            top=top_k,
        )
        hits = []
        for r in results:
            chunk = Chunk.from_dict(
                {
                    "chunk_id": r["chunk_id"],
                    "doc_id": r["doc_id"],
                    "doc_title": r["doc_title"],
                    "revision": r["revision"],
                    "source_file": r["source_file"],
                    "source_sha256": r["source_sha256"],
                    "page": r["page"],
                    "chunk_type": r["chunk_type"],
                    "content": r["content"],
                    "section": r["section"],
                    "extraction": r["extraction"],
                    "ocr_confidence": r.get("ocr_confidence"),
                    "figure_path": r.get("figure_path") or None,
                    "is_safety_critical": r["is_safety_critical"],
                }
            )
            # semantic reranker score is 0..4; normalise to 0..1 for the gate
            rerank = r.get("@search.reranker_score")
            conf = (rerank / 4.0) if rerank is not None else min(1.0, r["@search.score"] * 30)
            hits.append(Hit(chunk, float(r["@search.score"]), float(conf)))
        return hits
