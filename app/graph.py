"""The agent graph (Days 5, 9-11).

    START -> agent -> approval_check -> (human_approval | tools | agent | END)

- agent:          the LLM reads the chat and either answers or asks for a tool.
- approval_check: runs deterministic input guardrails and checks HITL rules.
- human_approval: pauses via LangGraph interrupt() for manager decision on sensitive bookings.
- tools:          runs validated tools and gives results back to the agent.
"""
import json
import os
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt

from app.db import is_database_configured, is_production_env
from app.guardrails import evaluate_approval_requirement, validate_tool_call
from app.llm import get_bound_llm
from app.prompts import build_system_prompt
from app.state import AgentState
from app.tools import NEEDS_APPROVAL, TOOLS
from app.tools.save_reservation import trusted_manager_approval


def should_continue(state: AgentState) -> str:
    """Route to 'tools' when the latest AIMessage requests tool calls, else END."""
    messages = state.get("messages") if isinstance(state, dict) else None
    if not messages:
        return END
    last = messages[-1]
    if isinstance(last, AIMessage) and getattr(last, "tool_calls", None):
        return "tools"
    return END


def make_call_model(llm: Any | None = None):
    """Build the agent node using the tool-bound LLM and dynamic system prompt."""
    model = get_bound_llm(llm)

    def call_model(state: AgentState) -> dict[str, list[AIMessage]]:
        """Invoke the LLM with formatted system context and message history."""
        messages = state.get("messages", [])
        try:
            prompt = build_system_prompt()
            formatted = prompt.format_messages(messages=messages)
            reply = model.invoke(formatted)
        except Exception:
            reply = AIMessage(
                content=(
                    "I'm sorry, I ran into a temporary issue while processing your request. "
                    "Please try again in a moment."
                )
            )
        return {"messages": [reply]}

    return call_model


