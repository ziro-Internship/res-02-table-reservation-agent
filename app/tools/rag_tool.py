"""LangChain tool for factual restaurant knowledge retrieval (Day 10)."""

from typing import Any

from langchain_core.tools import tool

from app.rag import retrieve_restaurant_context


@tool
def search_restaurant_knowledge(question: str) -> dict[str, Any]:
    """Search restaurant policies, FAQs, and facilities documents to answer factual questions."""
    return retrieve_restaurant_context(question)
