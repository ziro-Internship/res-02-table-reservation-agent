"""Regression tests for PostgresCheckpointSaver metadata serialization and compatibility."""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import app.checkpointer as cp_module
import app.db as db_module
from app.checkpointer import PostgresCheckpointSaver
from app.graph import build_graph


class _InMemoryPgStore:
    """Minimal in-memory SQL store emulating langgraph_checkpoints and langgraph_writes."""

    def __init__(self):
        self.checkpoints: dict[tuple[str, str, str], tuple[Any, ...]] = {}
        self.writes: dict[tuple[str, str, str, str, int], tuple[Any, ...]] = {}

    def connect(self):
        store = self

        class Cursor:
            def __init__(self):
                self._rows: list[tuple[Any, ...]] = []

            def execute(self, sql: str, params: tuple[Any, ...] = ()):
                q = " ".join(sql.split())
                if q.startswith("INSERT INTO langgraph_checkpoints"):
                    t_id, ns, cp_id, p_id, c_type, c_bytes, m_type, m_bytes = params
                    store.checkpoints[(t_id, ns, cp_id)] = (
                        t_id,
                        ns,
                        cp_id,
                        p_id,
                        c_type,
                        c_bytes,
                        m_type,
                        m_bytes,
                    )
                elif q.startswith("INSERT INTO langgraph_writes"):
                    t_id, ns, cp_id, task_id, idx, ch, w_type, w_bytes = params
                    store.writes[(t_id, ns, cp_id, task_id, idx)] = (
                        task_id,
                        ch,
                        w_type,
                        w_bytes,
                    )
                elif "FROM langgraph_checkpoints" in q:
                    if "checkpoint_id = %s" in q:
                        t_id, ns, cp_id = params
                        row = store.checkpoints.get((t_id, ns, cp_id))
                        self._rows = [row] if row else []
                    elif "WHERE thread_id = %s AND checkpoint_ns = %s" in q:
                        t_id, ns = params
                        matches = [
                            v for (k_t, k_n, _), v in store.checkpoints.items()
                            if k_t == t_id and k_n == ns
                        ]
                        matches.sort(key=lambda r: r[2], reverse=True)
                        self._rows = matches[:1] if "LIMIT 1" in q else matches
                    else:
                        matches = list(store.checkpoints.values())
                        matches.sort(key=lambda r: r[2], reverse=True)
                        self._rows = matches
                elif "FROM langgraph_writes" in q:
                    t_id, ns, cp_id = params
                    self._rows = [
                        v
                        for (k_t, k_n, k_c, _, _), v in sorted(store.writes.items())
                        if k_t == t_id and k_n == ns and k_c == cp_id
                    ]

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class Conn:
            def cursor(self):
                return Cursor()

            def commit(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return Conn()


def test_msgpack_and_json_metadata_roundtrip_via_get_tuple_and_list(monkeypatch):
    store = _InMemoryPgStore()
    monkeypatch.setattr(cp_module, "get_connection", store.connect)
    saver = PostgresCheckpointSaver()

    cfg = {"configurable": {"thread_id": "t-serde-1", "checkpoint_ns": ""}}
    cp = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-30T10:00:00+00:00",
        "channel_values": {"messages": []},
        "channel_versions": {},
        "versions_seen": {},
    }
    meta = {"source": "loop", "step": 1, "parents": {}}

    saved_cfg = saver.put(cfg, cp, meta, {})
    tup = saver.get_tuple(saved_cfg)
    assert tup is not None
    assert tup.metadata["source"] == "loop"
    assert tup.metadata["step"] == 1

    listed = list(saver.list(cfg, filter={"source": "loop"}))
    assert len(listed) == 1
    assert listed[0].metadata["step"] == 1

    # Explicit JSON metadata record
    json_bytes = json.dumps({"source": "input", "step": 2}).encode("utf-8")
    store.checkpoints[("t-serde-json", "", "0002")] = (
        "t-serde-json",
        "",
        "0002",
        None,
        "msgpack",
        saver.serde.dumps_typed(cp)[1],
        "json",
        json_bytes,
    )
    tup_json = saver.get_tuple({"configurable": {"thread_id": "t-serde-json"}})
    assert tup_json is not None
    assert tup_json.metadata == {"source": "input", "step": 2}


def test_legacy_checkpoints_without_metadata_type_decode_safely(monkeypatch):
    store = _InMemoryPgStore()
    monkeypatch.setattr(cp_module, "get_connection", store.connect)
    saver = PostgresCheckpointSaver()

    cp = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-30T10:00:00+00:00",
        "channel_values": {},
        "channel_versions": {},
        "versions_seen": {},
    }
    _, cp_bytes = saver.serde.dumps_typed(cp)
    _, msgpack_meta_bytes = saver.serde.dumps_typed({"source": "loop", "step": 3})
    json_meta_bytes = json.dumps({"source": "input", "step": 0}).encode("utf-8")

    store.checkpoints[("legacy-msgpack", "", "0001")] = (
        "legacy-msgpack",
        "",
        "0001",
        None,
        "msgpack",
        cp_bytes,
        None,
        msgpack_meta_bytes,
    )
    store.checkpoints[("legacy-json", "", "0001")] = (
        "legacy-json",
        "",
        "0001",
        None,
        "msgpack",
        cp_bytes,
        None,
        json_meta_bytes,
    )

    tup_mp = saver.get_tuple({"configurable": {"thread_id": "legacy-msgpack"}})
    tup_js = saver.get_tuple({"configurable": {"thread_id": "legacy-json"}})
    assert tup_mp is not None and tup_mp.metadata["step"] == 3
    assert tup_js is not None and tup_js.metadata["step"] == 0

    listed = list(saver.list(None))
    by_thread = {item.config["configurable"]["thread_id"]: item.metadata for item in listed}
    assert set(by_thread.keys()) == {"legacy-msgpack", "legacy-json"}
    assert by_thread["legacy-msgpack"] == {"source": "loop", "step": 3}
    assert by_thread["legacy-json"] == {"source": "input", "step": 0}


