import json

import pytest

from manualrag.agent import ABSTAIN_MESSAGE, ManualsAgent
from manualrag.retrieval.local_index import tokenize


@pytest.fixture(scope="module")
def agent(index, settings):
    return ManualsAgent(retriever=index, settings=settings)


def test_hybrid_search_finds_the_fuse_row(index):
    hits = index.search("Bay-O-Net fuse for 500 kVA")
    assert any("C12 (40 A)" in h.chunk.content for h in hits[:3])


def test_coverage_is_near_zero_off_topic(index):
    hits = index.search("capital of France")
    assert max((h.confidence for h in hits), default=0) < 0.2


def test_tokenizer_keeps_identifiers():
    assert {"lbs-2", "12.47", "51p"} <= set(tokenize("LBS-2 at 12.47 kV on 51P"))


def test_golden_facts(agent, settings):
    facts = json.loads((settings.manuals_dir / "golden_facts.json").read_text())
    correct = 0
    for f in facts:
        ans = agent.ask(f["q"])
        correct += (not ans.abstained) and all(x.lower() in ans.answer.lower() for x in f["a"])
    assert correct / len(facts) >= 0.9


@pytest.mark.parametrize(
    "question",
    [
        "What is the capital of France?",
        "What fuse is used for a 2500 kVA transformer?",
        "What is the impedance of a 5000 kVA transformer?",
    ],
)
def test_abstains_without_evidence(agent, question):
    ans = agent.ask(question)
    assert ans.abstained and ans.answer == ABSTAIN_MESSAGE and not ans.citations


def test_citations_point_to_real_sources(agent):
    ans = agent.ask("What Bay-O-Net fuse is used for a 500 kVA transformer?")
    assert ans.citations
    assert all(c.citation.startswith("CE-DT-100 Rev C") for c in ans.citations if c.chunk_type != "figure")
    assert "[" in ans.answer


def test_safety_notice_on_hazardous_procedure(agent):
    ans = agent.ask("How do I replace a Bay-O-Net fuse?")
    assert not ans.abstained
    assert ans.safety_notice and "200 A" in ans.safety_notice


def test_escalation_flag(agent):
    ans = agent.ask("What must be done before trip testing a breaker?")
    assert ans.escalate  # "notify the system operator"


def test_follow_up_uses_previous_question(agent):
    sid = "followup-test"
    agent.ask("What Bay-O-Net fuse is used for a 500 kVA transformer?", sid)
    ans = agent.ask("and for 750 kVA?", sid)
    assert "C14" in ans.answer
    assert "context:" in ans.trace["search_query"]


def test_empty_question(agent):
    assert agent.ask("   ").abstained


def test_figure_is_returned_for_diagram_question(agent):
    ans = agent.ask("Show the single-line diagram for the loop-feed transformer")
    assert any(c.chunk_type == "figure" and c.figure_path for c in ans.citations)
