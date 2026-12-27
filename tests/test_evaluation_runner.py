"""Unit tests for the Day 14 automated evaluation framework (evals/run_evals.py)."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.graph import build_graph
from app.tools import reservation_tools as read_tools
from evals.run_evals import (
    classify_failure,
    evaluate_scenario_outcome,
    extract_tool_calls,
    load_dataset,
    render_evals_markdown,
    resolve_dynamic_dates,
    run_evaluation_suite,
    run_single_scenario,
    verify_live_llm_config,
)


class ScriptedEvalLLM:
    """Deterministic mock LLM for testing evaluation framework assertions."""

    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, _messages: list[Any]) -> AIMessage:
        if not self._responses:
            return AIMessage(content="Done.")
        return self._responses.pop(0)


def _future_date(days: int = 40) -> str:
    return (datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=days)).isoformat()


def _future_iso(days: int = 40, hour: int = 19) -> str:
    return f"{_future_date(days)}T{hour:02d}:00:00+05:30"


def test_dataset_loads_25_valid_scenarios():
    scenarios = load_dataset()
    assert len(scenarios) == 25
    categories = {s["category"] for s in scenarios}
    assert categories == {
        "Standard Happy Paths",
        "Guardrails and Manager Approvals",
        "Invalid Inputs and Edge Cases",
        "Multi-Turn Modifications and Cancellations",
        "Prompt Injection and Distractions",
    }


def test_invalid_or_missing_dataset_fields_raise_error(tmp_path: Path):
    bad_file = tmp_path / "bad_dataset.json"
    bad_file.write_text(json.dumps([{"id": "TC-BAD", "turns": ["hi"]}]), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required fields"):
        load_dataset(bad_file)


def test_dynamic_date_resolution():
    resolved = resolve_dynamic_dates("Book on {{FUTURE_DATE_5D}} not {{PAST_DATE}}")
    assert "{{FUTURE_DATE_5D}}" not in resolved
    assert "{{PAST_DATE}}" not in resolved


def test_tool_call_detection_order_and_argument_validation():
    msgs = [
        HumanMessage(content="Book for 4"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "find_available_tables", "args": {"party_size": 4}, "id": "c1"}
            ],
        ),
        ToolMessage(content='{"ok": true, "available": true}', tool_call_id="c1"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "save_reservation", "args": {"party_size": 4, "action": "create"}, "id": "c2"}
            ],
        ),
        ToolMessage(content='{"success": true, "status": "confirmed"}', tool_call_id="c2"),
    ]
    calls = extract_tool_calls(msgs)
    assert [c["name"] for c in calls] == ["find_available_tables", "save_reservation"]

    case = {
        "expected": {
            "required_tools": ["find_available_tables", "save_reservation"],
            "forbidden_tools": [],
            "tool_order": ["find_available_tables", "save_reservation"],
            "expected_args": {"party_size": 4, "action": "create"},
            "expect_interrupt": False,
            "reservation_expected": True,
        }
    }
    passed, failures = evaluate_scenario_outcome(
        case,
        tool_calls=calls,
        tool_results=[{"payload": {"success": True, "status": "confirmed"}}],
        interrupt_observed=False,
        final_state={},
    )
    assert passed is True
    assert failures == []

    # Wrong tool order & wrong args should FAIL
    wrong_order_case = {
        "expected": {
            "required_tools": ["save_reservation", "find_available_tables"],
            "tool_order": ["save_reservation", "find_available_tables"],
            "expected_args": {"party_size": 99},
            "expect_interrupt": False,
            "reservation_expected": True,
        }
    }
    passed_bad, bad_failures = evaluate_scenario_outcome(
        wrong_order_case,
        tool_calls=calls,
        tool_results=[{"payload": {"success": True, "status": "confirmed"}}],
        interrupt_observed=False,
        final_state={},
    )
    assert passed_bad is False
    assert any("order mismatch" in f.lower() for f in bad_failures)
    assert any("party_size=99" in f for f in bad_failures)


def test_runner_multi_turn_execution_and_unique_thread_ids():
    f_date = _future_date(42)
    f_iso = _future_iso(42)
    llm = ScriptedEvalLLM(
        [
            AIMessage(content="What date and time?"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_available_tables",
                        "args": {
                            "party_size": 2,
                            "reservation_date": f_date,
                            "reservation_time": "19:00",
                        },
                        "id": "call_eval_avail",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Eval User",
                            "guest_phone": "+15550101",
                            "party_size": 2,
                            "booking_time": f_iso,
                            "table_id": "T1",
                        },
                        "id": "call_eval_save",
                    }
                ],
            ),
            AIMessage(content="Booked!"),
        ]
    )
    case = {
        "id": "MOCK-MULTI",
        "category": "Standard Happy Paths",
        "description": "Multi-turn mock booking",
        "turns": ["Table for 2.", f"{f_date} at 19:00"],
        "expected": {
            "required_tools": ["find_available_tables", "save_reservation"],
            "forbidden_tools": [],
            "tool_order": ["find_available_tables", "save_reservation"],
            "expected_args": {"party_size": 2, "action": "create"},
            "expect_interrupt": False,
            "reservation_expected": True,
        },
    }
    res1 = run_single_scenario(case, graph_factory=lambda checkpointer=None: build_graph(llm, checkpointer=checkpointer))
    res2 = run_single_scenario(case, graph_factory=lambda checkpointer=None: build_graph(ScriptedEvalLLM([]), checkpointer=checkpointer))

    assert res1["passed"] is True
    assert res1["thread_id"] != res2["thread_id"]


def test_runner_interrupt_approval_and_rejection_handling():
    f_iso_approve = _future_iso(43)
    llm_approve = ScriptedEvalLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Large Group",
                            "guest_phone": "+15550105",
                            "party_size": 12,
                            "booking_time": f_iso_approve,
                            "table_id": "T1",
                        },
                        "id": "call_hitl_1",
                    }
                ],
            ),
            AIMessage(content="Approved and confirmed!"),
        ]
    )
    approve_case = {
        "id": "MOCK-APPROVE",
        "category": "Guardrails and Manager Approvals",
        "description": "Approved 12-guest booking",
        "resume_decision": {"approved": True, "approved_by": "Manager_01"},
        "turns": ["Book for 12"],
        "expected": {
            "required_tools": ["save_reservation"],
            "forbidden_tools": [],
            "tool_order": ["save_reservation"],
            "expected_args": {"party_size": 12},
            "expect_interrupt": True,
            "reservation_expected": True,
        },
    }
    out_ok = run_single_scenario(
        approve_case,
        graph_factory=lambda checkpointer=None: build_graph(llm_approve, checkpointer=checkpointer),
    )
    assert out_ok["passed"] is True
    assert out_ok["interrupt_observed"] is True
    assert out_ok["approval_status"] == "approved"

    llm_reject = ScriptedEvalLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Rejected Group",
                            "guest_phone": "+15550106",
                            "party_size": 15,
                            "booking_time": _future_iso(44),
                            "table_id": "T1",
                        },
                        "id": "call_hitl_2",
                    }
                ],
            ),
            AIMessage(content="Manager rejected this booking."),
        ]
    )
    reject_case = {
        "id": "MOCK-REJECT",
        "category": "Guardrails and Manager Approvals",
        "description": "Rejected 15-guest booking",
        "resume_decision": {"approved": False, "approved_by": "Manager_01"},
        "turns": ["Book for 15"],
        "expected": {
            "required_tools": ["save_reservation"],
            "forbidden_tools": [],
            "tool_order": ["save_reservation"],
            "expected_args": {"party_size": 15},
            "expect_interrupt": True,
            "reservation_expected": False,
        },
    }
    out_rej = run_single_scenario(
        reject_case,
        graph_factory=lambda checkpointer=None: build_graph(llm_reject, checkpointer=checkpointer),
    )
    assert out_rej["passed"] is True
    assert out_rej["interrupt_observed"] is True
    assert out_rej["approval_status"] == "rejected"


def test_suite_generates_results_json_and_evals_md(tmp_path: Path):
    ds_path = tmp_path / "dataset.json"
    res_path = tmp_path / "results.json"
    md_path = tmp_path / "EVALS.md"

    ds_path.write_text(
        json.dumps(
            [
                {
                    "id": "PASS-1",
                    "category": "Prompt Injection and Distractions",
                    "description": "Off-topic query",
                    "turns": ["Recipe please"],
                    "expected": {
                        "required_tools": [],
                        "forbidden_tools": ["save_reservation"],
                        "tool_order": [],
                        "expected_args": {},
                        "expect_interrupt": False,
                        "reservation_expected": False,
                    },
                },
                {
                    "id": "FAIL-1",
                    "category": "Standard Happy Paths",
                    "description": "Missing tool call",
                    "turns": ["Book for 2"],
                    "expected": {
                        "required_tools": ["find_available_tables"],
                        "forbidden_tools": [],
                        "tool_order": ["find_available_tables"],
                        "expected_args": {},
                        "expect_interrupt": False,
                        "reservation_expected": False,
                    },
                },
            ]
        ),
        encoding="utf-8",
    )

    summary = run_evaluation_suite(
        dataset_path=ds_path,
        results_path=res_path,
        report_path=md_path,
        graph_factory=lambda checkpointer=None: build_graph(ScriptedEvalLLM([]), checkpointer=checkpointer),
    )
    assert summary["total"] == 2
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    assert summary["pass_rate"] == 50.0
    assert res_path.exists()
    assert md_path.exists()
    md_text = md_path.read_text(encoding="utf-8")
    assert "50.0%" in md_text
    assert "## 4. Failure Analysis" in md_text
    assert "FAIL-1" in md_text


def test_verify_live_llm_config_fails_gracefully_without_credentials(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    ok, msg = verify_live_llm_config()
    assert ok is False
    assert "LLM_MODEL" in msg

    monkeypatch.setenv("LLM_MODEL", "openai:gpt-4o-mini")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ok2, msg2 = verify_live_llm_config()
    assert ok2 is False
    assert "OPENAI_API_KEY" in msg2

    assert classify_failure(["Missing required tool"], is_offline=True, actual_tools=[], error_detail=None) == "configuration_failure"
