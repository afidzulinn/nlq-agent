"""End to end: HTTP client -> FastAPI -> agent -> OpenAI SDK -> fake LLM server -> Postgres."""

import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from .fake_llm_server import app as fake_llm_app


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def fake_llm_url():
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(fake_llm_app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/v1"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
async def client(fake_llm_url, monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    datasets = {"chinook": url}
    financial = os.environ.get("TEST_FINANCIAL_DATABASE_URL")
    if financial:
        datasets["financial"] = financial
    # A dataset that cannot connect must be skipped, not crash the app.
    datasets["missing"] = "postgresql://nobody:nothing@127.0.0.1:1/missing?connect_timeout=1"
    monkeypatch.setenv("DATASETS", json.dumps(datasets))
    monkeypatch.setenv("LLM_BASE_URL", fake_llm_url)
    monkeypatch.setenv("API_KEY", "secret")

    from app.config import get_settings

    get_settings.cache_clear()
    from app.main import app, lifespan

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    get_settings.cache_clear()


async def chat(client, text, key="secret", dataset=None):
    headers = {"X-API-Key": key} if key else {}
    body = {"messages": [{"role": "user", "content": text}]}
    if dataset:
        body["dataset"] = dataset
    events = []
    async with client.stream("POST", "/api/chat", json=body, headers=headers) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


async def test_health_needs_no_key(client):
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_chat_requires_api_key(client):
    response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 401
    response = await client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
        headers={"X-API-Key": "wrong"},
    )
    assert response.status_code == 401


async def test_streams_tool_call_rows_and_answer(client):
    events = await chat(client, "Top countries by revenue?")
    kinds = [e["type"] for e in events]
    assert kinds[0] == "tool_call" and kinds[-1] == "done"
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] and result["columns"] == ["billing_country", "revenue"]
    assert result["rows"][0][0] == "USA"
    answer = "".join(e["text"] for e in events if e["type"] == "token")
    assert "USA" in answer
    # The answer is streamed word by word, not sent in one piece.
    assert sum(1 for k in kinds if k == "token") > 3


async def test_recovers_from_a_bad_column_name(client):
    events = await chat(client, "typo please")
    results = [e for e in events if e["type"] == "tool_result"]
    assert [r["ok"] for r in results] == [False, True]
    assert "billing_countr" in results[0]["error"]
    assert events[-1]["type"] == "done"


async def test_rejects_conversation_that_ends_with_assistant(client):
    response = await client.post(
        "/api/chat",
        json={"messages": [{"role": "assistant", "content": "hi"}]},
        headers={"X-API-Key": "secret"},
    )
    assert response.status_code == 422


async def test_rejects_oversized_message(client):
    response = await client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "x" * 5000}]},
        headers={"X-API-Key": "secret"},
    )
    assert response.status_code == 422


async def test_lists_loaded_datasets_and_skips_unreachable_ones(client):
    response = await client.get("/api/datasets", headers={"X-API-Key": "secret"})
    datasets = {d["name"]: d for d in response.json()}
    assert "chinook" in datasets and "missing" not in datasets
    assert datasets["chinook"]["default"] is True
    assert "invoice" in datasets["chinook"]["tables"]


async def test_unknown_dataset_is_rejected(client):
    response = await client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "hi"}], "dataset": "nope"},
        headers={"X-API-Key": "secret"},
    )
    assert response.status_code == 404


async def test_chat_on_the_financial_dataset(client):
    if not os.environ.get("TEST_FINANCIAL_DATABASE_URL"):
        pytest.skip("TEST_FINANCIAL_DATABASE_URL not set")
    events = await chat(client, "How many loans per status?", dataset="financial")
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] and result["rows"] == [["A", 203], ["B", 31], ["C", 403], ["D", 45]]
    assert events[-1]["type"] == "done"
