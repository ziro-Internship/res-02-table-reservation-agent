"""Tests for standalone public WebChat UI, /api/v1/config, /api/v1/chat, and rate limiting."""

from __future__ import annotations

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import app.api as api_module
from app.api import app

client = TestClient(app)


def test_webchat_ui_and_public_config_expose_no_secrets():
    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "text/html" in ui_resp.headers["content-type"]
    assert "Booking Summary" in ui_resp.text

    cfg_resp = client.get("/api/v1/config")
    assert cfg_resp.status_code == 200
    data = cfg_resp.json()
    assert "restaurant_name" in data
    assert "sections" in data
    assert "opening_hours" in data
    assert "api_key" not in cfg_resp.text.lower()
    assert "token" not in cfg_resp.text.lower()


def test_webchat_v1_chat_validation_isolation_and_rate_limit(monkeypatch):
    class FakeGraph:
        async def ainvoke(self, payload, config):
            tid = config["configurable"]["thread_id"]
            return {"messages": [AIMessage(content=f"Reply for {tid}")]}

    monkeypatch.setattr(api_module, "graph", FakeGraph())

    bad = client.post("/api/v1/chat", json={"sender_id": "g1", "message": "   "})
    assert bad.status_code == 422

    r1 = client.post(
        "/api/v1/chat",
        json={"sender_id": "web_u1", "thread_id": "web_t1", "message": "Hi"},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["sender_id"] == "web_u1"
    assert b1["thread_id"] == "web_t1"
    assert b1["response"] == "Reply for web_t1"

    # Rate limiting test (2 requests/min)
    with api_module._RATE_LOCK:
        api_module._RATE_BUCKETS.clear()
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "2")
    assert client.post("/api/v1/chat", json={"sender_id": "rl1", "message": "1"}).status_code == 200
    assert client.post("/api/v1/chat", json={"sender_id": "rl1", "message": "2"}).status_code == 200
    r3 = client.post("/api/v1/chat", json={"sender_id": "rl1", "message": "3"})
    assert r3.status_code == 429
    with api_module._RATE_LOCK:
        api_module._RATE_BUCKETS.clear()
