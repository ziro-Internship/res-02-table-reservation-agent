"""Day 17 Multi-Client Portability & Swap Tests."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import app.db as db_module
from app.config import (
    ClientConfigurationError,
    clear_client_config_cache,
    get_client_config,
    reload_client_config,
)
from app.graph import build_graph
from app.prompts import build_system_prompt, load_restaurant_context
from app.tools import reservation_tools as read_tools
from app.tools.reservation_tools import compute_slot_end, find_available_tables


def _future_date(days: int = 30) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _write_empty_reservations(path: Path) -> Path:
    path.write_text(
        "reservation_id,guest_name,guest_phone,party_size,booking_time,table_id,status,created_at,updated_at,special_requests,approval_required,approved_by,approved_at\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture(autouse=True)
def _reset_client_config(monkeypatch):
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")
    clear_client_config_cache()
    yield
    clear_client_config_cache()


class _SingleBookingLLM:
    def __init__(self, *, party_size: int, booking_time: str, table_id: str):
        self.party_size = party_size
        self.booking_time = booking_time
        self.table_id = table_id

    def bind_tools(self, _tools):
        return self

    def invoke(self, msgs):
        if isinstance(msgs[-1], ToolMessage):
            return AIMessage(content=f"Tool result: {msgs[-1].content}")
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "save_reservation",
                    "args": {
                        "action": "create",
                        "guest_name": "Swap Test Guest",
                        "guest_phone": "+919000000099",
                        "party_size": self.party_size,
                        "booking_time": self.booking_time,
                        "table_id": self.table_id,
                    },
                    "id": f"call_swap_{self.party_size}",
                }
            ],
        )


def test_swap_client_a_trattoria_bella_profile_and_routing(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")
    cfg = reload_client_config()

    assert cfg.restaurant_name == "Trattoria Bella"
    assert cfg.booking_rules.slot_duration_minutes == 90
    assert cfg.booking_rules.buffer_minutes == 15
    assert cfg.booking_rules.large_party_threshold == 10
    for sec in ("AC", "outdoor", "family", "private_dining"):
        assert sec in cfg.booking_rules.sections

    prompt_ctx = load_restaurant_context()
    assert prompt_ctx["restaurant_name"] == "Trattoria Bella"
    sys_msg = build_system_prompt().format_messages(messages=[])[0].content
    assert "Trattoria Bella" in sys_msg
    assert "Parties larger than 10" in sys_msg

    empty_res = _write_empty_reservations(tmp_path / "res_a.csv")
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", empty_res)

    future_day = _future_date(35)
    avail = find_available_tables(4, future_day, "19:00", section="AC")
    assert avail["ok"] is True
    assert avail["available"] is True
    slot_end = compute_slot_end(
        read_tools._parse_request_datetime(future_day, "19:00", cfg)[0], cfg
    )
    assert slot_end.isoformat().startswith(f"{future_day}T20:30:00")

    # 10 guests -> normal workflow (no manager approval)
    g10 = build_graph(
        _SingleBookingLLM(
            party_size=10,
            booking_time=f"{future_day}T19:00:00+05:30",
            table_id="T13",
        )
    )
    out10 = g10.invoke(
        {"messages": [HumanMessage(content="Book for 10")]},
        {"configurable": {"thread_id": "swap-a-10"}},
    )
    assert "__interrupt__" not in out10
    assert out10.get("requires_approval") is False

    # 11 guests -> triggers manager approval interrupt
    g11 = build_graph(
        _SingleBookingLLM(
            party_size=11,
            booking_time=f"{future_day}T19:00:00+05:30",
            table_id="T1",
        )
    )
    out11 = g11.invoke(
        {"messages": [HumanMessage(content="Book for 11")]},
        {"configurable": {"thread_id": "swap-a-11"}},
    )
    assert "__interrupt__" in out11
    assert out11["approval_status"] == "pending"


def test_swap_client_b_bonsai_sushi_profile_routing_and_guardrails(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client_b.yaml")
    cfg = reload_client_config()

    assert cfg.restaurant_name == "Bonsai Sushi"
    assert cfg.booking_rules.slot_duration_minutes == 60
    assert cfg.booking_rules.buffer_minutes == 10
    assert cfg.booking_rules.large_party_threshold == 6
    assert cfg.booking_rules.sections == ("bar", "indoor")

    prompt_ctx = load_restaurant_context()
    assert prompt_ctx["restaurant_name"] == "Bonsai Sushi"
    sys_msg = build_system_prompt().format_messages(messages=[])[0].content
    assert "Bonsai Sushi" in sys_msg
    assert "Parties larger than 6" in sys_msg

    empty_res = _write_empty_reservations(tmp_path / "res_b.csv")
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", empty_res)

    future_day = _future_date(36)
    avail = find_available_tables(4, future_day, "19:00", section="bar")
    assert avail["ok"] is True
    assert avail["available"] is True
    slot_end = compute_slot_end(
        read_tools._parse_request_datetime(future_day, "19:00", cfg)[0], cfg
    )
    assert slot_end.isoformat().startswith(f"{future_day}T20:00:00")
    assert all(t["section"] == "bar" for t in avail["tables"])

    # Unsupported section rejected
    bad_sec = find_available_tables(2, future_day, "19:00", section="rooftop")
    assert bad_sec["ok"] is False
    assert "unsupported section" in bad_sec["reason"].lower()

    # Outside operating hours (11:00-22:00) rejected
    too_early = find_available_tables(2, future_day, "10:00", section="indoor")
    assert too_early["ok"] is False
    assert "11:00" in too_early["reason"]

    too_late = find_available_tables(2, future_day, "21:30", section="indoor")
    assert too_late["ok"] is False
    assert "22:00" in too_late["reason"]

    # 6 guests -> normal workflow (no manager approval)
    g6 = build_graph(
        _SingleBookingLLM(
            party_size=6,
            booking_time=f"{future_day}T19:00:00+05:30",
            table_id="B8",
        )
    )
    out6 = g6.invoke(
        {"messages": [HumanMessage(content="Book for 6")]},
        {"configurable": {"thread_id": "swap-b-6"}},
    )
    assert "__interrupt__" not in out6
    assert out6.get("requires_approval") is False

    # 8 guests (above threshold 6) -> triggers manager approval interrupt
    g8 = build_graph(
        _SingleBookingLLM(
            party_size=8,
            booking_time=f"{future_day}T19:00:00+05:30",
            table_id="B10",
        )
    )
    out8 = g8.invoke(
        {"messages": [HumanMessage(content="Book for 8")]},
        {"configurable": {"thread_id": "swap-b-8"}},
    )
    assert "__interrupt__" in out8
    assert out8["approval_status"] == "pending"


def test_swap_buffer_and_overlap_detection_for_both_clients(monkeypatch, tmp_path):
    future_day = _future_date(40)

    # Client A: 90m slot + 15m buffer = 105m block (19:00 blocks until 20:45)
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")
    reload_client_config()
    res_a = tmp_path / "res_buf_a.csv"
    with res_a.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "reservation_id",
                "guest_name",
                "guest_phone",
                "party_size",
                "booking_time",
                "table_id",
                "status",
                "created_at",
                "updated_at",
                "special_requests",
                "approval_required",
                "approved_by",
                "approved_at",
            ]
        )
        writer.writerow(
            [
                "11111111-1111-4111-8111-111111111111",
                "Guest A",
                "+919000000001",
                "2",
                f"{future_day}T19:00:00+05:30",
                "T3",
                "confirmed",
                f"{future_day}T10:00:00+05:30",
                f"{future_day}T10:00:00+05:30",
                "",
                "false",
                "",
                "",
            ]
        )
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_a)

    # 20:30 is right after 90m slot but inside 15m buffer -> T3 must be excluded
    during_buf_a = find_available_tables(2, future_day, "20:30", section="AC")
    assert "T3" not in {t["table_id"] for t in during_buf_a["tables"]}

    # 20:45 is after 90m + 15m buffer (20:45 + 90m = 22:15 <= 23:00) -> T3 available
    after_buf_a = find_available_tables(2, future_day, "20:45", section="AC")
    assert "T3" in {t["table_id"] for t in after_buf_a["tables"]}

    # Client B: 60m slot + 10m buffer = 70m block (19:00 blocks until 20:10)
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client_b.yaml")
    reload_client_config()
    res_b = tmp_path / "res_buf_b.csv"
    with res_b.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "reservation_id",
                "guest_name",
                "guest_phone",
                "party_size",
                "booking_time",
                "table_id",
                "status",
                "created_at",
                "updated_at",
                "special_requests",
                "approval_required",
                "approved_by",
                "approved_at",
            ]
        )
        writer.writerow(
            [
                "22222222-2222-4222-8222-222222222222",
                "Guest B",
                "+919000000002",
                "2",
                f"{future_day}T19:00:00+05:30",
                "B1",
                "confirmed",
                f"{future_day}T10:00:00+05:30",
                f"{future_day}T10:00:00+05:30",
                "",
                "false",
                "",
                "",
            ]
        )
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_b)

    # 20:00 is inside 10m buffer -> B1 must be excluded
    during_buf_b = find_available_tables(2, future_day, "20:00", section="bar")
    assert "B1" not in {t["table_id"] for t in during_buf_b["tables"]}

    # 20:10 is after 60m + 10m buffer -> B1 available
    after_buf_b = find_available_tables(2, future_day, "20:10", section="bar")
    assert "B1" in {t["table_id"] for t in after_buf_b["tables"]}


def test_config_validation_rejects_missing_or_invalid_yaml(tmp_path):
    with pytest.raises(ClientConfigurationError, match="Unable to read"):
        get_client_config(tmp_path / "does_not_exist.yaml")

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("restaurant:\n  name: ''\n", encoding="utf-8")
    with pytest.raises(ClientConfigurationError):
        get_client_config(bad_yaml)


def test_db_seeding_resets_tables_when_switching_clients(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client_b.yaml")
    reload_client_config()

    executed_sql: list[str] = []

    class FakeCursor:
        rowcount = 1

        def execute(self, sql, params=None):
            executed_sql.append(sql.strip())

        def fetchone(self):
            return ("Trattoria Bella|tables.csv",)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: FakeConn())
    counts = db_module.init_schema_and_seed()
    assert counts["tables_inserted"] == 12
    assert any("DELETE FROM reservations" in s for s in executed_sql)
    assert any("DELETE FROM tables" in s for s in executed_sql)