def test_corrupted_legacy_json_raises_instead_of_silent_fallback(monkeypatch):
    store = _InMemoryPgStore()
    monkeypatch.setattr(cp_module, "get_connection", store.connect)
    saver = PostgresCheckpointSaver()

    cp = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-30T10:00:00+00:00",
        "channel_values": {},
        "channel_versions": {},
        "versions_seen": {},
    }
    _, cp_bytes = saver.serde.dumps_typed(cp)
    store.checkpoints[("legacy-corrupt", "", "0001")] = (
        "legacy-corrupt",
        "",
        "0001",
        None,
        "msgpack",
        cp_bytes,
        None,
        b"{broken-json",
    )

    with pytest.raises(json.JSONDecodeError):
        saver.get_tuple({"configurable": {"thread_id": "legacy-corrupt"}})


@pytest.mark.anyio
async def test_aput_persists_metadata_type_and_retrieves_via_get_tuple(monkeypatch):
    store = _InMemoryPgStore()
    monkeypatch.setattr(cp_module, "get_connection", store.connect)
    saver = PostgresCheckpointSaver()

    cfg = {"configurable": {"thread_id": "t-aput-1", "checkpoint_ns": ""}}
    cp = {
        "v": 1,
        "id": "0001",
        "ts": "2026-12-30T10:00:00+00:00",
        "channel_values": {"messages": []},
        "channel_versions": {},
        "versions_seen": {},
    }
    meta = {"source": "loop", "step": 5, "parents": {}}

    saved_cfg = await saver.aput(cfg, cp, meta, {})
    stored_row = store.checkpoints[("t-aput-1", "", "0001")]
    assert stored_row[6] == "msgpack"

    tup_sync = saver.get_tuple(saved_cfg)
    tup_async = await saver.aget_tuple(saved_cfg)
    assert tup_sync is not None and tup_sync.metadata["step"] == 5
    assert tup_async is not None and tup_async.metadata["source"] == "loop"


def test_multi_turn_webchat_restores_previous_checkpoint(monkeypatch):
    store = _InMemoryPgStore()
    monkeypatch.setattr(cp_module, "get_connection", store.connect)
    saver = PostgresCheckpointSaver()

    class MemoryEchoLLM:
        def bind_tools(self, _tools):
            return self

        def invoke(self, msgs):
            human_msgs = [m.content for m in msgs if isinstance(m, HumanMessage)]
            return AIMessage(content=" | ".join(human_msgs))

    graph = build_graph(MemoryEchoLLM(), checkpointer=saver)
    cfg = {"configurable": {"thread_id": "webchat-multi-1"}}

    out1 = graph.invoke({"messages": [HumanMessage(content="Table for 4")]}, cfg)
    assert out1["messages"][-1].content == "Table for 4"

    # Second turn must restore checkpoint (including msgpack metadata) without UnicodeDecodeError
    out2 = graph.invoke({"messages": [HumanMessage(content="Tomorrow at 7 PM")]}, cfg)
    assert out2["messages"][-1].content == "Table for 4 | Tomorrow at 7 PM"


def test_schema_sql_includes_idempotent_metadata_type_migration(monkeypatch):
    sql_upper = db_module.SCHEMA_SQL.upper()
    assert "DROP TABLE" not in sql_upper
    assert "TRUNCATE" not in sql_upper
    assert "DELETE FROM" not in sql_upper
    assert "metadata_type VARCHAR(64)" in db_module.SCHEMA_SQL
    assert "ADD COLUMN IF NOT EXISTS metadata_type VARCHAR(64)" in db_module.SCHEMA_SQL

    # Execute init_schema_and_seed() twice against a mocked existing DB (not live PostgreSQL)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setenv("CLIENT_CONFIG_PATH", "config/client.yaml")

    schema_runs: list[str] = []

    class ExistingDbCursor:
        rowcount = 0

        def __init__(self):
            self._next = None

        def execute(self, sql, params=None):
            if "CREATE TABLE IF NOT EXISTS" in sql:
                schema_runs.append(sql)
            elif "SELECT value FROM app_metadata" in sql:
                self._next = ("Trattoria Bella|tables.csv",)
            elif "SELECT COUNT(*) FROM tables" in sql:
                self._next = (50,)

        def fetchone(self):
            return self._next

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class ExistingDbConn:
        def cursor(self):
            return ExistingDbCursor()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: ExistingDbConn())
    assert db_module.init_schema_and_seed() == {"tables_inserted": 0, "reservations_inserted": 0}
    assert db_module.init_schema_and_seed() == {"tables_inserted": 0, "reservations_inserted": 0}
    assert len(schema_runs) == 2
