"""Langfuse observability helper for LangGraph and evaluation tracing (Day 15)."""

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def is_langfuse_configured() -> bool:
    """Return True when required Langfuse public and secret keys are present."""
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    return bool(public_key and secret_key)


def create_langfuse_handler() -> Any | None:
    """Create a Langfuse LangChain CallbackHandler when configured, else None."""
    if not is_langfuse_configured():
        return None
    try:
        from langfuse.langchain import CallbackHandler

        return CallbackHandler()
    except Exception:
        logger.warning("langfuse_handler_init_failed")
        return None


def build_traced_config(
    thread_id: str,
    *,
    tags: list[str] | None = None,
    session_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Any | None]:
    """Build a LangGraph RunnableConfig preserving thread_id and optional Langfuse tracing."""
    safe_metadata: dict[str, Any] = {}
    if metadata:
        for key, value in metadata.items():
            if key.lower() in {"phone", "guest_phone", "api_key", "secret", "token"}:
                continue
            safe_metadata[key] = value
    if tags:
        safe_metadata["langfuse_tags"] = list(tags)
    if session_id:
        safe_metadata["langfuse_session_id"] = session_id

    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
    }
    if safe_metadata:
        config["metadata"] = safe_metadata
    if tags:
        config["tags"] = list(tags)

    handler = create_langfuse_handler()
    if handler is not None:
        config["callbacks"] = [handler]

    return config, handler


def flush_langfuse() -> None:
    """Flush pending Langfuse traces safely when Langfuse is configured."""
    if not is_langfuse_configured():
        return
    try:
        from langfuse import get_client

        get_client().flush()
    except Exception:
        logger.warning("langfuse_flush_failed")
