"""The agent graph (Days 5, 9-11).

    START -> agent -> (tool call?) -> approval -> tools -> agent -> ... -> END

- agent:    the LLM reads the chat and either answers or asks for a tool.
- approval: risky tools (NEEDS_APPROVAL) stop here until state["approved"] is True.
- tools:    runs the tool and gives the result back to the agent.
"""
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.llm import get_bound_llm
from app.prompts import build_system_prompt
from app.state import AgentState
from app.tools import NEEDS_APPROVAL, TOOLS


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
    prompt = build_system_prompt()

    def call_model(state: AgentState) -> dict[str, list[AIMessage]]:
        """Invoke the LLM with formatted system context and message history."""
        messages = state.get("messages", [])
        try:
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


def build_graph(llm: Any | None = None, checkpointer: Any | None = None):
    """Compile the LangGraph reservation workflow with approval and ToolNode."""
    call_model = make_call_model(llm)

    def after_agent(state: AgentState) -> str:
        return "approval" if should_continue(state) == "tools" else END

    def approval(state: AgentState) -> dict[str, Any]:
        calls = state["messages"][-1].tool_calls
        risky = [c for c in calls if c["name"] in NEEDS_APPROVAL]
        if risky and not state.get("approved"):
            return {"pending_action": risky[0]}
        return {"pending_action": None, "approved": False}

    def after_approval(state: AgentState) -> str:
        return END if state.get("pending_action") else "tools"

    workflow = StateGraph(AgentState)
    workflow.add_node("agent", call_model)
    workflow.add_node("approval", approval)
    workflow.add_node("tools", ToolNode(TOOLS))
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges("agent", after_agent, {"approval": "approval", END: END})
    workflow.add_conditional_edges("approval", after_approval, {"tools": "tools", END: END})
    workflow.add_edge("tools", "agent")
    return workflow.compile(checkpointer=checkpointer or MemorySaver())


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
