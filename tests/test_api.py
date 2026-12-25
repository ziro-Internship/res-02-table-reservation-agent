"""Tests for FastAPI Web Chat, session isolation, HITL interrupts, and webhooks."""

from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import app.api as api_module
from app.api import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json() == {"ok": True}


def test_chat_and_approve():
    r = client.post(
        "/chat",
        json={"thread_id": "api1", "message": "send Asha: meeting at 5"},
    ).json()
    assert r["pending_action"]["name"] == "send_message"
    assert r["status"] == "pending_approval"
    r = client.post("/approve", json={"thread_id": "api1", "approve": True}).json()
    assert "(demo) message to Asha" in r["reply"]


def test_valid_webchat_request():
    resp = client.post(
        "/chat",
        json={"sender_id": "guest_98765", "message": "hello"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["sender_id"] == "guest_98765"
    assert data["thread_id"] == "guest_98765"
    assert data["status"] == "success"
    assert isinstance(data["response"], str) and len(data["response"]) > 0


def test_empty_and_whitespace_message_rejected():
    assert client.post("/chat", json={"sender_id": "g1", "message": ""}).status_code == 422
    assert client.post("/chat", json={"sender_id": "g1", "message": "   "}).status_code == 422


def test_invalid_sender_id_rejected():
    for bad_sender in ["", "   ", "bad sender", "../etc/passwd", "guest/123"]:
        resp = client.post(
            "/chat",
            json={"sender_id": bad_sender, "message": "Hi"},
        )
        assert resp.status_code == 422


def test_two_guests_isolated_and_same_guest_continues_thread(monkeypatch):
    threads: dict[str, list[str]] = {}

    class FakeGraph:
        async def ainvoke(self, payload: dict[str, Any], config: dict[str, Any]):
            tid = config["configurable"]["thread_id"]
            text = payload["messages"][0].content
            threads.setdefault(tid, []).append(text)
            return {
                "messages": [
                    AIMessage(content=f"Thread {tid} turn {len(threads[tid])}: {text}")
                ]
            }

    monkeypatch.setattr(api_module, "graph", FakeGraph())

    g1_turn1 = client.post("/chat", json={"sender_id": "guest_A", "message": "Table for 4"}).json()
    g2_turn1 = client.post("/chat", json={"sender_id": "guest_B", "message": "Table for 2"}).json()
    g1_turn2 = client.post("/chat", json={"sender_id": "guest_A", "message": "At 7 PM"}).json()

    assert g1_turn1["response"] == "Thread guest_A turn 1: Table for 4"
    assert g2_turn1["response"] == "Thread guest_B turn 1: Table for 2"
    assert g1_turn2["response"] == "Thread guest_A turn 2: At 7 PM"
    assert threads == {"guest_A": ["Table for 4", "At 7 PM"], "guest_B": ["Table for 2"]}


def test_extracts_final_ai_response_when_non_ai_messages_present(monkeypatch):
    class MixedMessagesGraph:
        async def ainvoke(self, payload, config):
            return {
                "messages": [
                    HumanMessage(content="Find Hyderabad"),
                    AIMessage(content="", tool_calls=[{"name": "lookup_record", "args": {}, "id": "1"}]),
                    ToolMessage(content='{"ok": true}', tool_call_id="1"),
                    AIMessage(content="Here is your table availability."),
                ]
            }

    monkeypatch.setattr(api_module, "graph", MixedMessagesGraph())
    data = client.post("/chat", json={"sender_id": "guest_mix", "message": "check"}).json()
    assert data["response"] == "Here is your table availability."
    assert data["status"] == "success"


def test_empty_or_unexpected_graph_response_returns_safe_fallback(monkeypatch):
    class EmptyGraph:
        async def ainvoke(self, payload, config):
            return {"messages": []}

    monkeypatch.setattr(api_module, "graph", EmptyGraph())
    resp = client.post("/chat", json={"sender_id": "guest_empty", "message": "hi"})
    assert resp.status_code == 200
    assert "could not generate a response" in resp.json()["response"].lower()


def test_langgraph_interrupt_returns_pending_approval_without_leaking_state(monkeypatch):
    class InterruptedGraph:
        async def ainvoke(self, payload, config):
            return {
                "__interrupt__": [{"value": {"secret_internal": "do-not-leak"}}],
                "approval_status": "pending",
                "pending_reservation": {"party_size": 12, "guest_phone": "+15550199"},
                "messages": [HumanMessage(content="Book for 12")],
            }

    monkeypatch.setattr(api_module, "graph", InterruptedGraph())
    resp = client.post("/chat", json={"sender_id": "guest_12", "message": "Book for 12"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending_approval"
    assert "manager approval" in body["response"].lower()
    assert "do-not-leak" not in resp.text
    assert "+15550199" not in resp.text


def test_graph_invocation_error_returns_safe_500(monkeypatch):
    class BrokenGraph:
        async def ainvoke(self, payload, config):
            raise RuntimeError("sensitive internal db connection string")

    monkeypatch.setattr(api_module, "graph", BrokenGraph())
    resp = client.post("/chat", json={"sender_id": "guest_err", "message": "hi"})
    assert resp.status_code == 500
    assert "sensitive internal db connection string" not in resp.text


def test_whatsapp_webhook_verification_and_status_only_ignore(monkeypatch):
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "verify-secret-123")

    ok = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "verify-secret-123",
            "hub.challenge": "998877",
        },
    )
    assert ok.status_code == 200
    assert ok.text == "998877"

    bad = client.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "998877",
        },
    )
    assert bad.status_code == 403

    status_only_payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "statuses": [{"id": "wamid.123", "status": "delivered"}]
                        }
                    }
                ]
            }
        ]
    }
    ignored = client.post("/webhooks/whatsapp", json=status_only_payload)
    assert ignored.status_code == 200
    assert ignored.json() == {"status": "ignored", "processed": 0}
