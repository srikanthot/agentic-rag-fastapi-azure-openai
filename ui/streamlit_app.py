"""Streamlit front end.

    streamlit run ui/streamlit_app.py

Runs the agent in-process by default. Set API_URL=http://localhost:8000 to
call the FastAPI service instead (how it would run when deployed).
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from manualrag.config import get_settings  # noqa: E402

st.set_page_config(page_title="Technical Manuals Assistant", page_icon="⚡", layout="wide")
S = get_settings()
API_URL = os.getenv("API_URL", "").rstrip("/")


@st.cache_resource
def _agent():
    from manualrag.agent import ManualsAgent

    return ManualsAgent()


def ask(question: str, session_id: str) -> dict:
    if API_URL:
        r = requests.post(f"{API_URL}/chat", json={"question": question, "session_id": session_id}, timeout=60)
        r.raise_for_status()
        return r.json()
    return _agent().ask(question, session_id).to_dict()


def _ready() -> bool:
    return S.chunks_path.exists() and (S.search_backend == "azure" or (S.index_dir / "local_index.joblib").exists())


# --------------------------------------------------------------------------- #
st.sidebar.title("⚡ Manuals Assistant")
st.sidebar.caption(f"Search: **{S.search_backend}** · LLM: **{S.llm_provider}**")
if not _ready():
    st.sidebar.warning("No index found.")
    if st.sidebar.button("Build demo data (≈30 s)"):
        from manualrag import cli

        with st.spinner("Generating manuals, running OCR, chunking and indexing..."):
            cli.main(["generate", "--include-legacy"])
            cli.main(["ingest"])
            cli.main(["index"])
        st.cache_resource.clear()
        st.rerun()
    st.stop()

if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex
    st.session_state.messages = []
if st.sidebar.button("New conversation"):
    st.session_state.session_id = uuid.uuid4().hex
    st.session_state.messages = []

st.sidebar.markdown("**Try asking**")
EXAMPLES = [
    "What Bay-O-Net fuse protects a 500 kVA transformer?",
    "How do I replace a Bay-O-Net fuse?",
    "What does the single-line diagram show?",
    "What must be done before trip testing a breaker?",
    "Which fuse link for a 50 kVA pole transformer?",
    "What fuse is used for a 2500 kVA transformer?",
]
for ex in EXAMPLES:
    if st.sidebar.button(ex, use_container_width=True):
        st.session_state.pending = ex

chat_tab, docs_tab, eval_tab = st.tabs(["Chat", "Documents & chunks", "Evaluation"])


def render_answer(res: dict) -> None:
    if res["abstained"]:
        st.warning(res["answer"])
    else:
        st.markdown(res["answer"].replace("\n", "  \n"))
    if res.get("safety_notice"):
        st.error(f"⚠️ SAFETY: {res['safety_notice']}")
    if res.get("escalate"):
        st.info("🔺 Escalate: the source requires engineering review or approval for this.")
    for c in res.get("citations", []):
        with st.expander(f"[{c['ref']}] {c['citation']} · {c['chunk_type']}"):
            st.text(c["snippet"])
            if c.get("figure_path") and Path(c["figure_path"]).exists():
                st.image(c["figure_path"])
    st.caption(
        f"confidence {res['confidence']:.2f} · gate: {res['trace'].get('gate')} · "
        f"{res['trace'].get('latency_ms', 0)} ms"
    )


with chat_tab:
    for m in st.session_state.messages:
        with st.chat_message(m["role"]):
            if m["role"] == "user":
                st.markdown(m["content"])
            else:
                render_answer(m["content"])
    question = st.chat_input("Ask about ratings, fuses, procedures, diagrams...")
    question = question or st.session_state.pop("pending", None)
    if question:
        st.session_state.messages.append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            res = ask(question, st.session_state.session_id)
            render_answer(res)
        st.session_state.messages.append({"role": "assistant", "content": res})

with docs_tab:
    manifest = json.loads((S.chunks_path.parent / "manifest.json").read_text())
    st.subheader("Ingested documents")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "doc": d["doc_id"],
                    "rev": d["revision"],
                    "title": d["title"],
                    "pages": d["pages"],
                    "OCR pages": ", ".join(map(str, d["ocr_pages"])) or "-",
                    "OCR conf": d["mean_ocr_confidence"],
                    "tables": d["tables"],
                    "figures": d["figures"],
                    "chunks": sum(d["chunks_by_type"].values()),
                }
                for d in manifest["documents"]
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )
    if manifest["superseded_revisions"]:
        st.caption("Superseded and excluded from the index: " + ", ".join(manifest["superseded_revisions"]))
    st.subheader("Chunk browser")
    rows = [json.loads(line) for line in S.chunks_path.open()]
    df = pd.DataFrame(rows)
    c1, c2 = st.columns(2)
    types = c1.multiselect("Chunk type", sorted(df.chunk_type.unique()), default=["table_row", "figure", "procedure"])
    docs = c2.multiselect("Document", sorted(df.doc_id.unique()), default=sorted(df.doc_id.unique()))
    view = df[df.chunk_type.isin(types) & df.doc_id.isin(docs) & ~df.superseded]
    st.dataframe(
        view[["chunk_id", "section", "page", "chunk_type", "extraction", "is_safety_critical", "content"]],
        hide_index=True,
        use_container_width=True,
    )
    figs = view[view.chunk_type == "figure"]
    if len(figs):
        st.subheader("Extracted figures")
        cols = st.columns(min(3, len(figs)))
        for col, (_, f) in zip(cols * 5, figs.iterrows(), strict=False):
            if f.figure_path and Path(f.figure_path).exists():
                col.image(f.figure_path, caption=f.content.split(".")[0])

with eval_tab:
    st.write("Runs the built-in golden questions and out-of-scope questions against the current index.")
    if st.button("Run evaluation"):
        from manualrag.cli import evaluate

        res = evaluate()
        m1, m2, m3 = st.columns(3)
        m1.metric("Answer accuracy", f"{res['answer_accuracy']:.0%}")
        m2.metric("Citation accuracy", f"{res['citation_accuracy']:.0%}")
        m3.metric("Out-of-scope abstention", f"{res['abstention_rate_out_of_scope']:.0%}")
        st.dataframe(pd.DataFrame(res["golden"]), hide_index=True, use_container_width=True)
        st.dataframe(pd.DataFrame(res["out_of_scope"]), hide_index=True, use_container_width=True)
