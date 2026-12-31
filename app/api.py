"""HTTP API and channel webhooks for the Table Reservation Agent (Day 12).

Run: uvicorn app.api:app --reload
"""
import logging
import os
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
import time
import uuid
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from app.channels.telegram import (
    extract_telegram_update,
    get_telegram_bot_token,
    get_telegram_webhook_secret,
    is_duplicate_update,
    notify_manager_telegram,
    send_telegram_message,
    verify_telegram_secret,
)
from app.channels.webchat import (
    extract_assistant_response,
    format_manager_rejection_reply,
    handle_webchat_message,
    normalize_sender_id,
)
from app.config import ClientConfigurationError, get_client_config
from app.db import (
    check_database_health,
    init_schema_and_seed,
    is_database_configured,
    is_production_env,
    wait_for_db,
)
from app.graph import build_graph

load_dotenv()
_LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=getattr(logging, _LOG_LEVEL, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
_RATE_LOCK = Lock()
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def _allowed_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "").strip()
    origins = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    public_url = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_url and public_url not in origins:
        origins.append(public_url)
    if not origins:
        origins = ["http://localhost:8000", "http://127.0.0.1:8000"]
    return [o for o in origins if o != "*"]


def _enforce_rate_limit(client_key: str) -> None:
    raw_limit = os.getenv("RATE_LIMIT_PER_MINUTE", "60").strip()
    try:
        limit = int(raw_limit)
    except ValueError:
        limit = 60
    if limit <= 0:
        return
    now = time.monotonic()
    window_start = now - 60.0
    with _RATE_LOCK:
        bucket = _RATE_BUCKETS[client_key]
        while bucket and bucket[0] < window_start:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please wait a moment and try again.",
            )
        bucket.append(now)


def validate_startup_environment() -> None:
    """Validate configuration and required production environment variables."""
    get_client_config()
    if is_production_env() and not is_database_configured():
        raise RuntimeError(
            "DATABASE_URL must be configured when APP_ENV=production."
        )
    if is_production_env() and not get_telegram_webhook_secret():
        logger.warning("telegram_webhook_secret_missing_in_production")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Validate config and initialize PostgreSQL schema on startup."""
    validate_startup_environment()
    if is_database_configured():
        db_ready = wait_for_db(max_attempts=5, delay_seconds=1.0)
        if not db_ready:
            if is_production_env():
                raise RuntimeError("PostgreSQL database is unreachable during production startup.")
        else:
            try:
                init_schema_and_seed()
                logger.info("startup_db_ready")
            except Exception:
                logger.exception("startup_db_init_failed")
                if is_production_env():
                    raise
    yield


app = FastAPI(title="Table Reservation Agent API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Telegram-Bot-Api-Secret-Token"],
)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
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
    restaurant_name: str | None = None
    booking_summary: dict[str, Any] | None = None


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool
    approved_by: str = Field(default="manager", min_length=1, max_length=64)
    feedback: str | None = Field(default=None, max_length=500)


@app.get("/", include_in_schema=False)
@app.get("/webchat", include_in_schema=False)
def webchat_ui():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="WebChat UI is not available.")
    return FileResponse(str(index_file))


@app.get("/api/v1/config")
def public_config() -> dict[str, Any]:
    """Return non-sensitive public restaurant metadata for the WebChat UI."""
    cfg = get_client_config()
    return {
        "restaurant_name": cfg.restaurant_name,
        "cuisine": cfg.cuisine,
        "timezone": cfg.timezone_name,
        "opening_hours": cfg.opening_hours_summary(),
        "sections": list(cfg.booking_rules.sections),
    }


@app.get("/health")
def health():
    config_ok = True
    try:
        get_client_config()
    except ClientConfigurationError:
        config_ok = False

    if not is_database_configured():
        if not config_ok:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unhealthy",
                    "application": "RES-02 Table Reservation Agent",
                    "config": "error",
                },
            )
        return {"ok": True}

    ok, db_status = check_database_health()
    overall_ok = ok and config_ok
    payload: dict[str, Any] = {
        "status": "healthy" if overall_ok else "unhealthy",
        "application": "RES-02 Table Reservation Agent",
        "database": db_status,
    }
    if not config_ok:
        payload["config"] = "error"
    if not overall_ok:
        return JSONResponse(status_code=503, content=payload)
    return payload


async def _handle_chat_request(body: ChatIn, request: Request) -> dict[str, Any]:
    client_host = request.client.host if request.client else "unknown"
    _enforce_rate_limit(client_host)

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
        result = await handle_webchat_message(
            graph,
            sender_id=effective_sender,
            thread_id=effective_thread,
            message=body.message,
        )
        try:
            result["restaurant_name"] = get_client_config().restaurant_name
        except ClientConfigurationError:
            pass
        return result
    except HTTPException:
        raise
    except Exception:
        logger.exception("chat_invocation_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process your request right now. Please try again.",
        )


@app.post("/chat", response_model=ChatOut)
async def chat(body: ChatIn, request: Request) -> dict[str, Any]:
    return await _handle_chat_request(body, request)


@app.post("/api/v1/chat", response_model=ChatOut)
async def chat_v1(body: ChatIn, request: Request) -> dict[str, Any]:
    return await _handle_chat_request(body, request)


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
            if thread_id.startswith("tg_") and get_telegram_bot_token():
                await send_telegram_message(thread_id[3:], response_text)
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
async def telegram_ingest(
    payload: dict[str, Any],
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    if not verify_telegram_secret(x_telegram_bot_api_secret_token):
        raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret.")

    parsed = extract_telegram_update(payload)
    if parsed is None:
        return {"status": "ignored", "processed": 0}

    update_id, chat_id, sender_id, text = parsed
    if is_duplicate_update(update_id):
        return {"status": "duplicate", "processed": 0}

    try:
        sender_key = normalize_sender_id(sender_id)
        result = await handle_webchat_message(
            graph, sender_id=sender_key, message=text
        )
        if get_telegram_bot_token():
            await send_telegram_message(chat_id, result["response"])
            if result.get("status") == "pending_approval":
                await notify_manager_telegram(
                    thread_id=result["thread_id"],
                    pending_action=result.get("pending_action"),
                    restaurant_name=get_client_config().restaurant_name,
                )
        return {"status": "ok", "processed": 1}
    except HTTPException:
        raise
    except Exception:
        logger.exception("telegram_message_processing_failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to process Telegram message right now.",
        )
