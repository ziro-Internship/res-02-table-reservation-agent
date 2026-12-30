"""Durable PostgreSQL LangGraph checkpointer backed by psycopg."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)

from app.db import get_connection


class PostgresCheckpointSaver(BaseCheckpointSaver[str]):
    """Persist LangGraph checkpoints and pending writes in PostgreSQL."""

    def _loads_metadata(
        self,
        metadata_type: str | None,
        raw_metadata: bytes | bytearray | memoryview,
    ) -> CheckpointMetadata:
        raw_bytes = bytes(raw_metadata)
        if isinstance(metadata_type, str) and metadata_type.strip():
            return self.serde.loads_typed((metadata_type.strip(), raw_bytes))

        # Legacy rows created before metadata_type existed:
        # JSON objects start with '{' (0x7b); msgpack maps start with 0x80..0x8f / 0xde / 0xdf.
        # Avoid silent cross-format fallback so corrupted payloads raise cleanly.
        if raw_bytes.lstrip().startswith(b"{"):
            return self.serde.loads_typed(("json", raw_bytes))
        return self.serde.loads_typed(("msgpack", raw_bytes))

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        with get_connection() as conn:
            with conn.cursor() as cur:
                if checkpoint_id:
                    cur.execute(
                        """
                        SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                               type, checkpoint, metadata_type, metadata
                        FROM langgraph_checkpoints
                        WHERE thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s
                        """,
                        (thread_id, checkpoint_ns, checkpoint_id),
                    )
                else:
                    cur.execute(
                        """
                        SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                               type, checkpoint, metadata_type, metadata
                        FROM langgraph_checkpoints
                        WHERE thread_id = %s AND checkpoint_ns = %s
                        ORDER BY checkpoint_id DESC
                        LIMIT 1
                        """,
                        (thread_id, checkpoint_ns),
                    )
                row = cur.fetchone()
                if row is None:
                    return None

                (
                    r_thread,
                    r_ns,
                    r_id,
                    r_parent_id,
                    r_type,
                    r_checkpoint,
                    r_metadata_type,
                    r_metadata,
                ) = row

                cur.execute(
                    """
                    SELECT task_id, channel, type, value
                    FROM langgraph_writes
                    WHERE thread_id = %s AND checkpoint_ns = %s AND checkpoint_id = %s
                    ORDER BY task_id, idx ASC
                    """,
                    (r_thread, r_ns, r_id),
                )
                write_rows = cur.fetchall()

        checkpoint = self.serde.loads_typed((r_type, bytes(r_checkpoint)))
        metadata = self._loads_metadata(r_metadata_type, r_metadata)
        pending_writes = [
            (task_id, channel, self.serde.loads_typed((w_type, bytes(w_val))))
            for task_id, channel, w_type, w_val in write_rows
        ]
        parent_config: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": r_thread,
                    "checkpoint_ns": r_ns,
                    "checkpoint_id": r_parent_id,
                }
            }
            if r_parent_id
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": r_thread,
                    "checkpoint_ns": r_ns,
                    "checkpoint_id": r_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_config,
            pending_writes=pending_writes,
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        clauses: list[str] = []
        params: list[Any] = []
        if config is not None:
            clauses.append("thread_id = %s")
            params.append(str(config["configurable"]["thread_id"]))
            if "checkpoint_ns" in config["configurable"]:
                clauses.append("checkpoint_ns = %s")
                params.append(str(config["configurable"]["checkpoint_ns"]))
        if before is not None and (before_id := get_checkpoint_id(before)):
            clauses.append("checkpoint_id < %s")
            params.append(before_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_sql = f"LIMIT {int(limit)}" if limit is not None else ""

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                           type, checkpoint, metadata_type, metadata
                    FROM langgraph_checkpoints
                    {where_sql}
                    ORDER BY checkpoint_id DESC
                    {limit_sql}
                    """,
                    tuple(params),
                )
                rows = cur.fetchall()

        for (
            r_thread,
            r_ns,
            r_id,
            r_parent_id,
            r_type,
            r_checkpoint,
            r_metadata_type,
            r_metadata,
        ) in rows:
            metadata = self._loads_metadata(r_metadata_type, r_metadata)
            if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                continue
            checkpoint = self.serde.loads_typed((r_type, bytes(r_checkpoint)))
            parent_config: RunnableConfig | None = (
                {
                    "configurable": {
                        "thread_id": r_thread,
                        "checkpoint_ns": r_ns,
                        "checkpoint_id": r_parent_id,
                    }
                }
                if r_parent_id
                else None
            )
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": r_thread,
                        "checkpoint_ns": r_ns,
                        "checkpoint_id": r_id,
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
                parent_config=parent_config,
                pending_writes=[],
            )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(checkpoint["id"])
        parent_id = config["configurable"].get("checkpoint_id")

        c_type, c_bytes = self.serde.dumps_typed(checkpoint)
        m_type, m_bytes = self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))

        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO langgraph_checkpoints (
                        thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                        type, checkpoint, metadata_type, metadata
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id)
                    DO UPDATE SET
                        type = EXCLUDED.type,
                        checkpoint = EXCLUDED.checkpoint,
                        metadata_type = EXCLUDED.metadata_type,
                        metadata = EXCLUDED.metadata
                    """,
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint_id,
                        parent_id,
                        c_type,
                        c_bytes,
                        m_type,
                        m_bytes,
                    ),
                )
            conn.commit()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(config["configurable"]["checkpoint_id"])

        with get_connection() as conn:
            with conn.cursor() as cur:
                for idx, (channel, value) in enumerate(writes):
                    write_idx = WRITES_IDX_MAP.get(channel, idx)
                    w_type, w_bytes = self.serde.dumps_typed(value)
                    cur.execute(
                        """
                        INSERT INTO langgraph_writes (
                            thread_id, checkpoint_ns, checkpoint_id, task_id,
                            idx, channel, type, value
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                        DO UPDATE SET
                            channel = EXCLUDED.channel,
                            type = EXCLUDED.type,
                            value = EXCLUDED.value
                        """,
                        (
                            thread_id,
                            checkpoint_ns,
                            checkpoint_id,
                            task_id,
                            write_idx,
                            channel,
                            w_type,
                            w_bytes,
                        ),
                    )
            conn.commit()

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(
            self.put, config, checkpoint, metadata, new_versions
        )

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)
