"""Picks the language model (Day 8).

With LLM_MODEL set (see .env.example) the real model is used. Without it, OfflineLLM runs:
a tiny rule-based stand-in so the graph, tests and evals work with no API key.
"""
import os
import re
import uuid
from typing import Any, Sequence

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.tools import TOOLS

MODEL_API_KEYS = {
    "openai": "OPENAI_API_KEY",
    "google_genai": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
}


class LLMConfigurationError(ValueError):
    """Raised when a configured model cannot be initialized safely."""


class OfflineLLM:
    """Rule-based stand-in for an LLM. Good enough to test the wiring, not to ship."""

    def __init__(self) -> None:
        self.bound_tools: tuple[BaseTool, ...] = ()

    def bind_tools(self, tools: Sequence[BaseTool]) -> "OfflineLLM":
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, messages: list[BaseMessage]) -> AIMessage:
        last = messages[-1]
        if isinstance(last, ToolMessage):
            return AIMessage(content=f"Here is what I found: {last.content}")
        text = last.content if isinstance(last, HumanMessage) else ""
        text = text if isinstance(text, str) else str(text)
        found = re.search(r"(?:find|look ?up|search)\s+(.+)", text, re.I)
        if found:
            return _call("lookup_record", {"query": found.group(1).strip(" .?!")})
        sent = re.search(r"(?:send|message)\s+(\w+)\s*[:,-]\s*(.+)", text, re.I)
        if sent:
            return _call("send_message", {"to": sent.group(1), "text": sent.group(2).strip()})
        return AIMessage(content="I can look up records ('find <name or city>') or send a message ('send <name>: <text>').")


def _call(name: str, args: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}])


def get_llm(model_name: str | None = None) -> Any:
    """Load the configured chat model, or use OfflineLLM when none is selected."""
    configured_model = (
        model_name if model_name is not None else os.getenv("LLM_MODEL", "")
    ).strip()
    if not configured_model:
        return OfflineLLM()

    provider, separator, model_id = configured_model.partition(":")
    if not separator or not provider.strip() or not model_id.strip():
        raise LLMConfigurationError(
            "LLM_MODEL must use the '<provider>:<model>' format."
        )

    api_key_name = MODEL_API_KEYS.get(provider.strip().casefold())
    if api_key_name and not os.getenv(api_key_name, "").strip():
        raise LLMConfigurationError(
            f"{api_key_name} is required when using {provider.strip()} models."
        )
    try:
        return init_chat_model(configured_model, temperature=0)
    except ImportError as exc:
        raise LLMConfigurationError(
            f"The provider package for {provider.strip()} is not installed."
        ) from exc


def get_bound_llm(llm: Any | None = None) -> Any:
    """Bind the registered LangChain tools to a real or injected chat model."""
    model = llm if llm is not None else get_llm()
    return model.bind_tools(TOOLS)
