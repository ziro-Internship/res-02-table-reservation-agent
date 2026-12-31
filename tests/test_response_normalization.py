"""Unit, Telegram, and WebChat tests for centralized response normalization."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import app.api as api_module
import app.channels.telegram as tg_module
from app.api import app
from app.channels.response_normalizer import normalize_response_text

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_tg_updates():
    tg_module.clear_in_memory_updates()
    yield
    tg_module.clear_in_memory_updates()


def test_normalize_response_text_unit_cases():
    # 1. Plain string
    assert normalize_response_text("  Hello! How can I help?  ") == "Hello! How can I help?"

    # 2. AIMessage with string content
    assert normalize_response_text(AIMessage(content="Table T5 is available.")) == "Table T5 is available."

    # 3. List containing text blocks
    assert normalize_response_text([{"type": "text", "text": "Welcome!"}]) == "Welcome!"

    # 4. Structured text block containing extras.signature
    structured = [
        {
            "type": "text",
            "text": "Hello Umesh! Thank you for choosing Trattoria Bella.",
            "extras": {"signature": "INTERNAL_SIGNATURE_XYZ"},
        }
    ]
    out_sig = normalize_response_text(structured)
    assert out_sig == "Hello Umesh! Thank you for choosing Trattoria Bella."
    assert "INTERNAL_SIGNATURE_XYZ" not in out_sig
    assert "extras" not in out_sig

    # 5. Multiple text blocks
    multi = [
        {"type": "text", "text": "We have tables available for 3 people."},
        {"type": "text", "text": "Could you please provide your phone number?"},
    ]
    assert normalize_response_text(multi) == (
        "We have tables available for 3 people.\n\n"
        "Could you please provide your phone number?"
    )

    # 6. Dictionary containing a text field
    assert normalize_response_text({"text": "Your table is ready."}) == "Your table is ready."

    # 7. Empty string
    assert normalize_response_text("   ") == ""

    # 8. Empty list
    assert normalize_response_text([]) == ""

    # 9. None response
    assert normalize_response_text(None) == ""

    # 10. Unsupported content block & internal thinking/tool blocks
    assert normalize_response_text({"type": "thinking", "thinking": "secret chain"}) == ""
    assert normalize_response_text({"foo": "bar"}) == ""
    assert normalize_response_text(object()) == ""

    # 11. Mixed valid text and internal metadata
    mixed = [
        {"type": "thinking", "thinking": "internal reasoning"},
        {"type": "text", "text": "Your booking is confirmed.", "extras": {"signature": "SIG123"}},
        {"type": "tool_use", "name": "save_reservation", "id": "call_1"},
    ]
    out_mixed = normalize_response_text(mixed)
    assert out_mixed == "Your booking is confirmed."
    assert "internal reasoning" not in out_mixed
    assert "SIG123" not in out_mixed

    # 12. Reservation confirmation preserving Markdown and booking details
    confirmation = [
        {
            "type": "text",
            "text": (
                "**Your reservation has been successfully confirmed!**\n\n"
                "- **Name:** Guest Name\n"
                "- **Date:** 5 January 2027\n"
                "- **Time:** 8:30 PM\n"
                "- **Guests:** 3\n"
                "- **Reservation ID:** `31761ad0-d2b0-4b91-975d-5121298ee50d`"
            ),
            "extras": {"signature": "INTERNAL_SIG"},
        }
    ]
    out_conf = normalize_response_text(confirmation)
    assert "**Your reservation has been successfully confirmed!**" in out_conf
    assert "31761ad0-d2b0-4b91-975d-5121298ee50d" in out_conf
    assert "INTERNAL_SIG" not in out_conf


def test_telegram_webhook_normalizes_structured_and_multi_block_responses(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "tg-sec-norm")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg-bot-norm")

    sent_payloads: list[dict[str, str]] = []

    class CaptureClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json):
            sent_payloads.append(json)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    monkeypatch.setattr(tg_module.httpx, "AsyncClient", CaptureClient)

    class StructuredGraph:
        async def ainvoke(self, payload, config):
            return {
                "messages": [
                    AIMessage(
                        content=[
                            {"type": "thinking", "thinking": "hidden"},
                            {
                                "type": "text",
                                "text": "Hello! We have tables for 3 at 8:30 PM.",
                                "extras": {"signature": "SECRET_SIG_1"},
                            },
                            {
                                "type": "text",
                                "text": "Please share your phone number to confirm.",
                                "extras": {"signature": "SECRET_SIG_2"},
                            },
                        ]
                    )
                ]
            }

    monkeypatch.setattr(api_module, "graph", StructuredGraph())

    # Wrong secret still fails with 401
    unauth = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "bad"},
        json={"update_id": 3001, "message": {"from": {"id": 901}, "chat": {"id": 901}, "text": "Hi"}},
    )
    assert unauth.status_code == 401

    # Valid secret delivers normalized text without raw dicts or signatures
    ok = client.post(
        "/webhooks/telegram",
        headers={"X-Telegram-Bot-Api-Secret-Token": "tg-sec-norm"},
        json={"update_id": 3001, "message": {"from": {"id": 901}, "chat": {"id": 901}, "text": "Hi"}},
    )
    assert ok.status_code == 200
    assert len(sent_payloads) == 1
    delivered = sent_payloads[0]["text"]
    assert delivered == (
        "Hello! We have tables for 3 at 8:30 PM.\n\n"
        "Please share your phone number to confirm."
    )
    assert "SECRET_SIG" not in delivered
    assert "hidden" not in delivered
    assert "{'type':" not in delivered


def test_webchat_endpoints_normalize_structured_responses_and_preserve_markdown(monkeypatch):
    class StructuredWebChatGraph:
        async def ainvoke(self, payload, config):
            return {
                "messages": [
                    AIMessage(
                        content=[
                            {
                                "type": "text",
                                "text": (
                                    "**Your reservation has been confirmed!**\n\n"
                                    "- **Guests:** 3\n"
                                    "- **Time:** 8:30 PM"
                                ),
                                "extras": {"signature": "WEBCHAT_SIG"},
                            }
                        ]
                    )
                ]
            }

    monkeypatch.setattr(api_module, "graph", StructuredWebChatGraph())

    for endpoint in ("/chat", "/api/v1/chat"):
        resp = client.post(
            endpoint,
            json={"sender_id": "web_norm_1", "message": "Book for 3"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
        assert data["response"] == data["reply"]
        assert "**Your reservation has been confirmed!**" in data["response"]
        assert "WEBCHAT_SIG" not in data["response"]
        assert "{'type':" not in data["response"]


def test_telegram_html_escaping_and_markdown_rendering():
    raw = "**Confirmed!** <Guest & Co> - ID: `res-123` (100%)"
    rendered = tg_module.format_telegram_html(raw)
    assert "<b>Confirmed!</b>" in rendered
    assert "&lt;Guest &amp; Co&gt;" in rendered
    assert "<code>res-123</code>" in rendered
    assert "**" not in rendered


def test_webchat_approve_normalizes_structured_ai_response(monkeypatch):
    from app.graph import build_graph
    from langchain_core.messages import ToolMessage

    class StructuredApproveLLM:
        def bind_tools(self, _t):
            return self

        def invoke(self, msgs):
            if isinstance(msgs[-1], ToolMessage):
                return AIMessage(
                    content=[
                        {
                            "type": "text",
                            "text": "Message delivered to Asha.",
                            "extras": {"signature": "APPROVE_SIG"},
                        }
                    ]
                )
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "send_message",
                        "args": {"recipient": "Asha", "text": "Confirmed for 7 PM"},
                        "id": "call_approve_norm_1",
                    }
                ],
            )

    monkeypatch.setattr(api_module, "graph", build_graph(StructuredApproveLLM()))

    c_resp = client.post(
        "/chat",
        json={"sender_id": "g-app-norm", "thread_id": "t-app-norm", "message": "send Asha: Confirmed"},
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["status"] == "pending_approval"

    a_resp = client.post(
        "/approve",
        json={"thread_id": "t-app-norm", "approve": True, "approved_by": "mgr"},
    )
    assert a_resp.status_code == 200
    data = a_resp.json()
    assert data["reply"] == "Message delivered to Asha."
    assert data["response"] == "Message delivered to Asha."
    assert "APPROVE_SIG" not in data["reply"]
    assert "{'type':" not in data["reply"]
