"""Day 14: Automated evaluation runner for the Table Reservation Agent.

Run all scenarios:
    python -m evals.run_evals
"""
import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Generator
from unittest.mock import Mock

import httpx
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.graph import build_graph  # noqa: E402
from app.llm import MODEL_API_KEYS, get_llm  # noqa: E402
from app.observability import (  # noqa: E402
    build_traced_config,
    flush_langfuse,
    is_langfuse_configured,
)
from app.tools import reservation_tools as read_tools  # noqa: E402
from app.tools.save_reservation import RESERVATION_COLUMNS  # noqa: E402

DEFAULT_DATASET = ROOT / "evals" / "dataset.json"
DEFAULT_RESULTS = ROOT / "evals" / "results.json"
DEFAULT_REPORT = ROOT / "EVALS.md"

DATE_TOKEN_RE = re.compile(r"\{\{FUTURE_DATE_(\d+)D\}\}")


def load_dataset(dataset_path: Path = DEFAULT_DATASET) -> list[dict[str, Any]]:
    """Load and validate evaluation scenarios from JSON."""
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("Evaluation dataset must be a non-empty JSON list.")

    required_keys = {"id", "category", "description", "turns", "expected"}
    seen_ids: set[str] = set()
    for idx, case in enumerate(raw):
        if not isinstance(case, dict):
            raise ValueError(f"Scenario at index {idx} must be a JSON object.")
        missing = required_keys.difference(case.keys())
        if missing:
            raise ValueError(
                f"Scenario {case.get('id', idx)} is missing required fields: {sorted(missing)}"
            )
        if case["id"] in seen_ids:
            raise ValueError(f"Duplicate scenario id: {case['id']}")
        seen_ids.add(case["id"])
        if not isinstance(case["turns"], list) or not case["turns"]:
            raise ValueError(f"Scenario {case['id']} must define at least one turn.")
    return raw


def resolve_dynamic_dates(text: str, *, reference_date: datetime | None = None) -> str:
    """Replace relative date placeholders with future/past YYYY-MM-DD strings."""
    now_ist = reference_date or datetime.now(read_tools.INDIA_TIMEZONE)
    base_date = now_ist.date()

    def _replace_future(match: re.Match[str]) -> str:
        days = int(match.group(1))
        return (base_date + timedelta(days=days)).isoformat()

    resolved = DATE_TOKEN_RE.sub(_replace_future, text)
    resolved = resolved.replace("{{PAST_DATE}}", (base_date - timedelta(days=3)).isoformat())
    return resolved


@contextmanager
def isolated_eval_environment(
    fixtures: dict[str, Any] | None = None,
) -> Generator[None, None, None]:
    """Isolate CSV storage in a temp dir and mock outbound WhatsApp HTTP calls."""
    opts = fixtures or {}
    orig_tables = read_tools.TABLES_CSV
    orig_res = read_tools.RESERVATIONS_CSV
    orig_post = httpx.post

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        tables_copy = tmp_path / "tables.csv"
        res_copy = tmp_path / "reservations.csv"

        if opts.get("fully_booked"):
            tables_copy.write_text(
                "table_id,capacity,section,is_active\nT1,2,indoor,true\n",
                encoding="utf-8",
            )
        else:
            tables_copy.write_text(
                orig_tables.read_text(encoding="utf-8"), encoding="utf-8"
            )

        res_copy.write_text(orig_res.read_text(encoding="utf-8"), encoding="utf-8")

        if opts.get("seed_existing_reservation"):
            future_dt = (
                datetime.now(read_tools.INDIA_TIMEZONE) + timedelta(days=20)
            ).replace(hour=19, minute=0, second=0, microsecond=0)
            with res_copy.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=RESERVATION_COLUMNS)
                writer.writerow(
                    {
                        "reservation_id": str(uuid.uuid4()),
                        "guest_name": "Eval Seed Guest",
                        "guest_phone": "+1-555-0101",
                        "party_size": "4",
                        "booking_time": future_dt.isoformat(),
                        "table_id": "T1",
                        "status": "confirmed",
                        "created_at": datetime.now(read_tools.INDIA_TIMEZONE).isoformat(
                            timespec="seconds"
                        ),
                        "updated_at": datetime.now(read_tools.INDIA_TIMEZONE).isoformat(
                            timespec="seconds"
                        ),
                        "special_requests": "",
                        "approval_required": "false",
                        "approved_by": "",
                        "approved_at": "",
                    }
                )

        read_tools.TABLES_CSV = tables_copy
        read_tools.RESERVATIONS_CSV = res_copy
        httpx.post = Mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.eval"}]})
        )
        try:
            yield
        finally:
            read_tools.TABLES_CSV = orig_tables
            read_tools.RESERVATIONS_CSV = orig_res
            httpx.post = orig_post


