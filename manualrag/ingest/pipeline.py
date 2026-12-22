"""Ingestion pipeline: PDFs -> structured, provenance-rich chunks.

    python -m manualrag.cli ingest

Chunking strategy (why it looks like this)
------------------------------------------
* **Section-aware text chunks.** Text is grouped under its numbered heading
  (e.g. "3 Overcurrent protection") and split at ~180 words with overlap, so a
  chunk never mixes two topics and every citation can name its section.
* **Procedures stay whole.** "Step 1..Step N" plus any WARNING in that section
  become one chunk. Splitting a procedure mid-way is how RAG systems drop a
  safety step.
* **Tables are indexed twice:** once whole (for "show me the fuse table") and
  once per row with the header repeated in every row ("kVA: 500 | Bay-O-Net
  sensing fuse: C12 (40 A)"). Row chunks are what make lookups like "fuse for a
  500 kVA unit" retrievable.
* **Figures become text.** Diagram labels, the caption and (optionally) a
  vision-model description are combined into a figure chunk that points to the
  cropped PNG, so the UI can show the drawing next to the answer.
* **Revisions are tracked.** If two files carry the same document id, older
  revisions are marked superseded and kept out of the index.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import statistics
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from manualrag.config import Settings
from manualrag.ingest.extract import Line, PageData, extract_document
from manualrag.models import Chunk, ChunkType, Extraction

log = logging.getLogger(__name__)

DOC_ID_RE = re.compile(r"\b([A-Z]{2,}-[A-Z]{2}-\d{3})\b")
REV_RE = re.compile(r"\bRev(?:ision)?\.?\s+([A-Z0-9]{1,3})\b")
HEADING_RE = re.compile(r"^\d+(\.\d+)*\s+[A-Z]")
STEP_RE = re.compile(r"^Step\s+\d+\.", re.I)
SAFETY_RE = re.compile(r"\b(WARNING|DANGER|CAUTION|LOTO|lockout|energized|arc[- ]flash|hot stick|de-energize)\b", re.I)
CHUNKER_VERSION = "1.0"  # bump when chunking rules change so runs can be compared
FOOTER_MARGIN = 55  # points from the bottom edge
MAX_WORDS, OVERLAP_WORDS = 180, 30


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _doc_meta(pages: list[PageData], path: Path) -> tuple[str, str, str]:
    first = " ".join(ln.text for ln in pages[0].lines[:12]) if pages else ""
    m = DOC_ID_RE.search(first) or DOC_ID_RE.search(path.stem)
    doc_id = m.group(1) if m else path.stem
    rev_m = REV_RE.search(first) or REV_RE.search(path.stem.replace("_", " "))
    revision = rev_m.group(1) if rev_m else "0"
    title = doc_id
    lines = pages[0].lines[:12] if pages else []
    for i, ln in enumerate(lines):
        if doc_id in ln.text and ":" in ln.text:
            title = ln.text.split(":", 1)[1].strip()
            # titles can wrap onto a second line of the same font size
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            if nxt and abs(nxt.size - ln.size) < 0.5 and not REV_RE.search(nxt.text):
                title = f"{title} {nxt.text}"
            break
    return doc_id, revision, title


def _word_windows(text: str) -> list[str]:
    words = text.split()
    if len(words) <= MAX_WORDS:
        return [text]
    out, i = [], 0
    while i < len(words):
        out.append(" ".join(words[i : i + MAX_WORDS]))
        if i + MAX_WORDS >= len(words):
            break
        i += MAX_WORDS - OVERLAP_WORDS
    return out


class _Builder:
    """Accumulates chunks for one document while walking its pages."""

    def __init__(self, doc_id: str, title: str, rev: str, path: Path, sha: str):
        self.base = dict(doc_id=doc_id, doc_title=title, revision=rev, source_file=path.name, source_sha256=sha)
        self.chunks: list[Chunk] = []
        self.section = ""
        self.paragraphs: list[tuple[int, str]] = []  # (page, text)
        self.steps: list[tuple[int, str]] = []
        self.warnings: list[str] = []
        self.warn_page = 1
        self.page_extraction = Extraction.NATIVE
        self.page_conf: float | None = None

    def _add(self, page: int, ctype: ChunkType, content: str, **kw) -> None:
        n = len(self.chunks)
        cid = f"{self.base['doc_id']}-r{self.base['revision']}-p{page}-{ctype.value}-{n:03d}"
        kw.setdefault("section", self.section)
        kw.setdefault("extraction", self.page_extraction)
        kw.setdefault("ocr_confidence", self.page_conf)
        kw.setdefault("is_safety_critical", bool(SAFETY_RE.search(content)))
        self.chunks.append(Chunk(chunk_id=cid, page=page, chunk_type=ctype, content=content, **self.base, **kw))

    def add_paragraph(self, page: int, text: str) -> None:
        if STEP_RE.match(text):
            self.steps.append((page, text))
        elif text.upper().startswith(("WARNING", "DANGER", "CAUTION")):
            self.warnings.append(text)
            self.warn_page = page
        else:
            self.paragraphs.append((page, text))

    def flush_section(self) -> None:
        if self.steps:
            page = self.steps[0][0]
            body = "\n".join(self.warnings + [s for _, s in self.steps])
            self._add(page, ChunkType.PROCEDURE, f"{self.section}\n{body}", is_safety_critical=True)
        elif self.warnings:
            page = self.paragraphs[0][0] if self.paragraphs else self.warn_page
            self.paragraphs.insert(0, (page, " ".join(self.warnings)))
        if self.paragraphs:
            by_page: dict[int, list[str]] = {}
            for p, t in self.paragraphs:
                by_page.setdefault(p, []).append(t)
            for p, texts in by_page.items():
                for window in _word_windows(" ".join(texts)):
                    prefix = f"{self.section}. " if self.section else ""
                    self._add(p, ChunkType.TEXT, prefix + window)
        self.paragraphs, self.steps, self.warnings = [], [], []

    def add_table(self, page: int, caption: str, header: list[str], rows: list[list[str]], bbox) -> None:
        caption = caption or "Table"
        md = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        md += ["| " + " | ".join(r) + " |" for r in rows]
        self._add(page, ChunkType.TABLE, f"{caption}\n" + "\n".join(md), bbox=list(bbox), table_header=header)
        for r in rows:
            pairs = "; ".join(f"{h}: {v}" for h, v in zip(header, r, strict=False) if v)
            self._add(
                page,
                ChunkType.TABLE_ROW,
                f"{caption} ({self.base['doc_title']}). {pairs}",
                bbox=list(bbox),
                table_header=header,
            )

    def add_figure(
        self, page: int, caption: str, kind: str, labels: list[str], png: str | None, bbox, vision: str | None
    ) -> None:
        caption = caption or "Figure"
        ftype = "line chart" if kind == "raster" else "line drawing / diagram"
        content = f"{caption}. Type: {ftype}. Labels and components: " + "; ".join(labels)
        if vision:
            content += f"\nDescription: {vision}"
        self._add(
            page,
            ChunkType.FIGURE,
            content,
            bbox=list(bbox),
            figure_path=png,
            extraction=Extraction.VISION if vision else self.page_extraction,
        )


def _body_lines(page: PageData, page_height: float) -> list[Line]:
    """Lines that belong to running text: not footers, captions, table cells
    or figure labels."""
    table_boxes = [t.bbox for t in page.tables]
    captions = {t.caption for t in page.tables} | {f.caption for f in page.figures}
    label_keys = {(lbl, i) for i, f in enumerate(page.figures) for lbl in f.labels}
    out = []
    for ln in page.lines:
        if ln.bbox[1] > page_height - FOOTER_MARGIN or ln.text in captions:
            continue
        cy = (ln.bbox[1] + ln.bbox[3]) / 2
        cx = (ln.bbox[0] + ln.bbox[2]) / 2
        if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in table_boxes):
            continue
        if any(
            (ln.text, i) in label_keys and f.bbox[0] <= cx <= f.bbox[2] and f.bbox[1] <= cy <= f.bbox[3]
            for i, f in enumerate(page.figures)
        ):
            continue
        out.append(ln)
    return out


def _section_at(headings: list[tuple[float, str]], y: float, carried: str) -> str:
    """Section in force at vertical position y on a page."""
    current = carried
    for hy, text in headings:
        if hy <= y:
            current = text
    return current


def chunk_document(path: Path, settings: Settings, describe_figure=None) -> tuple[list[Chunk], dict]:
    sha = sha256_file(path)
    pages = extract_document(path, settings.figures_dir, settings.ocr_dpi)
    doc_id, rev, title = _doc_meta(pages, path)
    b = _Builder(doc_id, title, rev, path, sha)

    sizes = [ln.size for p in pages for ln in p.lines]
    body_size = statistics.median(sizes) if sizes else 10.0
    for page in pages:
        b.page_extraction = Extraction.OCR if page.ocr else Extraction.NATIVE
        b.page_conf = round(page.ocr_confidence, 1) if page.ocr_confidence else None
        para: list[str] = []
        section_at_top = b.section
        headings: list[tuple[float, str]] = []

        def end_para(para: list[str] = para, pg: int = page.number) -> None:
            if para:
                b.add_paragraph(pg, " ".join(para))
                para.clear()

        prev: Line | None = None
        for ln in _body_lines(page, page.height):
            is_heading = HEADING_RE.match(ln.text) and ln.size >= body_size + 1.5 and len(ln.text) < 90
            if is_heading:
                end_para()
                b.flush_section()
                b.section = ln.text
                headings.append((ln.bbox[1], ln.text))
                prev = None
                continue
            new_para = (
                prev is None
                or STEP_RE.match(ln.text)
                or ln.text.upper().startswith(("WARNING", "DANGER", "CAUTION"))
                or ln.bbox[1] - prev.bbox[3] > 6
            )
            if new_para:
                end_para()
            para.append(ln.text)
            prev = ln
        end_para()

        running_section = b.section
        for t in page.tables:
            b.section = _section_at(headings, t.bbox[1], section_at_top)
            b.add_table(page.number, t.caption, t.header, t.rows, t.bbox)
        for f in page.figures:
            b.section = _section_at(headings, f.bbox[1], section_at_top)
            vision = describe_figure(f.png_path, f.caption, f.labels) if describe_figure and f.png_path else None
            b.add_figure(page.number, f.caption, f.kind, f.labels, f.png_path, f.bbox, vision)
        b.section = running_section
    b.flush_section()

    manifest = {
        "doc_id": doc_id,
        "title": title,
        "revision": rev,
        "source_file": path.name,
        "source_sha256": sha,
        "pages": len(pages),
        "ocr_pages": [p.number for p in pages if p.ocr],
        "mean_ocr_confidence": (
            round(statistics.mean(p.ocr_confidence for p in pages if p.ocr), 1) if any(p.ocr for p in pages) else None
        ),
        "tables": sum(len(p.tables) for p in pages),
        "figures": sum(len(p.figures) for p in pages),
        "chunks_by_type": dict(Counter(c.chunk_type.value for c in b.chunks)),
    }
    return b.chunks, manifest


def _rev_key(rev: str) -> tuple:
    return (len(rev), rev)  # A < B < ... < Z < AA


def mark_superseded(chunks: list[Chunk]) -> list[str]:
    latest: dict[str, str] = {}
    for c in chunks:
        if c.doc_id not in latest or _rev_key(c.revision) > _rev_key(latest[c.doc_id]):
            latest[c.doc_id] = c.revision
    superseded = set()
    for c in chunks:
        if c.revision != latest[c.doc_id]:
            c.superseded = True
            superseded.add(f"{c.doc_id} Rev {c.revision}")
    return sorted(superseded)


def run_ingestion(settings: Settings, describe_figure=None) -> dict:
    pdfs = sorted(settings.manuals_dir.glob("*.pdf"))
    if not pdfs:
        raise FileNotFoundError(f"No PDFs in {settings.manuals_dir}. Run `python -m manualrag.cli generate` first.")
    all_chunks: list[Chunk] = []
    manifests = []
    for pdf in pdfs:
        log.info("ingesting %s", pdf.name)
        chunks, manifest = chunk_document(pdf, settings, describe_figure)
        all_chunks += chunks
        manifests.append(manifest)
    superseded = mark_superseded(all_chunks)

    settings.chunks_path.parent.mkdir(parents=True, exist_ok=True)
    with settings.chunks_path.open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c.to_dict()) + "\n")
    run = {
        "ingested_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "chunker_version": CHUNKER_VERSION,
        "chunking": {"max_words": MAX_WORDS, "overlap_words": OVERLAP_WORDS},
        "documents": manifests,
        "superseded_revisions": superseded,
        "total_chunks": len(all_chunks),
        "indexable_chunks": sum(not c.superseded for c in all_chunks),
    }
    (settings.chunks_path.parent / "manifest.json").write_text(json.dumps(run, indent=2))
    return run


def load_chunks(settings: Settings, include_superseded: bool = False) -> list[Chunk]:
    if not settings.chunks_path.exists():
        raise FileNotFoundError(f"{settings.chunks_path} not found. Run `python -m manualrag.cli ingest`.")
    chunks = [Chunk.from_dict(json.loads(line)) for line in settings.chunks_path.open(encoding="utf-8")]
    return chunks if include_superseded else [c for c in chunks if not c.superseded]
