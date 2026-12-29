from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import ValidationError

import app.llm as llm_module
from app.graph import build_graph
from app.llm import (
    LLMConfigurationError,
    OfflineLLM,
    get_bound_llm,
    get_llm,
)
from app.tools import TOOLS, find_available_tables_tool
from app.tools.save_reservation import save_reservation
from app.tools.send_whatsapp_message import send_whatsapp_message


class CapturingModel:
    def __init__(self) -> None:
        self.tools = []

    def bind_tools(self, tools):
        self.tools = list(tools)
        return self


class ErrorResponseModel:
    def __init__(self) -> None:
        self.calls = 0
        self.received_messages = []
        self.bound_tools = []

    def bind_tools(self, tools):
        self.bound_tools = list(tools)
        return self

    def invoke(self, messages):
        self.received_messages.append(messages)
        self.calls += 1
        if self.calls == 1:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {"action": "create", "guest_phone": "invalid"},
                        "id": "test-call-1",
                    }
                ],
            )
        assert isinstance(messages[-1], ToolMessage)
        return AIMessage(content=f"I could not complete that request: {messages[-1].content}")


def test_no_model_selection_uses_offline_llm(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)

    assert isinstance(get_llm(), OfflineLLM)


def test_configured_openai_model_requires_api_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_MODEL", "openai:gpt-4o-mini")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY is required"):
        get_llm()


def test_invalid_model_setting_is_rejected(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_MODEL", "gpt-4o-mini")

    with pytest.raises(LLMConfigurationError, match="provider>:<model"):
        get_llm()


def test_configured_model_initializes_without_exposing_credentials(
    monkeypatch: pytest.MonkeyPatch,
):
    sentinel = object()
    factory_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_init_chat_model(model_name: str, **kwargs):
        factory_calls.append((model_name, kwargs))
        return sentinel

    monkeypatch.setattr(llm_module, "init_chat_model", fake_init_chat_model)
    monkeypatch.setenv("LLM_MODEL", "openai:gpt-4o-mini")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-secret")

    assert get_llm() is sentinel
    assert factory_calls == [("openai:gpt-4o-mini", {"temperature": 0})]


def test_openai_model_binds_registered_tools_without_making_api_call(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-secret")

    model = get_llm("openai:gpt-4o-mini")
    bound_model = model.bind_tools(TOOLS)

    bound_tool_names = {item["function"]["name"] for item in bound_model.kwargs["tools"]}
    assert {
        "find_available_tables",
        "save_reservation",
    } <= bound_tool_names
    assert "send_whatsapp_message" not in bound_tool_names


def test_get_bound_llm_binds_core_tools_and_preserves_existing_registry():
    model = CapturingModel()
    returned_model = get_bound_llm(model)

    assert returned_model is model
    tool_names = {item.name for item in model.tools}
    assert {
        "find_available_tables",
        "save_reservation",
        "get_reservation_by_phone",
    } <= tool_names
    assert "send_whatsapp_message" not in tool_names
    assert {item.name for item in TOOLS} <= tool_names


def test_tool_schemas_expose_expected_parameters():
    assert {
        "party_size",
        "reservation_date",
        "reservation_time",
        "section",
    } <= set(find_available_tables_tool.args)
    assert {
        "action",
        "guest_phone",
        "guest_name",
        "party_size",
        "booking_time",
        "table_id",
        "reservation_id",
        "special_requests",
    } <= set(save_reservation.args)
    assert {"to_phone", "message_body"} <= set(send_whatsapp_message.args)
    availability_schema = find_available_tables_tool.args_schema.model_json_schema()
    save_schema = save_reservation.args_schema.model_json_schema()
    whatsapp_schema = send_whatsapp_message.args_schema.model_json_schema()
    assert availability_schema["properties"]["party_size"]["type"] == "integer"
    assert set(availability_schema["required"]) == {
        "party_size",
        "reservation_date",
        "reservation_time",
    }
    assert set(save_schema["required"]) == {"action"}
    assert set(whatsapp_schema["required"]) == {"to_phone", "message_body"}
    assert save_reservation.args_schema.model_fields["party_size"].is_required() is False
    assert send_whatsapp_message.args_schema.model_fields["to_phone"].is_required()


def test_day_six_and_seven_tool_interfaces_remain_available():
    assert find_available_tables_tool.name == "find_available_tables"
    assert save_reservation.name == "save_reservation"
    assert send_whatsapp_message.name == "send_whatsapp_message"
    assert list(find_available_tables_tool.args) == [
        "party_size",
        "reservation_date",
        "reservation_time",
        "section",
    ]


def test_graph_supplies_dynamic_system_prompt_and_surfaces_tool_failure():
    model = ErrorResponseModel()
    graph = build_graph(model)
    output = graph.invoke(
        {"messages": [HumanMessage(content="Please make a reservation.")]},
        {"configurable": {"thread_id": "day8-tool-error"}},
    )

    system_content = model.received_messages[0][0].content
    assert "professional, friendly, polite, and hospitable" in system_content
    assert "Demo Client" in system_content
    assert "manager approval" in system_content
    assert "guest_phone" in output["messages"][-2].content
    assert "could not complete" in output["messages"][-1].content
    assert "send_whatsapp_message" not in {item.name for item in model.bound_tools}


def test_tool_argument_validation_remains_deterministic():
    with pytest.raises(ValidationError):
        save_reservation.args_schema.model_validate(
            {"action": "create", "party_size": 2.5}
        )
