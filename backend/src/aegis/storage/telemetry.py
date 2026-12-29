"""遥测内存读模型，维护区域窗口和观测时间索引。"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime

from aegis.domain.messages import TelemetryReading, parse_iso
from aegis.domain.provenance import is_field_observation_source
from aegis.storage.bounded import BoundedCollection


def to_utc_moment(moment: datetime | str | None) -> datetime | None:
    """查询边界统一成 UTC datetime：字符串边界先 parse；naive 当 UTC（旧口径），非 UTC 偏移归一。"""
    if moment is None:
        return None
    parsed = parse_iso(moment) if isinstance(moment, str) else moment
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


class TelemetryStore:
    def __init__(self, maxlen: int = 50_000) -> None:
        # 按 region_code 分桶：窗口查询（`AssessEvidenceBuilder._collect`）总是带 region，
        # 全表扫 5 万条换成只扫该区那一段。桶内保持全局追加顺序，`rows[-limit:]` 语义不变。
        # 淘汰同步靠 `on_evict`：deque(maxlen) 挤条目是静默的，桶不跟着弹就会无界增长。
        self._by_region: dict[str, deque[TelemetryReading]] = {}
        self._collection: BoundedCollection[TelemetryReading] = BoundedCollection(maxlen, on_evict=self._evict, on_add=self._index_add)
        self._moment_cache: dict[str, datetime] = {}
        # Monotone queues retain the next-best sample when a late report outlives
        # the latest reading. Their combined size never exceeds the read window.
        self._latest: dict[tuple[str, str, str, bool], deque[tuple[datetime, datetime, int, TelemetryReading]]] = {}
        self._serial = 0
        self._evictions = 0
        # 站点存在性台账：station_id -> region_code（首次见到该站读数时登记）。
        # 读数被有界淘汰时这条登记**不撤回**——"这个站报过数"是发生过的事实，不该随窗口滑动消失。
        self._stations: dict[str, str] = {}

    def _evict(self, reading: TelemetryReading) -> None:
        """读数被挤出上限时，从它所属的 region 桶里同步移除（deque 最左端）。"""
        self._evictions += 1
        scope = self._scope(reading)
        latest = self._latest.get(scope)
        if latest and latest[0][2] == self._evictions:
            latest.popleft()
            if not latest:
                del self._latest[scope]
        key = reading.region_code or ""
        bucket = self._by_region.get(key)
        if bucket is None:
            return
        if bucket and bucket[0] is reading:
            bucket.popleft()
        else:  # pragma: no cover - 桶序与全局序不一致时才走到；按身份兜底删一次
            from contextlib import suppress

            with suppress(ValueError):
                bucket.remove(reading)
        if not bucket:
            self._by_region.pop(key, None)

    async def add(self, readings: Iterable[TelemetryReading]) -> int:
        # 站点表与 region 桶都经 on_add 在集合锁内登记（BoundedCollection._append_locked），
        # 保证"桶序 = 全局序"——并发 add 也不再分叉。
        return await self._collection.add_many(readings)

    @staticmethod
    def _scope(reading: TelemetryReading) -> tuple[str, str, str, bool]:
        return reading.region_code, reading.station_id, reading.metric, is_field_observation_source(reading.source)

    def _index_add(self, reading: TelemetryReading) -> None:
        self._serial += 1
        observed = self._moment_of(reading.observed_at)
        if observed != self._UNPARSEABLE and (reading.quality_flag == "missing" or math.isfinite(reading.value)):
            sample = (observed, self._moment_of(reading.ingested_at), self._serial, reading)
            latest = self._latest.setdefault(self._scope(reading), deque())
            while latest and latest[-1][:3] <= sample[:3]:
                latest.pop()
            latest.append(sample)
        if reading.station_id:
            self._stations.setdefault(reading.station_id, reading.region_code or "")
        self._by_region.setdefault(reading.region_code or "", deque()).append(reading)

    def observed_stations(self, station_id: str | None = None) -> list[tuple[str, str]]:
        """报过数的站点，按 station_id 升序：这是"清单"的唯一稳定顺序口径。"""
        if station_id is not None:
            region_code = self._stations.get(station_id)
            return [(station_id, region_code)] if region_code is not None else []
        return sorted(self._stations.items())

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
        if limit <= 0:
            raise ValueError("limit 必须为正")
        since_moment = to_utc_moment(since)
        until_moment = to_utc_moment(until)
        # 带 region 的查询走 region 桶（窗口查询总是带 region）；不带才退到全量快照。
        candidates = self._by_region.get(region_code, ()) if region_code else self._collection.snapshot()
        rows = []
        for reading in candidates:
            if field_only and not is_field_observation_source(reading.source):
                continue
            if station_id and reading.station_id != station_id:
                continue
            if metric and reading.metric != metric:
                continue
            if region_code and reading.region_code != region_code:
                continue
            # 时间窗用 datetime 比较，不用字符串：字符串序会把 +08:00 偏移当成钟表序、
            # 把毫秒/微秒混精度比错（"...500Z" > "...500000Z"），等时刻边界整批判反。
            moment = self._moment_of(reading.observed_at)
            if since_moment is not None and moment < since_moment:
                continue
            if until_moment is not None and moment > until_moment:
                continue
            rows.append(reading)
        # Stable ordering keeps the last received revision on exact ties.
        rows.sort(key=lambda r: (self._moment_of(r.observed_at), self._moment_of(r.ingested_at)))
        return rows[-limit:]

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
        return self.query(
            station_id=station_id, metric=metric, region_code=region_code, since=since, until=until, limit=limit, field_only=field_only
        )

    def overview_readings(
        self,
        *,
        region_code: str | None,
        station_id: str | None,
        metric: str | None,
        limit: int,
        field_only: bool = False,
    ) -> tuple[list[TelemetryReading], list[str]]:
        """Select from per-stream heads, not the entire retained telemetry window."""
        latest: dict[tuple[str, str], tuple[datetime, datetime, int, TelemetryReading]] = {}
        metrics: set[str] = set()
        for (region, station, kind, is_field), samples in self._latest.items():
            if (station_id and station_id != station) or (region_code and region_code != region) or (field_only and not is_field):
                continue
            metrics.add(kind)
            if metric and kind != metric:
                continue
            previous = latest.get((kind, station))
            if previous is None or previous[:3] < samples[0][:3]:
                latest[kind, station] = samples[0]
        if metric is None and latest:
            metric = "rain_10min" if "rain_10min" in metrics else max(latest.values(), key=lambda item: item[:3])[3].metric
        ranked = sorted((v for (kind, _), v in latest.items() if kind == metric), key=lambda v: v[3].station_id)
        ranked.sort(key=lambda v: v[:2], reverse=True)
        return [sample[3] for sample in ranked[:limit]], sorted(metrics)

    _UNPARSEABLE = datetime.min.replace(tzinfo=UTC)

    def _moment_of(self, observed_at: str) -> datetime:
        """observed_at → UTC datetime（带缓存：同一时间戳在整表里反复出现）。

        解析失败的行映射到 datetime.min：**跳行比较**（任何 since/until 窗口都把它排掉），
        而不是抛 ValueError 瘫痪整库查询——旧实现只做字符串比较不抛，assess_input 也把
        "坏时间戳视为可能发生"。坏行仍保留在库与清单里，只是不进任何时间窗。
        """
        cached = self._moment_cache.get(observed_at)
        if cached is None:
            try:
                moment = parse_iso(observed_at)
            except (ValueError, TypeError):
                moment = self._UNPARSEABLE
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            moment = moment.astimezone(UTC)
            # 缓存随库有界：distinct 时间戳 ≤ 库上限，超限整体清一次（脏一点但不会涨）。
            if len(self._moment_cache) >= 100_000:
                self._moment_cache.clear()
            self._moment_cache[observed_at] = moment
            return moment
        return cached

    @property
    def size(self) -> int:
        return len(self._collection)
