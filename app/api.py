"""HTTP API and channel webhooks for the Table Reservation Agent (Day 12).

Run: uvicorn app.api:app --reload
"""
import logging
import uuid
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from app.channels.webchat import (
    extract_assistant_response,
    handle_webchat_message,
    normalize_sender_id,
)
from app.channels.whatsapp import extract_whatsapp_messages, verify_whatsapp_webhook
from app.graph import build_graph

load_dotenv()
logger = logging.getLogger(__name__)

app = FastAPI(title="Table Reservation Agent API")
graph = build_graph()


class ChatIn(BaseModel):
    sender_id: str | None = Field(default=None, max_length=100)
    thread_id: str | None = Field(default=None, max_length=100)
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message cannot be empty or whitespace only.")
        return cleaned


class ChatOut(BaseModel):
    sender_id: str
    thread_id: str
    response: str
    reply: str
    status: str
    pending_action: dict[str, Any] | None = None


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool
    approved_by: str = Field(default="manager", min_length=1, max_length=64)
    feedback: str | None = Field(default=None, max_length=500)


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.post("/chat", response_model=ChatOut)
async def chat(body: ChatIn) -> dict[str, Any]:
    raw_sender = body.sender_id if body.sender_id is not None else body.thread_id
    if raw_sender is not None:
        try:
            effective_sender = normalize_sender_id(raw_sender)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        effective_sender = f"web_{uuid.uuid4().hex[:12]}"

    try:
        return await handle_webchat_message(
            graph,
            sender_id=effective_sender,
            message=body.message,
        )
    except Exception:
        logger.exception("chat_invocation_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process your request right now. Please try again.",
        )


@app.post("/approve")
async def approve(body: ApproveIn) -> dict[str, Any]:
    try:
        thread_id = normalize_sender_id(body.thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    config = {"configurable": {"thread_id": thread_id}}
    try:
        snapshot = graph.get_state(config)
        has_interrupt = any(
            getattr(task, "interrupts", None) for task in (snapshot.tasks or ())
        )

        if has_interrupt:
            out = await graph.ainvoke(
                Command(
                    resume={
                        "approved": body.approve,
                        "approved_by": body.approved_by,
                        "feedback": body.feedback,
                    }
                ),
                config,
            )
            response_text, status, pending_action = extract_assistant_response(out)
            return {
                "thread_id": thread_id,
                "reply": response_text,
                "response": response_text,
                "status": status,
                "pending_action": pending_action,
                "approval_status": out.get("approval_status"),
            }

        if not body.approve:
            graph.update_state(
                config, {"pending_action": None, "approval_status": "rejected"}
            )
            return {
                "thread_id": thread_id,
                "reply": "Okay, I won't do that.",
                "response": "Okay, I won't do that.",
                "status": "rejected",
                "pending_action": None,
                "approval_status": "rejected",
            }

        graph.update_state(config, {"approved": True}, as_node="agent")
        out = await graph.ainvoke(None, config)
        response_text, status, pending_action = extract_assistant_response(out)
        return {
            "thread_id": thread_id,
            "reply": response_text,
            "response": response_text,
            "status": status,
            "pending_action": pending_action,
            "approval_status": out.get("approval_status"),
        }
    except Exception:
        logger.exception("approval_invocation_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process approval right now. Please try again.",
        )


@app.get("/webhooks/whatsapp")
def whatsapp_verify(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> PlainTextResponse:
    challenge = verify_whatsapp_webhook(hub_mode, hub_verify_token, hub_challenge)
    if challenge is None:
        raise HTTPException(status_code=403, detail="Invalid verification token.")
    return PlainTextResponse(content=challenge, status_code=200)


@app.post("/webhooks/whatsapp")
async def whatsapp_ingest(payload: dict[str, Any]) -> dict[str, Any]:
    messages = extract_whatsapp_messages(payload)
    if not messages:
        return {"status": "ignored", "processed": 0}

    processed = 0
    for sender_phone, text in messages:
        try:
            sender_key = normalize_sender_id(f"wa_{sender_phone}")
            await handle_webchat_message(graph, sender_id=sender_key, message=text)
            processed += 1
        except Exception:
            logger.exception("whatsapp_message_processing_failed")
    return {"status": "ok", "processed": processed}
