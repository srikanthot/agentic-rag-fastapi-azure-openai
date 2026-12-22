"""Offline hybrid retriever: BM25 (keyword) + TF-IDF cosine (lexical-semantic),
fused with Reciprocal Rank Fusion.

This mirrors what Azure AI Search does with hybrid search (BM25 + vectors +
RRF) closely enough that the agent, the confidence gate and the evaluation
harness behave the same way with or without cloud credentials.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
from rank_bm25 import BM25Okapi
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel

from manualrag.models import Chunk

TOKEN_RE = re.compile(r"[a-z0-9]+(?:[./-][a-z0-9]+)*")
STOP = set(
    [
        "a",
        "an",
        "the",
        "of",
        "to",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "in",
        "on",
        "at",
        "for",
        "with",
        "that",
        "this",
        "it",
        "as",
        "by",
        "from",
        "what",
        "which",
        "who",
        "how",
        "when",
        "where",
        "do",
        "does",
        "should",
        "i",
        "we",
        "you",
        "my",
        "our",
        "can",
        "have",
        "has",
        "had",
        "used",
        "use",
        "tell",
        "me",
        "about",
        "there",
        "any",
    ]
)
RRF_K = 60


def _stem(t: str) -> str:
    # light plural folding: "ratings" -> "rating", "transformers" -> "transformer"
    if len(t) > 4 and t.endswith("s") and not t.endswith("ss") and t.isalpha():
        return t[:-1]
    return t


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in TOKEN_RE.findall(text.lower()) if t not in STOP]


def _index_text(c: Chunk) -> str:
    # title + section give every chunk enough context to match broad questions
    return f"{c.doc_id} {c.doc_title} {c.section} {c.content}"


@dataclass
class Hit:
    chunk: Chunk
    score: float  # fused RRF score
    confidence: float  # 0..1 evidence coverage of the query by this chunk


class LocalHybridIndex:
    def __init__(self, chunks: list[Chunk]):
        if not chunks:
            raise ValueError("cannot build an index from zero chunks")
        self.chunks = chunks
        texts = [_index_text(c) for c in chunks]
        self.bm25 = BM25Okapi([tokenize(t) for t in texts])
        self.tfidf = TfidfVectorizer(
            tokenizer=tokenize, lowercase=False, ngram_range=(1, 2), sublinear_tf=True, token_pattern=None
        )
        self.matrix = self.tfidf.fit_transform(texts)
        vocab = self.tfidf.vocabulary_
        self.idf = {t: float(self.tfidf.idf_[i]) for t, i in vocab.items() if " " not in t}
        self.idf_unknown = float(self.tfidf.idf_.max()) + 1.0
        self.token_sets = [set(tokenize(t)) for t in texts]

    def coverage(self, q_tokens: list[str], i: int) -> float:
        """IDF-weighted share of query terms present in chunk i.

        Rare terms (ratings like "500", device names like "51P") dominate the
        weight, so a chunk about a 500 kVA unit gives low coverage for a
        question about 2500 kVA. Terms never seen in the corpus get the highest
        weight, which is what pushes off-topic questions to near zero.
        """
        weights = {t: self.idf.get(t, self.idf_unknown) for t in set(q_tokens)}
        total = sum(weights.values()) or 1.0
        return sum(w for t, w in weights.items() if t in self.token_sets[i]) / total

    # ------------------------------------------------------------------ #
    def search(self, query: str, top_k: int = 6, chunk_types: set[str] | None = None) -> list[Hit]:
        q_tokens = tokenize(query)
        if not q_tokens:
            return []
        bm25 = np.asarray(self.bm25.get_scores(q_tokens))
        cos = linear_kernel(self.tfidf.transform([query]), self.matrix).ravel()

        allowed = np.ones(len(self.chunks), dtype=bool)
        if chunk_types:
            allowed = np.array([c.chunk_type.value in chunk_types for c in self.chunks])

        fused = np.zeros(len(self.chunks))
        for scores in (bm25, cos):
            order = np.argsort(-scores)
            ranks = np.empty_like(order)
            ranks[order] = np.arange(1, len(order) + 1)
            fused += np.where(scores > 0, 1.0 / (RRF_K + ranks), 0.0)
        fused[~allowed] = 0

        best = [i for i in np.argsort(-fused) if fused[i] > 0][:top_k]
        return [Hit(self.chunks[i], float(fused[i]), self.coverage(q_tokens, i)) for i in best]

    # ------------------------------------------------------------------ #
    def save(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "local_index.joblib"
        joblib.dump(self, path)
        return path

    @staticmethod
    def load(directory: Path) -> LocalHybridIndex:
        path = directory / "local_index.joblib"
        if not path.exists():
            raise FileNotFoundError(f"{path} not found. Run `python -m manualrag.cli index`.")
        return joblib.load(path)