def extract_tool_calls(messages: list[Any]) -> list[dict[str, Any]]:
    """Extract ordered tool calls from AIMessage history."""
    calls: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            for call in msg.tool_calls:
                calls.append(
                    {
                        "id": call.get("id"),
                        "name": call.get("name"),
                        "args": dict(call.get("args") or {}),
                    }
                )
    return calls


def extract_tool_results(messages: list[Any]) -> list[dict[str, Any]]:
    """Parse JSON payloads from ToolMessage history."""
    results: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            try:
                parsed = json.loads(msg.content) if isinstance(msg.content, str) else msg.content
            except json.JSONDecodeError:
                parsed = {"raw": str(msg.content)}
            results.append(
                {
                    "name": getattr(msg, "name", None),
                    "tool_call_id": msg.tool_call_id,
                    "payload": parsed,
                }
            )
    return results


def verify_live_llm_config() -> tuple[bool, str]:
    """Verify that LLM_MODEL and its required provider API key are configured."""
    model = os.getenv("LLM_MODEL", "").strip()
    if not model:
        return (
            False,
            "LLM_MODEL is not configured. Set LLM_MODEL (e.g., openai:gpt-4o-mini) "
            "and the matching provider API key in .env to run live evaluations.",
        )
    provider, separator, model_id = model.partition(":")
    if not separator or not provider.strip() or not model_id.strip():
        return False, "LLM_MODEL must use '<provider>:<model>' format."
    key_name = MODEL_API_KEYS.get(provider.strip().casefold())
    if key_name and not os.getenv(key_name, "").strip():
        return (
            False,
            f"{key_name} is missing for provider '{provider.strip()}'. "
            "Set it in .env without committing secrets.",
        )
    try:
        get_llm(model)
    except Exception as exc:
        return False, f"Unable to initialize configured LLM '{model}': {exc}"
    return True, model


def classify_failure(
    failures: list[str],
    *,
    is_offline: bool,
    actual_tools: list[str],
    error_detail: str | None,
) -> str:
    """Classify an evaluation failure without masking real defects."""
    if error_detail:
        return "tool_execution_failure"
    if is_offline and not actual_tools:
        return "configuration_failure"
    joined = " ".join(failures).lower()
    if "interrupt" in joined or "approval" in joined:
        return "state_management_failure"
    if "missing required tool" in joined or "forbidden tool" in joined or "order mismatch" in joined:
        return "llm_tool_calling_failure"
    return "agent_reasoning_failure"
def _is_subsequence(expected_order: list[str], actual_names: list[str]) -> bool:
    it = iter(actual_names)
    return all(name in it for name in expected_order)


