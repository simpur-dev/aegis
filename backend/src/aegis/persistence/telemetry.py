"""遥测写入回执、持久化历史和内存尾部的合并查询。"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aegis.domain.messages import TelemetryReading
from aegis.domain.provenance import FIELD_OBSERVATION_SOURCES
from aegis.persistence import rows
from aegis.persistence.write_buffer import WriteReceipt
from aegis.storage.store import TelemetryPort

if TYPE_CHECKING:
    from aegis.persistence.postgres import PostgresStore

KIND_TELEMETRY = "telemetry"


class TelemetryFacade:
    """读侧转发内存模型，写侧同时投递缓冲：调用方看不出差别。"""

    def __init__(self, store: PostgresStore, inner: TelemetryPort) -> None:
        self._store = store
        self._inner = inner

    async def add(self, readings: Iterable[TelemetryReading]) -> int:
        items = list(readings)
        self._store.enqueue_mapped(KIND_TELEMETRY, items, rows.telemetry_params)
        return await self._inner.add(items)

    async def add_with_receipt(self, readings: list[TelemetryReading], receipt: WriteReceipt) -> int:
        self._store.enqueue_mapped(KIND_TELEMETRY, readings, rows.telemetry_params, receipt=receipt)
        return await self._inner.add(readings)

    def query(
        self,
        *,
        station_id: str | None = None,
        metric: str | None = None,
        region_code: str | None = None,
        since: datetime | str | None = None,
        until: datetime | str | None = None,
        limit: int = 500,
        field_only: bool = False,
    ) -> list[TelemetryReading]:
        return self._inner.query(
            station_id=station_id,
            metric=metric,
            region_code=region_code,
            since=since,
            until=until,
            limit=limit,
            field_only=field_only,
        )

    async def history(
        self,
        *,
        station_id: str | None,
        metric: str | None,
        region_code: str | None,
        since: datetime | None,
        until: datetime | None,
        limit: int,
        field_only: bool,
    ) -> list[TelemetryReading]:
        """Merge durable history with the unflushed tail on the database natural key."""
        args: list[Any] = [limit]
        filters = []
        for expr, value in (
            ("station_id =", station_id),
            ("metric =", metric),
            ("region_code =", region_code),
            ("observed_at >=", since),
            ("observed_at <=", until),
        ):
            if value is not None:
                args.append(value)
                filters.append(f"{expr} ${len(args)}")
        if field_only:
            args.append(list(FIELD_OBSERVATION_SOURCES))
            filters.append(f"source <> 'simulator' AND source = ANY(${len(args)}::text[])")
        where = " AND ".join(filters) or "TRUE"
        async with self._store.acquire() as conn:
            durable = await conn.fetch(
                f"SELECT * FROM telemetry_readings WHERE {where} ORDER BY observed_at DESC, ingested_at DESC, id DESC LIMIT $1", *args
            )
        tail = self.query(
            station_id=station_id, metric=metric, region_code=region_code, since=since, until=until, limit=limit, field_only=field_only
        )
        merged: dict[tuple[str, str, datetime], TelemetryReading] = {}
        for reading in [*(rows.telemetry_from_row(row) for row in reversed(durable)), *tail]:
            key = (reading.station_id, reading.metric, rows.to_moment(reading.observed_at))
            previous = merged.get(key)
            if previous is None or rows.to_moment(reading.ingested_at) > rows.to_moment(previous.ingested_at):
                merged[key] = reading
        return sorted(merged.values(), key=lambda item: (rows.to_moment(item.observed_at), rows.to_moment(item.ingested_at)))[-limit:]

    def overview_readings(
        self,
        *,
        region_code: str | None,
        station_id: str | None,
        metric: str | None,
        limit: int,
        field_only: bool = False,
    ) -> tuple[list[TelemetryReading], list[str]]:
        return self._inner.overview_readings(
            region_code=region_code,
            station_id=station_id,
            metric=metric,
            limit=limit,
            field_only=field_only,
        )

    @property
    def size(self) -> int:
        return self._inner.size
