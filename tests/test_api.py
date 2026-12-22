import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(index, settings, monkeypatch_module):
    from manualrag import api
    from manualrag.agent import ManualsAgent

    api.agent.cache_clear()
    monkeypatch_module.setattr(api, "agent", lambda: ManualsAgent(retriever=index, settings=settings))
    monkeypatch_module.setattr(api, "get_settings", lambda: settings)
    return TestClient(api.app)


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_chat(client):
    r = client.post("/chat", json={"question": "What is the 51P pickup setting?"})
    body = r.json()
    assert r.status_code == 200
    assert "600" in body["answer"] and body["citations"]


def test_chat_validation(client):
    assert client.post("/chat", json={"question": ""}).status_code == 422


def test_stream(client):
    r = client.post("/chat/stream", json={"question": "What is the rated top-oil rise?"})
    assert r.status_code == 200
    assert "event: token" in r.text and "event: done" in r.text


def test_documents(client):
    body = client.get("/documents").json()
    assert {d["doc_id"] for d in body["documents"]} >= {"CE-DT-100", "CE-SR-210", "CE-FS-050"}


def test_figure_path_traversal_blocked(client):
    assert client.get("/figures/..%2F..%2Fetc%2Fpasswd").status_code == 404
