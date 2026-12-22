"""The answering agent: retrieve -> gate -> generate -> verify citations.

Behaviour that matters in a plant or field setting:

* **Confidence gate.** If retrieval does not find strong evidence, the agent
  abstains instead of guessing a rating or a fuse size.
* **Citations are verified.** Only source numbers that were actually provided
  survive; an answer with no valid citation is treated as unsupported.
* **Safety first.** When the evidence is safety-critical (energized work,
  LOTO, arc flash), the matching warnings are attached to the answer.
* **Escalation.** When the cited evidence says a decision needs engineering
  review or approval, the answer is flagged for a human.
* **Follow-ups.** Short follow-up questions ("and for 750 kVA?") are expanded
  with the previous question so retrieval keeps the context.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import defaultdict, deque

from manualrag.config import Settings, get_settings
from manualrag.llm import generate_azure, generate_extractive
from manualrag.models import Answer, Citation
from manualrag.retrieval.local_index import Hit, LocalHybridIndex, tokenize

log = logging.getLogger(__name__)

ABSTAIN_MESSAGE = (
    "I could not find enough evidence in the manuals to answer that reliably. "
    "Please name the equipment or document, or ask your supervisor or engineering."
)
ESCALATION_RE = re.compile(
    r"(notify engineering|engineering review|approval from|remove from service|notify the system operator)",
    re.I,
)
WARNING_RE = re.compile(r"(WARNING:[^\n]*)")
FOLLOWUP_RE = re.compile(r"^(and|what about|how about|same|it|that|those|this)\b|\b(it|that|those|them)\b", re.I)
CITE_RE = re.compile(r"\[(\d+)\]")
NUMBER_RE = re.compile(r"^\d+(\.\d+)?$")
MAX_QUESTION_CHARS = 1000


class SessionStore:
    """In-memory conversation history (last N turns per session).

    Swap for Cosmos DB / Redis in production; the interface is two methods.
    """

    def __init__(self, max_turns: int = 6):
        self._turns: dict[str, deque] = defaultdict(lambda: deque(maxlen=max_turns * 2))

    def history(self, session_id: str) -> list[dict]:
        return list(self._turns[session_id])

    def add(self, session_id: str, role: str, content: str) -> None:
        self._turns[session_id].append({"role": role, "content": content})


def load_retriever(s: Settings):
    if s.search_backend == "azure":
        from manualrag.retrieval.azure_index import AzureSearchIndex

        return AzureSearchIndex(s)
    return LocalHybridIndex.load(s.index_dir)


class ManualsAgent:
    def __init__(self, retriever=None, settings: Settings | None = None, sessions: SessionStore | None = None):
        self.s = settings or get_settings()
        self.retriever = retriever or load_retriever(self.s)
        self.sessions = sessions or SessionStore()

    # ------------------------------------------------------------------ #
    def _rewrite(self, question: str, history: list[dict]) -> str:
        last_user = next((t["content"] for t in reversed(history) if t["role"] == "user"), None)
        if last_user and (len(question.split()) <= 7 or FOLLOWUP_RE.search(question)):
            return f"{question} (context: {last_user})"
        return question

    def _dedupe(self, hits: list[Hit]) -> list[Hit]:
        seen, out = set(), []
        for h in hits:
            if h.chunk.content_hash in seen:
                continue
            seen.add(h.chunk.content_hash)
            out.append(h)
        return out

    def ask(self, question: str, session_id: str | None = None) -> Answer:
        t0 = time.perf_counter()
        session_id = session_id or uuid.uuid4().hex
        question = (question or "").strip()
        if not question:
            return Answer(question, "Please enter a question.", [], abstained=True)
        question = question[:MAX_QUESTION_CHARS]

        history = self.sessions.history(session_id)
        search_query = self._rewrite(question, history)
        hits = self._dedupe(self.retriever.search(search_query, top_k=self.s.top_k))
        confidence = max((h.confidence for h in hits), default=0.0)
        trace = {
            "session_id": session_id,
            "search_query": search_query,
            "retrieved": [
                {"chunk_id": h.chunk.chunk_id, "type": h.chunk.chunk_type.value, "confidence": round(h.confidence, 3)}
                for h in hits
            ],
        }

        # Numeric grounding: every rating/value named in the question must exist
        # in the evidence. "Fuse for a 2500 kVA unit" must not be answered
        # from the 500 kVA row.
        q_numbers = {t for t in tokenize(question) if NUMBER_RE.match(t)}
        evidence_tokens = set(tokenize(" ".join(h.chunk.content for h in hits)))
        missing_numbers = sorted(q_numbers - evidence_tokens)
        trace["missing_numbers"] = missing_numbers

        if not hits or confidence < self.s.min_confidence or missing_numbers:
            ans = Answer(question, ABSTAIN_MESSAGE, [], abstained=True, confidence=round(confidence, 3))
            ans.trace = {**trace, "gate": "abstain", "latency_ms": round((time.perf_counter() - t0) * 1000)}
            self._remember(session_id, question, ans.answer)
            return ans

        sources = [(i, h.chunk.citation(), h.chunk.content, h.chunk.chunk_type.value) for i, h in enumerate(hits, 1)]
        if self.s.llm_provider == "azure":
            text = generate_azure(question, [(n, c, t) for n, c, t, _ in sources], history, self.s)
        else:
            text = generate_extractive(question, sources)

        if "INSUFFICIENT_EVIDENCE" in text:
            ans = Answer(question, ABSTAIN_MESSAGE, [], abstained=True, confidence=round(confidence, 3))
            ans.trace = {**trace, "gate": "model_abstained", "latency_ms": round((time.perf_counter() - t0) * 1000)}
            self._remember(session_id, question, ans.answer)
            return ans

        # keep only citations that point at real sources
        valid = {int(n) for n in CITE_RE.findall(text) if 1 <= int(n) <= len(hits)}
        text = CITE_RE.sub(lambda m: m.group(0) if int(m.group(1)) in valid else "", text).strip()
        cited_hits = [(n, hits[n - 1]) for n in sorted(valid)]
        citations = [
            Citation(
                ref=n,
                chunk_id=h.chunk.chunk_id,
                citation=h.chunk.citation(),
                snippet=h.chunk.content[:800],
                chunk_type=h.chunk.chunk_type.value,
                figure_path=h.chunk.figure_path,
            )
            for n, h in cited_hits
        ]
        # figures relevant to the question are shown even if not quoted
        for n, h in enumerate(hits, 1):
            if h.chunk.chunk_type.value == "figure" and n not in valid and h.confidence >= self.s.min_confidence:
                citations.append(
                    Citation(
                        n, h.chunk.chunk_id, h.chunk.citation(), h.chunk.content[:400], "figure", h.chunk.figure_path
                    )
                )

        evidence = " ".join(h.chunk.content for _, h in cited_hits)
        safety_notice = None
        if any(h.chunk.is_safety_critical for _, h in cited_hits):
            warnings = sorted(set(WARNING_RE.findall(evidence)))
            safety_notice = " ".join(warnings) or (
                "Safety-critical task: follow lockout/tagout and wear the required arc-flash PPE."
            )
        # escalate only when the answer itself carries the instruction; a chunk that
        # merely mentions "notify engineering" elsewhere must not raise a flag
        escalate = bool(ESCALATION_RE.search(text))

        ans = Answer(
            question=question,
            answer=text if valid else f"{text} (unverified: no source cited)",
            citations=citations,
            abstained=False,
            escalate=escalate,
            safety_notice=safety_notice,
            confidence=round(confidence, 3),
        )
        ans.trace = {**trace, "gate": "answered", "latency_ms": round((time.perf_counter() - t0) * 1000)}
        self._remember(session_id, question, ans.answer)
        return ans

    def _remember(self, session_id: str, q: str, a: str) -> None:
        self.sessions.add(session_id, "user", q)
        self.sessions.add(session_id, "assistant", a)