def default_checkpointer() -> Any:
    """Use durable PostgreSQL checkpointing in production, else MemorySaver."""
    use_pg = os.getenv("USE_POSTGRES_CHECKPOINTER", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if is_database_configured() and (is_production_env() or use_pg):
        from app.checkpointer import PostgresCheckpointSaver

        return PostgresCheckpointSaver()
    return MemorySaver()


def build_graph(llm: Any | None = None, checkpointer: Any | None = None):
    """Compile the LangGraph reservation workflow with guardrails, HITL, and ToolNode."""
    call_model = make_call_model(llm)
    tool_node = ToolNode(TOOLS)

    def after_agent(state: AgentState) -> str:
        return "approval_check" if should_continue(state) == "tools" else END

    def approval_check(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        calls = list(getattr(last, "tool_calls", []) or [])
        executed_ids = set(state.get("executed_tool_call_ids") or [])

        # 1. Deterministic input validation & duplicate-execution guard before any tool runs.
        for call in calls:
            call_id = call.get("id", "")
            if call["name"] == "save_reservation" and call_id in executed_ids:
                return {
                    "messages": [
                        ToolMessage(
                            content=json.dumps(
                                {
                                    "success": False,
                                    "status": "rejected",
                                    "message": "Duplicate reservation execution blocked.",
                                }
                            ),
                            tool_call_id=call_id,
                        )
                    ],
                    "pending_action": None,
                    "pending_reservation": None,
                    "requires_approval": False,
                }

            sanitized_args, validation_error = validate_tool_call(
                call["name"], call.get("args", {})
            )
            if validation_error is not None:
                return {
                    "messages": [
                        ToolMessage(
                            content=json.dumps(
                                {
                                    "success": False,
                                    "status": "rejected",
                                    "error": validation_error,
                                }
                            ),
                            tool_call_id=call_id,
                        )
                    ],
                    "pending_action": None,
                    "pending_reservation": None,
                    "requires_approval": False,
                }
            call["args"] = sanitized_args

        # 2. Check sensitive booking rules (>10 guests, private area, deposit).
        for call in calls:
            if call["name"] == "save_reservation":
                needs_approval, reason = evaluate_approval_requirement(
                    call["name"], call.get("args", {})
                )
                if needs_approval and not state.get("approved"):
                    return {
                        "requires_approval": True,
                        "approval_status": "pending",
                        "approval_reason": reason,
                        "pending_reservation": dict(call.get("args", {})),
                        "pending_action": call,
                        "manager_feedback": None,
                    }

        # 3. Check outbound message gate (NEEDS_APPROVAL).
        risky_messages = [c for c in calls if c["name"] in NEEDS_APPROVAL]
        if risky_messages and not state.get("approved"):
            return {
                "requires_approval": True,
                "approval_status": "pending",
                "approval_reason": "Outbound customer message requires manager approval.",
                "pending_action": risky_messages[0],
                "pending_reservation": None,
            }

        return {
            "requires_approval": False,
            "pending_action": None,
            "pending_reservation": None,
        }

    def after_approval_check(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, ToolMessage):
            return "agent"
        if state.get("requires_approval") and state.get("pending_reservation") and not state.get("approved"):
            return "human_approval"
        if state.get("pending_action") and not state.get("approved"):
            return END
        return "tools"

    def human_approval(state: AgentState) -> dict[str, Any]:
        payload = {
            "type": "manager_approval",
            "reservation": state.get("pending_reservation"),
            "reason": state.get("approval_reason"),
            "pending_action": state.get("pending_action"),
        }
        decision = interrupt(payload)

        if isinstance(decision, dict):
            is_approved = decision.get("approved") is True
            manager_id = str(decision.get("approved_by") or "manager").strip() or "manager"
            feedback = str(decision.get("feedback") or "").strip() or None
        else:
            is_approved = decision is True
            manager_id = "manager"
            feedback = None

        if is_approved:
            return {
                "approved": True,
                "approval_status": "approved",
                "manager_id": manager_id,
                "manager_feedback": feedback,
            }

        pending_call = state.get("pending_action") or {}
        call_id = pending_call.get("id", "rejected_call")
        reason_text = feedback or "Manager rejected the sensitive reservation request."
        return {
            "approved": False,
            "requires_approval": False,
            "approval_status": "rejected",
            "manager_id": manager_id,
            "manager_feedback": feedback,
            "pending_action": None,
            "pending_reservation": None,
            "messages": [
                ToolMessage(
                    content=json.dumps(
                        {
                            "success": False,
                            "status": "rejected",
                            "message": reason_text,
                        }
                    ),
                    tool_call_id=call_id,
                )
            ],
        }

    def after_human_approval(state: AgentState) -> str:
        if state.get("approval_status") == "approved" and state.get("approved"):
            return "tools"
        return "agent"

    def run_tools(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        calls = list(getattr(last, "tool_calls", []) or [])
        for call in calls:
            sanitized_args, validation_error = validate_tool_call(
                call["name"], call.get("args", {})
            )
            if validation_error is None:
                call["args"] = sanitized_args
        executed = list(state.get("executed_tool_call_ids") or [])

        if state.get("approved") and state.get("approval_status") == "approved":
            manager_id = str(state.get("manager_id") or "manager")
            with trusted_manager_approval(manager_id):
                result = tool_node.invoke(state)
        else:
            result = tool_node.invoke(state)

        for call in calls:
            if call["name"] == "save_reservation" and call.get("id"):
                if call["id"] not in executed:
                    executed.append(call["id"])

        return {
            **result,
            "approved": False,
            "requires_approval": False,
            "pending_action": None,
            "pending_reservation": None,
            "executed_tool_call_ids": executed,
        }

    workflow = StateGraph(AgentState)
    workflow.add_node("agent", call_model)
    workflow.add_node("approval_check", approval_check)
    workflow.add_node("human_approval", human_approval)
    workflow.add_node("tools", run_tools)

    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges(
        "agent", after_agent, {"approval_check": "approval_check", END: END}
    )
    workflow.add_conditional_edges(
        "approval_check",
        after_approval_check,
        {
            "human_approval": "human_approval",
            "tools": "tools",
            "agent": "agent",
            END: END,
        },
    )
    workflow.add_conditional_edges(
        "human_approval",
        after_human_approval,
        {"tools": "tools", "agent": "agent"},
    )
    workflow.add_edge("tools", "agent")
    return workflow.compile(checkpointer=checkpointer or default_checkpointer())


if __name__ == "__main__":
    from dotenv import load_dotenv
    from langchain_core.messages import HumanMessage

    load_dotenv()
    graph = build_graph()
    config = {"configurable": {"thread_id": "cli"}}
    print("Type a message (Ctrl+C to stop).")
    while True:
        out = graph.invoke({"messages": [HumanMessage(content=input("> "))]}, config)
        if out.get("pending_action"):
            print(f"Needs your approval: {out['pending_action']}")
            if input("Approve? (y/n) ").strip().lower() == "y":
                graph.update_state(config, {"approved": True}, as_node="agent")
                out = graph.invoke(None, config)
            else:
                graph.update_state(config, {"pending_action": None})
                print("Okay, cancelled.")
                continue
        print(out["messages"][-1].content)
