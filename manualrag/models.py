"""Core data model: every retrievable record is a `Chunk` with full provenance."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from enum import StrEnum


class ChunkType(StrEnum):
    TEXT = "text"
    PROCEDURE = "procedure"
    TABLE = "table"
    TABLE_ROW = "table_row"
    FIGURE = "figure"


class Extraction(StrEnum):
    NATIVE = "native"  # PDF text layer
    OCR = "ocr"  # Tesseract on a rendered page
    VISION = "vision"  # multimodal LLM description of a figure


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str  # e.g. CE-DT-100
    doc_title: str
    revision: str
    source_file: str
    source_sha256: str
    page: int  # 1-based
    chunk_type: ChunkType
    content: str
    section: str = ""
    extraction: Extraction = Extraction.NATIVE
    ocr_confidence: float | None = None
    bbox: list[float] | None = None  # [x0, y0, x1, y1] in PDF points
    figure_path: str | None = None  # PNG crop of a figure, for the UI
    table_header: list[str] = field(default_factory=list)
    is_safety_critical: bool = False
    superseded: bool = False

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(" ".join(self.content.lower().split()).encode()).hexdigest()[:16]

    def citation(self) -> str:
        sec = f", {self.section}" if self.section else ""
        return f"{self.doc_id} Rev {self.revision}, p.{self.page}{sec}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["chunk_type"] = str(self.chunk_type)
        d["extraction"] = str(self.extraction)
        d["content_hash"] = self.content_hash
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Chunk:
        d = {k: v for k, v in d.items() if k != "content_hash"}
        d["chunk_type"] = ChunkType(d["chunk_type"])
        d["extraction"] = Extraction(d["extraction"])
        return cls(**d)


@dataclass
class Citation:
    ref: int
    chunk_id: str
    citation: str
    snippet: str
    chunk_type: str
    figure_path: str | None = None


@dataclass
class Answer:
    question: str
    answer: str
    citations: list[Citation]
    abstained: bool = False
    escalate: bool = False
    safety_notice: str | None = None
    confidence: float = 0.0
    trace: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)
