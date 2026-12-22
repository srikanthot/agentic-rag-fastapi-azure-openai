"""Command-line entry point.

python -m manualrag.cli generate      # write the sample manuals to data/manuals
python -m manualrag.cli ingest        # OCR, tables, figures, chunking -> data/processed
python -m manualrag.cli index         # build the local index (or push to Azure AI Search)
python -m manualrag.cli ask "What fuse protects a 500 kVA transformer?"
python -m manualrag.cli evaluate      # golden questions + out-of-scope questions
python -m manualrag.cli demo          # generate + ingest + index + evaluate
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from manualrag.config import get_settings

log = logging.getLogger("manualrag")

OUT_OF_SCOPE = [
    "What is the capital of France?",
    "Give me a recipe for pizza dough.",
    "What fuse is used for a 2500 kVA transformer?",
    "What is the impedance of a 5000 kVA transformer?",
    "How do I reset my email password?",
]


def cmd_generate(args) -> None:
    from manualrag.synth.generate_manuals import generate

    s = get_settings()
    for p in generate(s.manuals_dir, include_legacy=args.include_legacy):
        print(f"wrote {p}")


def cmd_ingest(args) -> None:
    from manualrag.ingest.pipeline import run_ingestion

    s = get_settings()
    describe = None
    if s.vision_provider == "azure":
        from manualrag.llm import describe_figure_azure

        describe = describe_figure_azure(s)
    run = run_ingestion(s, describe)
    for d in run["documents"]:
        ocr = f", OCR pages {d['ocr_pages']} (mean conf {d['mean_ocr_confidence']})" if d["ocr_pages"] else ""
        print(
            f"{d['doc_id']} Rev {d['revision']}: {d['pages']} pages, {d['tables']} tables, "
            f"{d['figures']} figures{ocr} -> {d['chunks_by_type']}"
        )
    if run["superseded_revisions"]:
        print("superseded (not indexed):", ", ".join(run["superseded_revisions"]))
    print(f"{run['indexable_chunks']} chunks ready for indexing")


def cmd_index(args) -> None:
    from manualrag.ingest.pipeline import load_chunks

    s = get_settings()
    chunks = load_chunks(s)
    if s.search_backend == "azure":
        from manualrag.retrieval.azure_index import push_to_azure

        n = push_to_azure(chunks, s)
        print(f"uploaded {n} chunks to Azure AI Search index '{s.azure_search_index}'")
    else:
        from manualrag.retrieval.local_index import LocalHybridIndex

        path = LocalHybridIndex(chunks).save(s.index_dir)
        print(f"local hybrid index with {len(chunks)} chunks -> {path}")


def cmd_ask(args) -> None:
    from manualrag.agent import ManualsAgent

    ans = ManualsAgent().ask(args.question)
    if args.json:
        print(json.dumps(ans.to_dict(), indent=2))
        return
    print(ans.answer)
    if ans.safety_notice:
        print(f"\nSAFETY: {ans.safety_notice}")
    if ans.escalate:
        print("\nESCALATE: the sources require engineering review / approval.")
    for c in ans.citations:
        print(f"  [{c.ref}] {c.citation} ({c.chunk_type})")
    print(f"\nconfidence={ans.confidence} gate={ans.trace.get('gate')}")


def evaluate() -> dict:
    from manualrag.agent import ManualsAgent

    s = get_settings()
    facts_path = s.manuals_dir / "golden_facts.json"
    if not facts_path.exists():
        raise SystemExit(f"{facts_path} not found: evaluation needs the sample manuals (run `generate`).")
    facts = json.loads(facts_path.read_text())
    agent = ManualsAgent()
    rows = []
    for f in facts:
        a = agent.ask(f["q"])
        correct = not a.abstained and all(x.lower() in a.answer.lower() for x in f["a"])
        cited_doc = any(c.citation.startswith(f["doc"]) for c in a.citations)
        rows.append({"question": f["q"], "correct": correct, "cited_right_doc": cited_doc})
    abstain = [{"question": q, "abstained": agent.ask(q).abstained} for q in OUT_OF_SCOPE]
    n = len(rows)
    return {
        "answer_accuracy": round(sum(r["correct"] for r in rows) / n, 3),
        "citation_accuracy": round(sum(r["cited_right_doc"] for r in rows) / n, 3),
        "abstention_rate_out_of_scope": round(sum(r["abstained"] for r in abstain) / len(abstain), 3),
        "golden": rows,
        "out_of_scope": abstain,
    }


def cmd_evaluate(args) -> None:
    res = evaluate()
    for r in res["golden"]:
        print(f"{'PASS' if r['correct'] else 'FAIL'}  {r['question']}")
    for r in res["out_of_scope"]:
        print(f"{'ABSTAIN' if r['abstained'] else 'ANSWERED (bad)'}  {r['question']}")
    print(
        f"\nanswer accuracy {res['answer_accuracy']:.0%} | citation accuracy {res['citation_accuracy']:.0%} "
        f"| out-of-scope abstention {res['abstention_rate_out_of_scope']:.0%}"
    )
    if args.min_accuracy and res["answer_accuracy"] < args.min_accuracy:
        sys.exit(1)


def cmd_demo(args) -> None:
    args.include_legacy = True
    cmd_generate(args)
    cmd_ingest(args)
    cmd_index(args)
    args.min_accuracy = 0.0
    cmd_evaluate(args)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(prog="manualrag", description="Technical manuals RAG")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write the sample manuals")
    g.add_argument("--include-legacy", action="store_true", help="also write a superseded revision")
    g.set_defaults(func=cmd_generate)
    sub.add_parser("ingest", help="extract + chunk PDFs").set_defaults(func=cmd_ingest)
    sub.add_parser("index", help="build the search index").set_defaults(func=cmd_index)
    a = sub.add_parser("ask", help="ask one question")
    a.add_argument("question")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_ask)
    e = sub.add_parser("evaluate", help="run the golden questions")
    e.add_argument("--min-accuracy", type=float, default=0.0)
    e.set_defaults(func=cmd_evaluate)
    sub.add_parser("demo", help="generate, ingest, index and evaluate").set_defaults(func=cmd_demo)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
