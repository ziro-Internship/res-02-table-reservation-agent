"""Tests for Render deployment config, non-destructive seeding, checkpointer, and reminders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

import app.db as db_module
import app.graph as graph_module
import app.reminders as reminders_module
from app.checkpointer import PostgresCheckpointSaver
from app.config import clear_client_config_cache

ROOT = Path(__file__).resolve().parents[1]


def test_render_yaml_blueprint_is_valid():
    spec = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))
    assert "databases" in spec and spec["databases"][0]["name"] == "res-02-db"
    services = {s["name"]: s for s in spec["services"]}
    assert "res-02-web" in services
    assert "res-02-reminders" in services
    web = services["res-02-web"]
    assert web["healthCheckPath"] == "/health"
    assert "$PORT" in web["dockerCommand"]
    assert services["res-02-reminders"]["type"] == "cron"


def test_production_seeding_never_deletes_or_overwrites_existing_db(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")
    clear_client_config_cache()

    executed_sql: list[str] = []

    class ProdCursor:
        rowcount = 0

        def __init__(self):
            self._fetchone_vals = [("Trattoria Bella|tables.csv",), (50,)]

        def execute(self, sql, params=None):
            executed_sql.append(sql.strip())

        def fetchone(self):
            return self._fetchone_vals.pop(0) if self._fetchone_vals else None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class ProdConn:
        def cursor(self):
            return ProdCursor()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: ProdConn())
    counts = db_module.init_schema_and_seed()
    assert counts == {"tables_inserted": 0, "reservations_inserted": 0}
    assert not any("DELETE FROM" in s for s in executed_sql)


def test_default_checkpointer_selects_postgres_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    cp = graph_module.default_checkpointer()
    assert isinstance(cp, PostgresCheckpointSaver)


@pytest.mark.anyio
async def test_reminders_deliver_once_and_mark_sent(monkeypatch):
    due_item = {
        "reservation_id": "11111111-1111-4111-8111-111111111111",
        "guest_name": "Riya",
        "guest_phone": "+919000000001",
        "party_size": 4,
        "booking_time": (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%d at %H:%M"),
        "table_id": "T5",
        "section": "indoor",
        "restaurant_name": "Trattoria Bella",
    }
    marked: list[tuple[str, str]] = []

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok-123")
    monkeypatch.setattr(reminders_module, "fetch_due_reminders", lambda lead_hours=3: [due_item])
    monkeypatch.setattr(
        reminders_module,
        "mark_reminder_sent",
        lambda res_id, ch: marked.append((res_id, ch)),
    )

    async def fake_send(chat_id, text, **_kw):
        return {"ok": True}

    monkeypatch.setattr(reminders_module, "send_telegram_message", fake_send)

    res = await reminders_module.run_pending_reminders(
        telegram_chat_map={"+919000000001": "555"}
    )
    assert res == {"checked": 1, "sent": 1, "skipped": 0}
    assert marked == [("11111111-1111-4111-8111-111111111111", "telegram")]


def test_schema_sql_creates_tables_in_valid_foreign_key_order():
    sql = db_module.SCHEMA_SQL
    expected_order = [
        "CREATE TABLE IF NOT EXISTS app_metadata",
        "CREATE TABLE IF NOT EXISTS langgraph_checkpoints",
        "CREATE TABLE IF NOT EXISTS langgraph_writes",
        "CREATE TABLE IF NOT EXISTS telegram_updates",
        "CREATE TABLE IF NOT EXISTS tables",
        "CREATE TABLE IF NOT EXISTS reservations",
        "CREATE TABLE IF NOT EXISTS reservation_reminders",
    ]
    positions = [sql.index(stmt) for stmt in expected_order]
    assert positions == sorted(positions)


def test_repeated_init_schema_and_seed_is_safe_on_empty_production_db(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")
    clear_client_config_cache()

    state = {"tables_count": 0, "client": None}

    class IdempotentCursor:
        rowcount = 1

        def __init__(self):
            self._next = None

        def execute(self, sql, params=None):
            if "SELECT value FROM app_metadata" in sql:
                self._next = (state["client"],) if state["client"] else None
            elif "SELECT COUNT(*) FROM tables" in sql:
                self._next = (state["tables_count"],)
            elif "INSERT INTO tables" in sql:
                state["tables_count"] += 1
                self.rowcount = 1
            elif "INSERT INTO app_metadata" in sql and params:
                state["client"] = params[0]

        def fetchone(self):
            return self._next

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class IdempotentConn:
        def cursor(self):
            return IdempotentCursor()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: IdempotentConn())

    first = db_module.init_schema_and_seed()
    second = db_module.init_schema_and_seed()
    assert first == {"tables_inserted": 50, "reservations_inserted": 0}
    assert second == {"tables_inserted": 0, "reservations_inserted": 0}
