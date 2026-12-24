"""HTTP API for your agent (Day 12). Run: uvicorn app.api:app --reload"""
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from pydantic import BaseModel, Field

from app.graph import build_graph

load_dotenv()
app = FastAPI(title="Agent API")
graph = build_graph()


class ChatIn(BaseModel):
    thread_id: str | None = Field(default=None, min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool
    approved_by: str = Field(default="manager", min_length=1, max_length=64)
    feedback: str | None = Field(default=None, max_length=500)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/chat")
def chat(body: ChatIn):
    thread_id = body.thread_id or str(uuid.uuid4())
    out = graph.invoke(
        {"messages": [HumanMessage(content=body.message)]},
        {"configurable": {"thread_id": thread_id}},
    )
    return {
        "thread_id": thread_id,
        "reply": out["messages"][-1].content,
        "pending_action": out.get("pending_action"),
        "approval_status": out.get("approval_status"),
        "pending_reservation": out.get("pending_reservation"),
    }


@app.post("/approve")
def approve(body: ApproveIn):
    config = {"configurable": {"thread_id": body.thread_id}}
    snapshot = graph.get_state(config)
    has_interrupt = any(getattr(task, "interrupts", None) for task in (snapshot.tasks or ()))

    if has_interrupt:
        out = graph.invoke(
            Command(
                resume={
                    "approved": body.approve,
                    "approved_by": body.approved_by,
                    "feedback": body.feedback,
                }
            ),
            config,
        )
        return {
            "thread_id": body.thread_id,
            "reply": out["messages"][-1].content,
            "pending_action": out.get("pending_action"),
            "approval_status": out.get("approval_status"),
        }

    if not body.approve:
        graph.update_state(config, {"pending_action": None, "approval_status": "rejected"})
        return {
            "thread_id": body.thread_id,
            "reply": "Okay, I won't do that.",
            "pending_action": None,
            "approval_status": "rejected",
        }
    # Run the waiting tool call, then let the agent answer.
    graph.update_state(config, {"approved": True}, as_node="agent")
    out = graph.invoke(None, config)
    return {
        "thread_id": body.thread_id,
        "reply": out["messages"][-1].content,
        "pending_action": out.get("pending_action"),
        "approval_status": out.get("approval_status"),
    }