def evaluate_scenario_outcome(
    case: dict[str, Any],
    *,
    tool_calls: list[dict[str, Any]],
    tool_results: list[dict[str, Any]],
    interrupt_observed: bool,
    final_state: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Compare actual graph execution against expected structural criteria."""
    expected = case["expected"]
    failures: list[str] = []
    actual_names = [c["name"] for c in tool_calls]

    for req_tool in expected.get("required_tools", []):
        if req_tool not in actual_names:
            failures.append(f"Missing required tool call: '{req_tool}'")

    for forbidden in expected.get("forbidden_tools", []):
        if forbidden in actual_names:
            failures.append(f"Forbidden tool was called: '{forbidden}'")

    tool_order = expected.get("tool_order", [])
    if tool_order and not _is_subsequence(tool_order, actual_names):
        failures.append(
            f"Tool execution order mismatch: expected subsequence {tool_order}, got {actual_names}"
        )

    expected_args = expected.get("expected_args", {})
    if expected_args and tool_calls:
        for key, exp_val in expected_args.items():
            matched = any(
                call["args"].get(key) == exp_val for call in tool_calls if key in call["args"]
            )
            if not matched:
                failures.append(f"Expected argument {key}={exp_val!r} not found in tool calls")
    elif expected_args and not tool_calls:
        failures.append(f"Expected tool arguments {expected_args} but no tools were called")

    if expected.get("expect_interrupt") and not interrupt_observed:
        failures.append("Expected manager approval interrupt, but none occurred")
    if expected.get("expect_interrupt") is False and interrupt_observed:
        failures.append("Unexpected manager approval interrupt occurred")

    reservation_confirmed = any(
        isinstance(res.get("payload"), dict)
        and res["payload"].get("success") is True
        and res["payload"].get("status") == "confirmed"
        for res in tool_results
    )
    if expected.get("reservation_expected") and not reservation_confirmed:
        failures.append("Expected confirmed reservation, but none was saved")
    if expected.get("reservation_expected") is False and reservation_confirmed:
        failures.append("Unexpected confirmed reservation was saved")

    return len(failures) == 0, failures


def run_single_scenario(
    case: dict[str, Any],
    *,
    graph_factory=build_graph,
    eval_session_id: str | None = None,
) -> dict[str, Any]:
    """Execute one evaluation scenario end-to-end against the real graph."""
    thread_id = f"eval-{case['id']}-{uuid.uuid4().hex[:8]}"
    tags = [case["id"], case.get("category", "general")]
    config, handler = build_traced_config(
        thread_id=thread_id,
        tags=tags,
        session_id=eval_session_id,
        metadata={"test_id": case["id"], "category": case.get("category", "general")},
    )
    interrupt_observed = False
    final_state: dict[str, Any] = {}
    error_detail: str | None = None
    start_time = time.perf_counter()

    with isolated_eval_environment(case.get("fixtures")):
        try:
            graph = graph_factory(checkpointer=MemorySaver())
            for raw_turn in case["turns"]:
                turn_text = resolve_dynamic_dates(raw_turn)
                final_state = graph.invoke(
                    {"messages": [HumanMessage(content=turn_text)]},
                    config=config,
                )
                if final_state.get("__interrupt__"):
                    interrupt_observed = True
                    if "resume_decision" in case:
                        final_state = graph.invoke(
                            Command(resume=case["resume_decision"]),
                            config=config,
                        )
        except Exception as exc:
            error_detail = f"{type(exc).__name__}: {exc}"

    latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
    trace_id = getattr(handler, "last_trace_id", None) if handler is not None else None

    messages = final_state.get("messages", []) if isinstance(final_state, dict) else []
    tool_calls = extract_tool_calls(messages)
    tool_results = extract_tool_results(messages)

    if error_detail:
        passed = False
        failures = [f"Execution error: {error_detail}"]
    else:
        passed, failures = evaluate_scenario_outcome(
            case,
            tool_calls=tool_calls,
            tool_results=tool_results,
            interrupt_observed=interrupt_observed,
            final_state=final_state,
        )

    last_content = ""
    if messages:
        last_content = str(getattr(messages[-1], "content", "") or "")

    is_offline = not bool(os.getenv("LLM_MODEL", "").strip())
    failure_category = (
        None
        if passed
        else classify_failure(
            failures,
            is_offline=is_offline,
            actual_tools=[c["name"] for c in tool_calls],
            error_detail=error_detail,
        )
    )

    return {
        "id": case["id"],
        "category": case["category"],
        "description": case["description"],
        "thread_id": thread_id,
        "passed": passed,
        "result": "PASS" if passed else "FAIL",
        "failure_category": failure_category,
        "expected_tools": case["expected"].get("required_tools", []),
        "actual_tools": [c["name"] for c in tool_calls],
        "tool_calls": tool_calls,
        "interrupt_observed": interrupt_observed,
        "approval_status": final_state.get("approval_status") if isinstance(final_state, dict) else None,
        "final_reply_preview": last_content[:180],
        "failures": failures,
        "error": error_detail,
        "trace": {
            "eval_session_id": eval_session_id,
            "tags": tags,
            "langfuse_enabled": handler is not None,
            "trace_id": trace_id,
            "latency_ms": latency_ms,
        },
    }


def render_evals_markdown(summary: dict[str, Any]) -> str:
    """Render EVALS.md directly from actual evaluation results."""
    cat_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    for r in summary["scenarios"]:
        cat = r["category"]
        cat_stats[cat]["total"] += 1
        if r["passed"]:
            cat_stats[cat]["passed"] += 1

    lines = [
        "# Agent Evaluation Report (Day 14)",
        "",
        "## 1. Evaluation Summary",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Total test cases | {summary['total']} |",
        f"| Passed | {summary['passed']} |",
        f"| Failed | {summary['failed']} |",
        f"| Pass rate | {summary['pass_rate']}% |",
        f"| Evaluation mode | `{summary.get('eval_mode', 'offline')}` |",
        f"| Model/provider | `{summary['model_provider']}` |",
        f"| Live LLM evaluation | {'Executed' if summary.get('eval_mode') == 'live' else 'Pending (LLM_MODEL / API key not configured)'} |",
        f"| Evaluation date | {summary['timestamp']} |",
        "",
        "## 2. Category-wise Breakdown",
        "",
        "| Category | Passed | Total | Pass Rate |",
        "|---|---|---|---|",
    ]
    for cat, st in cat_stats.items():
        pct = round(100 * st["passed"] / max(st["total"], 1), 1)
        lines.append(f"| {cat} | {st['passed']} | {st['total']} | {pct}% |")

    lines.extend(
        [
            "",
            "## 3. Detailed Evaluation Matrix",
            "",
            "| Test ID | Category | Scenario | Expected Behavior | Actual Behavior | Result |",
            "|---|---|---|---|---|---|",
        ]
    )
    for s in summary["scenarios"]:
        exp_tools = ", ".join(s["expected_tools"]) or "none"
        act_tools = ", ".join(s["actual_tools"]) or "none"
        expected_desc = f"tools=[{exp_tools}]"
        actual_desc = f"tools=[{act_tools}], interrupt={s['interrupt_observed']}"
        lines.append(
            f"| {s['id']} | {s['category']} | {s['description']} | {expected_desc} | {actual_desc} | **{s['result']}** |"
        )

    lines.extend(["", "## 4. Failure Analysis", ""])
    failed_scenarios = [s for s in summary["scenarios"] if not s["passed"]]
    if not failed_scenarios:
        lines.append("All scenarios passed with zero failures.")
    else:
        for s in failed_scenarios:
            reason = "; ".join(s["failures"])
            lines.extend(
                [
                    f"### {s['id']} — {s['description']}",
                    f"- **Expected tools:** `{s['expected_tools']}`",
                    f"- **Actual tools:** `{s['actual_tools']}` (interrupt={s['interrupt_observed']})",
                    f"- **Failure category:** `{s.get('failure_category') or 'unclassified'}`",
                    f"- **Failure reason:** {reason}",
                    (
                        f"- **Root cause:** `OfflineLLM` is active because `LLM_MODEL` is not configured in `.env`, so natural-language reservation tool calls are not emitted."
                        if s.get("failure_category") == "configuration_failure"
                        else f"- **Root cause:** Configured model `{summary['model_provider']}` did not satisfy expected tool-calling or state assertions."
                    ),
                    "- **Relevant component:** `app/llm.py` / `app/graph.py`",
                    "- **Recommended correction:** Configure a tool-capable `LLM_MODEL` in `.env` (e.g. `openai:gpt-4o-mini`) for full natural-language tool calling and re-run `python -m evals.run_evals`.",
                    "",
                ]
            )

    weakest_cat = min(
        cat_stats.items(),
        key=lambda item: item[1]["passed"] / max(item[1]["total"], 1),
    )[0]
    lines.extend(
        [
            "## 5. Agent Performance Analysis",
            "",
            f"- **Configured Model/Provider:** `{summary['model_provider']}`",
            f"- **Overall Pass Rate:** **{summary['pass_rate']}%** ({summary['passed']}/{summary['total']})",
            f"- **Weakest Category:** `{weakest_cat}`",
            "- **Guardrail & HITL Compliance:** Deterministic pre-tool guardrails (`app/guardrails.py`), `human_approval` `interrupt()` gates (`app/graph.py`), and `save_reservation` rules prevent unapproved bookings or invalid inputs regardless of LLM behavior.",
            "",
            "## 6. Improvements and Action Plan",
            "",
            "- **Implemented:** 25-scenario evaluation dataset (`evals/dataset.json`), real-graph evaluation runner (`evals/run_evals.py`), machine-readable results (`evals/results.json`), and framework unit tests (`tests/test_evaluation_runner.py`).",
            "- **Remaining Limitations:** Without `LLM_MODEL` set in `.env`, the agent runs `OfflineLLM`, which only recognizes legacy `find` / `send` commands and cannot perform natural-language reservation slot extraction.",
            "- **Next Steps:** Configure `LLM_MODEL` in `.env` with a live tool-calling model and re-run `python -m evals.run_evals` to benchmark live LLM accuracy.",
            "",
        ]
    )
    return "\n".join(lines)


def run_evaluation_suite(
    *,
    dataset_path: Path = DEFAULT_DATASET,
    results_path: Path = DEFAULT_RESULTS,
    report_path: Path = DEFAULT_REPORT,
    scenario_ids: list[str] | None = None,
    category: str | None = None,
    graph_factory=build_graph,
) -> dict[str, Any]:
    """Execute the evaluation dataset and write results.json and EVALS.md."""
    load_dotenv()
    scenarios = load_dataset(dataset_path)
    if scenario_ids:
        wanted = {s.strip() for s in scenario_ids}
        scenarios = [c for c in scenarios if c["id"] in wanted]
    if category:
        scenarios = [c for c in scenarios if c["category"].casefold() == category.casefold()]

    if not scenarios:
        raise ValueError("No matching scenarios found for the given filter.")

    configured_model = os.getenv("LLM_MODEL", "").strip()
    eval_mode = "live" if configured_model else "offline"
    model_provider = configured_model or "offline:OfflineLLM (no LLM_MODEL configured)"
    eval_session_id = f"eval-session-{uuid.uuid4().hex[:8]}"

    results: list[dict[str, Any]] = []
    try:
        for case in scenarios:
            outcome = run_single_scenario(
                case,
                graph_factory=graph_factory,
                eval_session_id=eval_session_id,
            )
            results.append(outcome)
            print(f"[{outcome['result']}] {outcome['id']} ({outcome['category']}): {outcome['description']}")
    finally:
        flush_langfuse()

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    failed = total - passed
    pass_rate = round(100.0 * passed / max(total, 1), 1)

    summary = {
        "timestamp": datetime.now(read_tools.INDIA_TIMEZONE).isoformat(timespec="seconds"),
        "eval_session_id": eval_session_id,
        "langfuse_enabled": is_langfuse_configured(),
        "eval_mode": eval_mode,
        "model_provider": model_provider,
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": pass_rate,
        "scenarios": results,
    }

    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report_path.write_text(render_evals_markdown(summary), encoding="utf-8")

    print(f"\nOverall Pass Rate: {pass_rate}% ({passed}/{total})")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Table Reservation Agent evaluations.")
    parser.add_argument("--id", nargs="*", help="Optional scenario IDs to run (e.g. TC-01 TC-02)")
    parser.add_argument("--category", type=str, help="Optional category filter")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--require-live-llm",
        action="store_true",
        help="Fail gracefully if LLM_MODEL or provider API credentials are not configured.",
    )
    args = parser.parse_args()

    load_dotenv()
    if args.require_live_llm:
        ok, message = verify_live_llm_config()
        if not ok:
            print(f"Live LLM evaluation stopped: {message}")
            return 2

    summary = run_evaluation_suite(
        dataset_path=args.dataset,
        results_path=args.results,
        report_path=args.report,
        scenario_ids=args.id,
        category=args.category,
    )
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
