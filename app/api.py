"""HTTP API and channel webhooks for the Table Reservation Agent (Day 12).

Run: uvicorn app.api:app --reload
"""
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from app.channels.telegram import extract_telegram_message
from app.channels.webchat import (
    extract_assistant_response,
    format_manager_rejection_reply,
    handle_webchat_message,
    normalize_sender_id,
)
from app.db import (
    check_database_health,
    init_schema_and_seed,
    is_database_configured,
    wait_for_db,
)
from app.graph import build_graph

load_dotenv()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize PostgreSQL schema and idempotent seed data on startup."""
    if is_database_configured():
        if wait_for_db(max_attempts=5, delay_seconds=1.0):
            try:
                init_schema_and_seed()
            except Exception:
                logger.exception("startup_db_init_failed")
    yield


app = FastAPI(title="Table Reservation Agent API", lifespan=lifespan)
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
def health():
    if not is_database_configured():
        return {"ok": True}

    ok, db_status = check_database_health()
    payload = {
        "status": "healthy" if ok else "unhealthy",
        "application": "RES-02 Table Reservation Agent",
        "database": db_status,
    }
    if not ok:
        return JSONResponse(status_code=503, content=payload)
    return payload


@app.post("/chat", response_model=ChatOut)
async def chat(body: ChatIn) -> dict[str, Any]:
    generated_id: str | None = None
    if body.sender_id is None and body.thread_id is None:
        generated_id = f"web_{uuid.uuid4().hex[:12]}"

    raw_sender = body.sender_id if body.sender_id is not None else (body.thread_id or generated_id)
    raw_thread = body.thread_id if body.thread_id is not None else raw_sender

    try:
        effective_sender = normalize_sender_id(raw_sender)
        effective_thread = normalize_sender_id(raw_thread)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        return await handle_webchat_message(
            graph,
            sender_id=effective_sender,
            thread_id=effective_thread,
            message=body.message,
        )
    except HTTPException:
        raise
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
        has_pending_action = bool((snapshot.values or {}).get("pending_action"))

        if not has_interrupt and not has_pending_action:
            raise HTTPException(
                status_code=404,
                detail="No pending approval found for this thread_id.",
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
                config,
                {
                    "pending_action": None,
                    "pending_reservation": None,
                    "approval_status": "rejected",
                    "manager_feedback": body.feedback,
                },
            )
            rejection_reply = format_manager_rejection_reply(body.feedback)
            return {
                "thread_id": thread_id,
                "reply": rejection_reply,
                "response": rejection_reply,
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
    except HTTPException:
        raise
    except Exception:
        logger.exception("approval_invocation_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process approval right now. Please try again.",
        )


@app.post("/webhooks/telegram")
async def telegram_ingest(payload: dict[str, Any]) -> dict[str, Any]:
    parsed = extract_telegram_message(payload)
    if parsed is None:
        return {"status": "ignored", "processed": 0}

    sender_id, text = parsed
    try:
        sender_key = normalize_sender_id(sender_id)
        await handle_webchat_message(graph, sender_id=sender_key, message=text)
        return {"status": "ok", "processed": 1}
    except HTTPException:
        raise
    except Exception:
        logger.exception("telegram_message_processing_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process Telegram message right now.",
        )
