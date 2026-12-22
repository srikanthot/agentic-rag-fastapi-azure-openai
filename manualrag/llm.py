"""LLM access: Azure OpenAI (chat, embeddings, vision) or a deterministic
offline answerer.

The offline answerer is extractive: it never invents text, it only selects the
most relevant sentences / table cells from the retrieved chunks and cites them.
That makes it a safe default and a stable baseline for evaluation.
"""

from __future__ import annotations

import base64
import logging
import re
from functools import lru_cache
from pathlib import Path

from manualrag.config import Settings
from manualrag.retrieval.local_index import tokenize

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a technical assistant for utility field crews and engineers.
Answer ONLY from the numbered sources provided. Rules:
- Cite every factual statement with its source number in square brackets, e.g. [2].
- Quote ratings, settings and limits exactly as written (units included).
- If the sources do not contain the answer, reply exactly: INSUFFICIENT_EVIDENCE
- For any work on equipment, repeat the safety warnings that appear in the sources.
- Never guess a rating, fuse size or setting. Never give advice beyond the sources.
Keep answers short: one to five sentences, or numbered steps for procedures."""


@lru_cache(maxsize=1)
def azure_openai_client(endpoint: str, api_key: str, api_version: str):
    from openai import AzureOpenAI

    if api_key:
        return AzureOpenAI(azure_endpoint=endpoint, api_key=api_key, api_version=api_version)
    from azure.identity import DefaultAzureCredential, get_bearer_token_provider

    token_provider = get_bearer_token_provider(DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
    return AzureOpenAI(azure_endpoint=endpoint, azure_ad_token_provider=token_provider, api_version=api_version)


def _client(s: Settings):
    if not s.azure_openai_endpoint:
        raise RuntimeError("AZURE_OPENAI_ENDPOINT is not set")
    return azure_openai_client(s.azure_openai_endpoint, s.azure_openai_api_key, s.azure_openai_api_version)


def embed(texts: list[str], s: Settings) -> list[list[float]]:
    client = _client(s)
    out: list[list[float]] = []
    for i in range(0, len(texts), 64):
        resp = client.embeddings.create(model=s.azure_openai_embed_deployment, input=texts[i : i + 64])
        out.extend(d.embedding for d in resp.data)
    return out


def describe_figure_azure(s: Settings):
    """Return a callable that describes a figure PNG with a vision model."""

    def describe(png_path: str, caption: str, labels: list[str]) -> str | None:
        try:
            b64 = base64.b64encode(Path(png_path).read_bytes()).decode()
            prompt = (
                f"This is '{caption}' from a utility equipment manual. Labels found: {labels}. "
                "Describe the diagram for a technician in 3-5 factual sentences: what components "
                "are shown, how they connect, and any ratings. Do not guess values not shown."
            )
            resp = _client(s).chat.completions.create(
                model=s.azure_openai_chat_deployment,
                temperature=0,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }
                ],
            )
            return resp.choices[0].message.content.strip()
        except Exception as exc:  # vision is best-effort; ingestion must not fail
            log.warning("figure description failed for %s: %s", png_path, exc)
            return None

    return describe


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #
def _sources_block(sources: list[tuple[int, str, str]]) -> str:
    return "\n\n".join(f"[{n}] ({cite})\n{text}" for n, cite, text in sources)


def generate_azure(question: str, sources, history: list[dict], s: Settings) -> str:
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}]
    for turn in history[-4:]:
        msgs.append({"role": turn["role"], "content": turn["content"]})
    msgs.append({"role": "user", "content": f"Sources:\n{_sources_block(sources)}\n\nQuestion: {question}"})
    resp = _client(s).chat.completions.create(
        model=s.azure_openai_chat_deployment, temperature=0, max_tokens=600, messages=msgs
    )
    return resp.choices[0].message.content.strip()


FIGURE_Q_RE = re.compile(r"\b(diagram|drawing|figure|chart|graph|schematic|show)\b", re.I)
_SENT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def generate_extractive(question: str, sources: list[tuple[int, str, str, str]]) -> str:
    """Deterministic answer built only from source text.

    sources: (ref, citation, text, chunk_type)
    """
    q = set(tokenize(question))

    def overlap(tokens: set[str]) -> float:
        # identifiers and ratings ("lbs-2", "500", "51p") matter more than words
        w = {t: (3.0 if any(ch.isdigit() for ch in t) else 1.0) for t in q}
        return sum(v for t, v in w.items() if t in tokens) / (sum(w.values()) or 1.0)

    candidates: list[tuple[float, int, str]] = []
    for ref, _cite, text, ctype in sources:
        if ctype == "procedure":
            lines = [ln for ln in text.splitlines()[1:] if ln.strip()]
            score = overlap(set(tokenize(text))) + 0.3 + 0.2 / ref
            candidates.append((score, ref, "\n".join(lines)))
            continue
        if ctype == "table_row":
            caption, _, pairs = text.partition("). ")
            score = overlap(set(tokenize(text))) + 0.1 + 0.2 / ref
            candidates.append((score, ref, f"{caption.split(' (')[0]}: {pairs or text}"))
            continue
        if ctype == "table":
            continue  # whole tables are shown in the UI; rows carry the facts
        if ctype == "figure":
            caption, _, rest = text.partition(". Type: ")
            labels = rest.split("Labels and components: ", 1)[-1].split("\n")[0]
            score = overlap(set(tokenize(text))) + 0.2 / ref + (0.4 if FIGURE_Q_RE.search(question) else 0)
            candidates.append((score, ref, f"{caption} shows: {labels}"))
            continue
        for sent in _SENT_RE.split(text):
            sent = sent.strip()
            if len(sent) < 25:
                continue
            score = overlap(set(tokenize(sent))) + 0.2 / ref
            if score > 0.2 / ref:
                candidates.append((score, ref, sent))
    if not candidates:
        return "INSUFFICIENT_EVIDENCE"
    candidates.sort(key=lambda c: -c[0])
    best = candidates[0][0]
    picked, seen = [], set()
    for score, ref, sent in candidates:
        if score < best * 0.6 or len(picked) == 3 or sent in seen:
            continue
        picked.append(f"{sent.rstrip('.')}. [{ref}]")
        seen.add(sent)
    return "\n\n".join(picked)
