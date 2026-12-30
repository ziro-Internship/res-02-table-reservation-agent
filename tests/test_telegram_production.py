"""Tests for production Telegram inbound security, dedup, and async outbound delivery."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import app.api as api_module
import app.channels.telegram as tg_module
from app.api import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_tg_updates():
    tg_module.clear_in_memory_updates()
    yield
    tg_module.clear_in_memory_updates()


def test_telegram_webhook_secret_validation_and_duplicate_dedup(monkeypatch):
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "top-secret-token")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-token-123")

    sent: list[tuple[str, str]] = []

    async def fake_send(chat_id, text, **_kwargs):
        sent.append((str(chat_id), text))
        return {"ok": True}

    class FakeGraph:
        async def ainvoke(self, payload, config):
            return {"messages": [AIMessage(content="Table available at 19:00.")]}

    monkeypatch.setattr(api_module, "graph", FakeGraph())
    monkeypatch.setattr(api_module, "send_telegram_message", fake_send)

    # Missing/wrong secret -> 401
    bad = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        json={"update_id": 1001, "message": {"from": {"id": 555}, "chat": {"id": 555}, "text": "Hi"}},
    )
    assert bad.status_code == 401
    assert sent == []

    # Valid secret -> processed + outbound sent
    ok = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "top-secret-token"},
        json={"update_id": 1001, "message": {"from": {"id": 555}, "chat": {"id": 555}, "text": "Hi"}},
    )
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "processed": 1}
    assert sent == [("555", "Table available at 19:00.")]

    # Duplicate update_id -> ignored without re-invoking graph
    dup = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "top-secret-token"},
        json={"update_id": 1001, "message": {"from": {"id": 555}, "chat": {"id": 555}, "text": "Hi"}},
    )
    assert dup.status_code == 200
    assert dup.json() == {"status": "duplicate", "processed": 0}
    assert len(sent) == 1

    # Malformed / non-text update -> ignored
    malformed = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "top-secret-token"},
        json={"update_id": 1002, "edited_message": {"text": "x"}},
    )
    assert malformed.status_code == 200
    assert malformed.json() == {"status": "ignored", "processed": 0}


@pytest.mark.anyio
async def test_send_telegram_message_success_failure_and_timeout(monkeypatch):
    class OkClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    monkeypatch.setattr(tg_module.httpx, "AsyncClient", OkClient)
    res_ok = await tg_module.send_telegram_message("555", "Confirmed!", bot_token="tok")
    assert res_ok["ok"] is True

    class FailClient(OkClient):
        async def post(self, url, json):
            return httpx.Response(400, json={"ok": False, "description": "Bad Request"})

    monkeypatch.setattr(tg_module.httpx, "AsyncClient", FailClient)
    res_fail = await tg_module.send_telegram_message("555", "Confirmed!", bot_token="tok")
    assert res_fail["ok"] is False
    assert res_fail["status_code"] == 400

    class TimeoutClient(OkClient):
        async def post(self, url, json):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(tg_module.httpx, "AsyncClient", TimeoutClient)
    res_to = await tg_module.send_telegram_message(
        "555", "Confirmed!", bot_token="tok", max_retries=0
    )
    assert res_to["ok"] is False
    assert "timed out" in res_to["error"].lower()
