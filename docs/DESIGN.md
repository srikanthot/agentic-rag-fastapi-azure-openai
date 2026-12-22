# Design notes

## Problem

Technical manuals break naive RAG in predictable ways:

1. **Tables.** A value such as `C12 (40 A)` means nothing without its row (`500 kVA`) and column (`Bay-O-Net sensing fuse`). Fixed-size chunking separates them.
2. **Diagrams.** Single-line and wiring diagrams are vector drawings. A text-only pipeline either ignores them or emits their labels as random words in the middle of a paragraph.
3. **Scans.** Older field guides exist only as images. Tesseract reads table borders as characters and merges cells.
4. **Procedures.** Splitting "Step 1..Step 4" across chunks can drop the WARNING or a step.
5. **Revisions.** Two revisions of the same manual can disagree. The older one must not be used.
6. **Wrong-but-confident answers.** "Fuse for a 2500 kVA transformer" will happily retrieve the 500 kVA row.

## Options considered

| Concern | Options | Chosen | Why |
|---|---|---|---|
| PDF parsing | Azure Document Intelligence layout model; Docling/Unstructured; PyMuPDF | **PyMuPDF** + Tesseract (Document Intelligence is a drop-in for production scale) | Runs offline and in CI; gives text spans with font size, `find_tables`, and vector drawings |
| Scanned tables | OCR as-is; layout model; erase rules then OCR + gap-based columns | **Erase rules with morphology, then cluster columns from data rows** | Header words are packed tightly, so columns are inferred from the data rows and header words are assigned by x position |
| Figures | Ignore; page screenshot embedding; caption + labels + vision description | **Caption + labels (+ vision description when enabled)** | Searchable text, cheap, and the PNG crop is kept for the UI |
| Table chunking | Whole table; per row; both | **Both** | Whole tables for "show me", rows for lookups |
| Retrieval | Vector only; BM25 only; hybrid | **Hybrid** (RRF), semantic ranker on Azure | Identifiers need keyword search; paraphrases need vectors |
| Abstention | None; LLM self-check; retrieval-score threshold | **IDF-weighted evidence coverage + numeric grounding**, and the LLM may still answer `INSUFFICIENT_EVIDENCE` | Explainable, deterministic, testable |

## Confidence gate

For a question with terms *q* and a retrieved chunk *c*:

    coverage(q, c) = Σ idf(t) for t in q ∩ c  /  Σ idf(t) for t in q

Terms never seen in the corpus get the maximum IDF, so off-topic questions score near zero. The agent abstains when the best coverage is below `MIN_CONFIDENCE` (default 0.35). It also abstains when any number in the question is missing from the retrieved evidence.

On Azure the semantic reranker score (0-4) is normalised to 0-1 and used in place of coverage. Recalibrate `MIN_CONFIDENCE` on your own data when switching backends.

## Provenance

Every chunk carries `doc_id`, `revision`, `page`, `section`, `bbox`, `source_file`, `source_sha256`, `extraction` (`native` / `ocr` / `vision`) and `ocr_confidence`. `manifest.json` records the chunker version and settings, per-document counts, OCR pages and superseded revisions, so two ingestion runs can be compared.

## Safety and escalation

* A chunk is safety-critical if it contains WARNING / DANGER / CAUTION, LOTO, energized-work or arc-flash language. When a cited chunk is safety-critical, its WARNING lines are returned as `safety_notice`.
* If cited evidence contains "notify engineering", "engineering review", "approval from", "remove from service" or "notify the system operator", `escalate=true`.

## What changes for production

* Swap PyMuPDF/Tesseract for Azure Document Intelligence on large or messy corpora (keep the same chunker).
* Run ingestion as an Azure Function on blob events; persist `chunks.jsonl` per run for diffing.
* Replace `SessionStore` with Cosmos DB.
* Track answer quality with the evaluation harness on every change to prompts, models, retrieval or data.
