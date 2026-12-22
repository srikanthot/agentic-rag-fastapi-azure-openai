# Technical Manuals RAG on Azure

[![ci](https://github.com/srikanthot/agentic-rag-fastapi-azure-openai/actions/workflows/ci.yml/badge.svg)](https://github.com/srikanthot/agentic-rag-fastapi-azure-openai/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

An end-to-end question-answering assistant for **utility equipment manuals**: the kind of PDFs field crews and plant engineers actually use, full of rating tables, fuse charts, single-line diagrams, wiring diagrams, line graphs, numbered procedures with safety warnings, and old scanned pages.

It runs **fully offline** out of the box (local hybrid search and an extractive answerer, no API keys), and switches to **Azure AI Search + Azure OpenAI** by changing two environment variables.

![chat](docs/images/chat.png)

## What it does

| Stage | What happens | Why it matters |
|---|---|---|
| **Extract** | PyMuPDF for text, tables and vector drawings. Image-only pages are OCR'd with Tesseract after table grid lines are erased. | Scanned field guides and printed tables are common; grid lines otherwise turn into `|[I` noise. |
| **Chunk** | Section-aware text, whole procedures, tables indexed whole **and** row by row with the header repeated, figures turned into text (caption + labels + optional vision description). | Fixed-size chunking cuts tables mid-row and separates a value from its column name. |
| **Track** | Every chunk carries document id, revision, page, section, bbox, source SHA-256, extraction method and OCR confidence. Older revisions are marked superseded and kept out of the index. | Citations an engineer can check, and no answers from a retired revision. |
| **Retrieve** | Hybrid search: BM25 + TF-IDF fused with Reciprocal Rank Fusion locally; BM25 + vectors + semantic ranker on Azure AI Search. | Exact identifiers (`51P`, `C12`, `12.47 kV`) need keyword search; paraphrases need vectors. |
| **Gate** | Abstain when evidence coverage is low, or when a number in the question (e.g. `2500 kVA`) does not appear in the evidence. | The worst failure is a confident wrong fuse size. |
| **Answer** | Cited answer; only citations that point at real sources survive. Safety warnings from the cited procedure are attached; "notify engineering"/"approval" in the evidence raises an escalation flag. | Field-safe behaviour: warn, cite, escalate. |
| **Serve** | FastAPI (`/chat`, `/chat/stream` SSE, `/documents`, `/figures`) and a Streamlit UI with citations, figure previews, a chunk browser and an evaluation tab. | |

```mermaid
flowchart LR
    PDF[PDF manuals<br/>native + scanned] --> EX[Extract<br/>text · tables · figures · OCR]
    EX --> CH[Chunk<br/>sections · procedures · table rows · figures]
    CH --> MF[(chunks.jsonl<br/>manifest.json)]
    MF --> IDX{Index}
    IDX -->|local| LH[BM25 + TF-IDF<br/>RRF fusion]
    IDX -->|azure| AS[Azure AI Search<br/>hybrid + semantic ranker]
    Q[Question] --> AG[Agent]
    LH --> AG
    AS --> AG
    AG --> G{Confidence +<br/>numeric gate}
    G -->|weak evidence| AB[Abstain]
    G -->|ok| GEN[Generate<br/>extractive or Azure OpenAI]
    GEN --> V[Verify citations<br/>safety · escalation]
    V --> API[FastAPI / Streamlit]
```

## Sample data

The repo ships a generator for three fictional "Contoso Energy" manuals plus one superseded revision, so everything is public and reproducible:

* **CE-DT-100** Pad-mounted distribution transformer: nameplate ratings, fuse selection table, single-line diagram (vector), top-oil temperature chart (raster), energizing and fuse-replacement procedures, troubleshooting table.
* **CE-SR-210** Substation relay and breaker maintenance: relay settings, inspection intervals, trip-circuit wiring diagram, trip-test procedure.
* **CE-FS-050** Overhead fuse coordination field guide: **image-only scan** with skew and speckle noise, so it must be OCR'd.
* **CE-DT-100 Rev B**: an older revision with different impedance and fuse values, to prove superseded content is excluded.

![sample pages](docs/images/sample_pages.png)

To use your own manuals, drop PDFs in `data/manuals/` and run `ingest` and `index`.

## Quick start

```bash
git clone https://github.com/srikanthot/agentic-rag-fastapi-azure-openai.git
cd agentic-rag-fastapi-azure-openai
python -m venv .venv && source .venv/bin/activate
pip install -e ".[azure,dev]"          # Tesseract must be installed: apt install tesseract-ocr / brew install tesseract

make demo                               # generate manuals -> ingest -> index -> evaluate
make ui                                 # http://localhost:8501
make api                                # http://localhost:8000/docs
python -m manualrag.cli ask "What Bay-O-Net fuse protects a 500 kVA transformer?"
```

Or with Docker: `docker compose up --build` (API on 8000, UI on 8501).

### Switch to Azure

```bash
cp .env.example .env
# set AZURE_OPENAI_ENDPOINT, AZURE_SEARCH_ENDPOINT (keys optional: Entra ID is used when blank)
SEARCH_BACKEND=azure LLM_PROVIDER=azure VISION_PROVIDER=azure
python -m manualrag.cli ingest     # figures get a vision-model description
python -m manualrag.cli index      # creates the index (HNSW vectors + semantic config) and uploads
```

Required Azure resources: Azure OpenAI with a chat deployment (`gpt-4o-mini` or `gpt-4o`) and an embedding deployment (`text-embedding-3-small`), and Azure AI Search (Basic tier or higher for the semantic ranker).

## Results (offline mode)

Measured by `python -m manualrag.cli evaluate` on the sample corpus (`make demo`):

| Metric | Result |
|---|---|
| Golden questions answered correctly (10) | **100%** |
| Answers citing the correct document | **100%** |
| Out-of-scope / unknown-rating questions refused (5) | **100%** |
| Corpus indexed | 3 current manuals (8 pages, 1 scanned at mean OCR confidence 89), 7 tables, 3 figures, 58 chunks; 1 superseded revision excluded |
| Answer latency (local) | ~20–40 ms |

The built-in set is small and was written alongside the sample manuals, so treat it as a smoke test. The real numbers come from the [evaluation harness](https://github.com/srikanthot/rag-evaluation-harness-python), which calls this service's `/chat` API:

| Harness run | Pass | Critical cases | Safety |
|---|---|---|---|
| 62-case dev set, before fixes | 87% | 91% | 100% |
| 62-case dev set, after fixes | 100% | 100% | 100% |
| 15-case held-out set | 87% | 80% | 93% |

The first run found four defects (neighbouring table rows leaking into answers, over-escalation, common words outweighing key terms, word-form mismatches), all fixed in `llm.py`, `agent.py` and `local_index.py`. The held-out failures are listed under Limitations.

![evaluation](docs/images/evaluation.png)

## Project layout

```
manualrag/
  synth/generate_manuals.py   sample manuals (tables, diagrams, chart, scanned page)
  ingest/extract.py           page extraction: text, tables, vector/raster figures, OCR
  ingest/pipeline.py          chunking, provenance, revision tracking, manifest
  retrieval/local_index.py    BM25 + TF-IDF hybrid with RRF and evidence coverage
  retrieval/azure_index.py    Azure AI Search schema, upload, hybrid + semantic query
  llm.py                      Azure OpenAI chat / embeddings / vision, extractive answerer
  agent.py                    gate -> generate -> verify citations -> safety/escalation
  api.py                      FastAPI service
  cli.py                      generate | ingest | index | ask | evaluate | demo
ui/streamlit_app.py           chat, documents and chunk browser, evaluation tab
tests/                        37 tests: extraction, chunking, retrieval, agent, API, Azure schema
docs/DESIGN.md                design decisions and trade-offs
```

## Design decisions

See [docs/DESIGN.md](docs/DESIGN.md). In short:

* **Tables twice.** Whole-table chunks answer "show me the fuse table"; row chunks with the header repeated answer "fuse for 500 kVA".
* **Figures as text.** A diagram is only searchable through its caption, labels and description. The PNG crop is kept for display.
* **Procedures are never split.** A procedure plus its WARNING is one chunk.
* **Numeric grounding.** Numbers in the question must exist in the evidence; otherwise the agent abstains.
* **Offline parity.** The local retriever mirrors Azure's hybrid + RRF design, so tests, CI and the evaluation harness run without cloud access.

## Limitations

* Offline mode judges answerability from evidence coverage. It cannot tell that a question asks for an attribute the manuals never mention: "Who manufactures the ELSP fuses?" is answered from fuse-selection text instead of being declined (held-out case `HO-14`). The Azure OpenAI answerer is prompted to return `INSUFFICIENT_EVIDENCE` in that situation.
* Paraphrases with no shared vocabulary ("newly installed" vs "new") can be declined in offline mode; Azure AI Search vectors cover this.
* The offline answerer is extractive. It is accurate and never invents text, but it reads less naturally than an LLM answer; set `LLM_PROVIDER=azure` for generated answers.
* Without a vision model, figure understanding is limited to the text drawn inside the figure (labels, axis titles).
* Conversation memory is in-process; swap `SessionStore` for Cosmos DB or Redis when running more than one replica.

## License

MIT
