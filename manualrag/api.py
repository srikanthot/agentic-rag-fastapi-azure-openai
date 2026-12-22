"""FastAPI service.

    uvicorn manualrag.api:app --port 8000

Endpoints
    GET  /health                liveness + which backends are active
    POST /chat                  one answer with citations (JSON)
    POST /chat/stream           same answer streamed as Server-Sent Events
    GET  /documents             ingestion manifest (documents, OCR pages, counts)
    GET  /figures/{name}        cropped figure image referenced by a citation
"""

from __future__ import annotations

import json
import logging
import time
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from manualrag import __version__
from manualrag.agent import ManualsAgent
from manualrag.config import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("manualrag.api")

app = FastAPI(title="Technical Manuals RAG", version=__version__)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    session_id: str | None = None


@lru_cache(maxsize=1)
def agent() -> ManualsAgent:
    return ManualsAgent()


@app.get("/health")
def health() -> dict:
    s = get_settings()
    return {
        "status": "ok",
        "version": __version__,
        "search_backend": s.search_backend,
        "llm_provider": s.llm_provider,
    }


@app.post("/chat")
def chat(req: ChatRequest) -> dict:
    t0 = time.perf_counter()
    try:
        ans = agent().ask(req.question, req.session_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    log.info(
        "chat gate=%s confidence=%.2f citations=%d latency_ms=%d",
        ans.trace.get("gate"),
        ans.confidence,
        len(ans.citations),
        (time.perf_counter() - t0) * 1000,
    )
    return ans.to_dict()


@app.post("/chat/stream")
def chat_stream(req: ChatRequest) -> StreamingResponse:
    """Streams the answer word by word, then the citations, as SSE events."""
    ans = agent().ask(req.question, req.session_id)

    def events():
        for word in ans.answer.split(" "):
            yield f"event: token\ndata: {json.dumps(word + ' ')}\n\n"
        meta = ans.to_dict()
        meta.pop("answer")
        yield f"event: done\ndata: {json.dumps(meta)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/documents")
def documents() -> dict:
    path = get_settings().chunks_path.parent / "manifest.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Nothing ingested yet")
    return json.loads(path.read_text())


@app.get("/figures/{name}")
def figure(name: str) -> FileResponse:
    figures_dir = get_settings().figures_dir.resolve()
    path = (figures_dir / Path(name).name).resolve()
    if path.parent != figures_dir or not path.exists():
        raise HTTPException(status_code=404, detail="figure not found")
    return FileResponse(path, media_type="image/png")
