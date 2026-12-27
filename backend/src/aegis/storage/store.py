"""运行态存储：遥测 / 预警 / 任务单元 / 链路结果 的有界内存存储 + 本层的存储面。

内存实现（`PlatformStore`）与持久实现（`aegis.persistence.PostgresStore`）都满足这里声明的
`StoreProtocol`：调用方只依赖面，换后端不改调用方。内存实现保留为**读视图**——
热路径读要零跳数，落库交给持久层的有界写缓冲异步补写。
"""

from __future__ import annotations

import asyncio
import heapq
import math
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

from aegis.domain.alert import ACTIONABLE_STATUSES, OPEN_STATUSES
from aegis.domain.chain import ChainResult
from aegis.domain.messages import StandardizedTaskUnit, TelemetryReading, WarningRecord, parse_iso
from aegis.domain.operator import Operator
from aegis.domain.overview_source import OVERVIEW_SOURCES, OverviewSource, UrgentInbox, WaitingRef, chain_source
from aegis.domain.provenance import is_field_observation_source
from aegis.domain.site import SiteProfile
from aegis.domain.task import ACKABLE_STATUSES, CLAIMABLE_STATUSES, OPEN_TASK_STATUSES
from aegis.storage.site_profiles import SiteProfileStore

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class WarningFilter:
    region_code: str | None = None
    hazard_type: str | None = None
    risk_level: int | None = None
    channel: str | None = None
    search: str = ""
    released: bool | None = None
    status: str | None = None


class BoundedCollection(Generic[T]):
    """线程安全（单事件循环 + Lock）的有界追加集合，读侧返回快照避免迭代期变更。

    `on_evict`：条目被挤出上限时回调（参数是被挤掉的那一条）。
    存在的理由：`deque(maxlen=)` 挤条目是**静默**的——调用方若同时维护一份
    旁路索引（如 `TaskStore._index`），索引就永远等不到"我这条被淘汰了"的通知，
    于是索引无界增长（实测 put 5000 条、上限 1000 → 索引留 5000 条）。
    淘汰通知放在这里，是因为**只有这一处知道上限是多少**。
    """

    def __init__(
        self,
        maxlen: int = 10_000,
        *,
        on_evict: Callable[[T], None] | None = None,
        on_add: Callable[[T], None] | None = None,
    ) -> None:
        if maxlen <= 0:
            raise ValueError("maxlen 必须为正")
        self._items: deque[T] = deque(maxlen=maxlen)
        self._lock = asyncio.Lock()
        self._on_evict = on_evict
        # on_add 在锁内逐条触发：旁路索引（region 桶等）要求数组序 == 集合序。
        # 此前 TelemetryStore.add 在拿锁**之前**建桶，两个并发 add 的桶序会与集合序分叉，
        # 淘汰快路径（`bucket[0] is reading`）失配退化成 O(桶) 的等值扫描。
        self._on_add = on_add

    def _append_locked(self, item: T) -> None:
        """在锁内追加一条；满了先通知"即将被挤掉的那条"。"""
        if self._on_evict is not None and len(self._items) == (self._items.maxlen or 0):
            # deque(maxlen) 追加时会静默丢掉最左端 —— 通知必须在 append 之前发。
            self._on_evict(self._items[0])
        self._items.append(item)
        if self._on_add is not None:
            self._on_add(item)

    async def add(self, item: T) -> None:
        async with self._lock:
            self._append_locked(item)

    async def add_many(self, items: Iterable[T]) -> int:
        async with self._lock:
            count = 0
            for item in items:
                self._append_locked(item)
                count += 1
            return count

    def snapshot(self) -> list[T]:
        return list(self._items)

    def latest(self, count: int = 10) -> list[T]:
        if count <= 0:
            raise ValueError("count 必须为正")
        return list(self._items)[-count:]

    def __len__(self) -> int:
        return len(self._items)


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
        since_moment = _to_utc_moment(since)
        until_moment = _to_utc_moment(until)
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


class WarningStore:
    """预警读视图。同 ID 覆盖而不是追加：发布/撤回/改级都写同一 `warning_id`，
    追加会让列表里出现两条同 ID 记录（`revoke` 之后前端会看到"已撤回"和"已发布"并存）。
    """

    def __init__(self, maxlen: int = 5_000) -> None:
        self._maxlen = max(1, int(maxlen))
        # 顺序队列**不设 maxlen**：有界 deque 满了会静默丢最左端，索引就跟着对不上
        # （`get()` 能捞回已被 `list()` 淘汰的记录，且索引无界增长）。改为显式淘汰。
        self._order: deque[str] = deque()
        self._index: dict[str, WarningRecord] = {}

    async def put(self, record: WarningRecord) -> None:
        if record.warning_id in self._index:
            self._index[record.warning_id] = record
            return
        self._index[record.warning_id] = record
        self._order.append(record.warning_id)
        self._evict()

    def _evict(self) -> None:
        """索引与顺序队列同步淘汰：只留最近 `_maxlen` 条。

        此前 `_index` 从不淘汰：实测 put 2 万条（上限 5000）后索引里还留着 2 万条
        `WarningRecord`，内存只增不减；且 `get()` 与 `list()` 对"哪些预警还在"给出
        两种答案（`list()` 走顺序队列、`get()` 走索引）。
        """
        while len(self._order) > self._maxlen:
            oldest = self._order.popleft()
            self._index.pop(oldest, None)

    def get(self, warning_id: str) -> WarningRecord | None:
        return self._index.get(warning_id)

    def list(
        self,
        *,
        limit: int = 50,
        region_code: str | None = None,
        released: bool | None = None,
        status: str | None = None,
    ) -> list[WarningRecord]:
        """`status` 读 `WarningRecord.status`（与落库派生列同源）；`released` 只看 `released_at`。

        撤销不改写 `released_at`，所以"已发布"与"已撤销"可以同时成立：两个参数各有用途，
        不能用其中一个代替另一个。
        """
        rows = [self._index[wid] for wid in self._order if wid in self._index]
        if region_code:
            rows = [r for r in rows if region_code in r.region_codes]
        if released is not None:
            rows = [r for r in rows if bool(r.released_at) is released]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        return rows[-limit:]

    @property
    def size(self) -> int:
        return len(self._order)


class TaskStore:
    def __init__(self, maxlen: int = 20_000) -> None:
        self._index: dict[str, StandardizedTaskUnit] = {}
        self._collection: BoundedCollection[StandardizedTaskUnit] = BoundedCollection(maxlen, on_evict=self._drop_from_index)

    def _drop_from_index(self, unit: StandardizedTaskUnit) -> None:
        """集合挤掉一条时，索引同步去掉。

        索引与集合必须同步收缩：只让集合有界，索引仍会无界增长
        （实测 put 5000 条、上限 1000 → 索引留 5000 条 `StandardizedTaskUnit`）。

        只在"被挤掉的就是索引当前指向的那一条"时才删：同一个 id 被写过多遍时，
        索引指向**最新**那一份，而 FIFO 淘汰先走最旧那份——
        删早了会让索引指向一份已经被挤掉的记录。
        """
        if self._index.get(unit.task_unit_id) is unit:
            self._index.pop(unit.task_unit_id, None)

    async def put_many(self, units: Iterable[StandardizedTaskUnit]) -> int:
        items = list(units)
        for unit in items:
            self._index[unit.task_unit_id] = unit
        return await self._collection.add_many(items)

    def get(self, task_unit_id: str) -> StandardizedTaskUnit | None:
        return self._index.get(task_unit_id)

    def by_event(self, event_id: str) -> list[StandardizedTaskUnit]:
        return [u for u in self._collection.snapshot() if u.event_id == event_id]

    def list(self, *, limit: int = 50, region_code: str | None = None) -> list[StandardizedTaskUnit]:
        """按最近写入顺序列出任务单元。

        只支持 STU 自身有的字段：STU v1 契约里没有 `status`/`assignee`（处置状态在
        `handling_tasks`），所以这里不造这两个参数——要按它们过滤是 `task.list` 动作的事。
        """
        rows = self._collection.snapshot()
        if region_code:
            rows = [u for u in rows if u.region_code == region_code]
        return rows[-limit:]

    @property
    def size(self) -> int:
        return len(self._collection)


def station_ledger_row(
    station_id: str,
    region_code: str = "",
    *,
    name_zh: str = "",
    hazard_focus: Sequence[str] = (),
    elevation_m: float | None = None,
    lon: float | None = None,
    lat: float | None = None,
    geom: str | None = None,
) -> dict[str, object]:
    """站点清单的统一行形状。

    两个后端（内存视图与 PostgreSQL 维表）必须逐键一致：字段缺失就写 None/空表，
    少一列和多一列都会让前端把"没有坐标"和"这一行不存在"混成同一件事。
    """
    return {
        "station_id": station_id,
        "name_zh": name_zh,
        "region_code": region_code,
        "hazard_focus": list(hazard_focus),
        "elevation_m": elevation_m,
        "lon": lon,
        "lat": lat,
        "geom": geom,
    }


class ControlActionStore:
    """动作执行记录的内存实现。

    与 `persistence/control_actions.py` 同一套状态机与不变量，只是持久介质不同：
    生产用 SQL（跨重启），内存形态用于开发与测试。**它不提供跨重启存活**——
    这一点在能力面里如实说（`control_actions_persistent: false`），不假装。
    """

    def __init__(self, maxlen: int = 2_000, *, audit_maxlen: int = 10_000) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        # 顺序队列不设 maxlen：有界 deque 满员会静默丢最左端，那行还活在 _rows 里却
        # 永远不在队列上（list 看不见、get 仍能捞到、escalate_due 仍会迭代到）——孤儿行。
        # 与 WarningStore 同法：显式淘汰。
        self._order: deque[str] = deque()
        self._maxlen = max(1, int(maxlen))
        self._idempotency: dict[str, str] = {}
        # 审计流水与动作记录分开有界：审计一行比动作一行小，但写入频次更高（每次写动作两行）。
        self._audit: deque[dict[str, Any]] = deque(maxlen=audit_maxlen)
        # 审计行的自增序号与时间戳：SQL 侧由 bigserial 与 DEFAULT now() 给，
        # 内存侧必须自己补——没有它们，读面（§14.3）连"最近在前"都排不出来。
        self._next_audit_id = 1

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _iso(value: datetime | None) -> str | None:
        return None if value is None else value.isoformat()

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "expires_at": self._iso(row["expires_at"]),
            "created_at": self._iso(row["created_at"]),
            "updated_at": self._iso(row["updated_at"]),
        }

    async def create_action(
        self,
        *,
        action_id: str,
        operator_id: str,
        action: str,
        space_id: str | None,
        utterance: str,
        resolved_args: dict[str, Any],
        impact_scope: dict[str, Any],
        expires_in_seconds: int,
        idempotency_key: str | None,
        review_required: int = 0,
        audit: AuditRecord | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if idempotency_key and (existing_id := self._idempotency.get(idempotency_key)):
            existing = self._rows.get(existing_id)
            if existing is not None:
                return self._public(existing), True
        now = self._now()
        row: dict[str, Any] = {
            "action_id": action_id,
            "operator_id": operator_id,
            "action": action,
            "space_id": space_id,
            "utterance": utterance[:500],
            "resolved_args": dict(resolved_args),
            "status": "proposed",
            "idempotency_key": idempotency_key,
            "impact_scope": dict(impact_scope),
            "result": None,
            "error": None,
            "expires_at": now + timedelta(seconds=int(expires_in_seconds)),
            "created_at": now,
            "updated_at": now,
            "review_required": int(review_required),
            "reviewers": [],
        }
        self._rows[action_id] = row
        self._order.append(action_id)
        while len(self._rows) > self._maxlen:
            oldest = self._order.popleft()
            dropped = self._rows.pop(oldest, None)
            if dropped is not None and dropped["idempotency_key"]:
                self._idempotency.pop(dropped["idempotency_key"], None)
        if idempotency_key:
            self._idempotency[idempotency_key] = action_id
        # 只有"新建成功"才补审计行：幂等重放路径在上面已提前返回，不会走到这里。
        if audit is not None:
            self._audit.append(audit.as_row())
        return self._public(row), False

    async def confirm_action(self, action_id: str) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        if row is None or row["status"] != "proposed":
            return None
        if row["expires_at"] is not None and row["expires_at"] < self._now():
            return None
        # 与 SQL 侧同一道闸：复核票不够时不让本人一次确认绕过双人复核。
        if len(row["reviewers"]) < int(row["review_required"]):
            return None
        row["status"] = "executing"
        row["updated_at"] = self._now()
        return self._public(row)

    async def review_action(self, action_id: str, reviewer: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
        """内存形态的双人复核：与 `persistence/control_actions.py::review_action` 同一套不变量。

        纯 asyncio 单线程下没有真并发，但"两票不同人 + 第二票才迁移"的语义必须逐条对齐，
        否则开发与生产会表现出两套确认规则。
        """
        row = self._rows.get(action_id)
        if row is None or row["status"] != "proposed" or int(row["review_required"]) < 1:
            return None
        if row["expires_at"] is not None and row["expires_at"] < self._now():
            return None
        operator_id = str(reviewer["operator_id"])
        if any(str(vote.get("operator_id")) == operator_id for vote in row["reviewers"]):
            return None
        row["reviewers"] = [*row["reviewers"], dict(reviewer)]
        ready = len(row["reviewers"]) >= int(row["review_required"])
        row["status"] = "executing" if ready else "proposed"
        row["updated_at"] = self._now()
        return self._public(row), ready

    async def mark_action_executed(
        self, action_id: str, result: dict[str, Any], *, audit: AuditRecord | None = None
    ) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        if row is None or row["status"] != "executing":
            return None
        row["status"] = "executed"
        row["result"] = dict(result)
        row["error"] = None
        row["updated_at"] = self._now()
        if audit is not None:
            self._audit.append(audit.as_row())
        return self._public(row)

    async def mark_action_failed(self, action_id: str, error: dict[str, Any], *, audit: AuditRecord | None = None) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        if row is None or row["status"] != "executing":
            return None
        row["status"] = "failed"
        row["error"] = dict(error)
        row["updated_at"] = self._now()
        if audit is not None:
            self._audit.append(audit.as_row())
        return self._public(row)

    async def revoke_action(self, action_id: str) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        if row is None or row["status"] not in {"proposed", "executed"}:
            return None
        if self._now() - row["updated_at"] > timedelta(seconds=60):
            return None
        row["status"] = "revoked"
        row["updated_at"] = self._now()
        return self._public(row)

    async def get_action(self, action_id: str) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        return None if row is None else self._public(row)

    async def cancel_proposal(self, action_id: str, *, audit: AuditRecord) -> dict[str, Any] | None:
        row = self._rows.get(action_id)
        now = self._now()
        if row is None or row["status"] != "proposed" or (row["expires_at"] is not None and row["expires_at"] <= now):
            return None
        row["status"] = "revoked"
        row["updated_at"] = now
        self._audit.append(audit.as_row())
        return self._public(row)

    async def list_actions(self, *, operator_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 200))
        rows = [self._rows[aid] for aid in self._order if aid in self._rows]
        if operator_id:
            rows = [row for row in rows if row["operator_id"] == operator_id]
        if status:
            rows = [row for row in rows if row["status"] == status]
        return [self._public(row) for row in reversed(rows[-capped:])]

    async def expire_actions(self) -> int:
        now = self._now()
        expired = 0
        for row in self._rows.values():
            if row["status"] == "proposed" and row["expires_at"] is not None and row["expires_at"] < now:
                row["status"] = "expired"
                row["updated_at"] = now
                expired += 1
        return expired

    async def recover_stuck_actions(self) -> int:
        now = self._now()
        recovered = 0
        for row in self._rows.values():
            if row["status"] == "executing" and now - row["updated_at"] > timedelta(seconds=600):
                row["status"] = "failed"
                row["error"] = {"code": "process_restart", "message": "执行中进程重启，结果未知"}
                row["updated_at"] = now
                recovered += 1
        return recovered

    async def record_audit(self, audit: AuditRecord) -> None:
        """独立审计行（不伴随状态迁移）：越权被拒、直接执行写动作的 intent/result 都走这里。

        `id` 与 `ts` 在这里补上——SQL 侧由 bigserial 与 `DEFAULT now()` 给，
        内存侧自己补，否则读面（§14.3）排不出"最近在前"。
        """
        row = audit.as_row()
        row["id"] = self._next_audit_id
        self._next_audit_id += 1
        row["ts"] = self._now().isoformat()
        self._audit.append(row)

    def audit_snapshot(self) -> list[dict[str, Any]]:
        """测试与对账读审计流水：内存形态没有 SQL 可查，给一个只读出口。"""
        return list(self._audit)


class AlertStore:
    """告警实例的内存实现。

    与 `persistence/alerts.py` 同一套状态机与不变量，只是介质不同：
    - 去重键是 `warning_id`：同一预警重复广播不会长出第二张卡；
    - 接手不改 `ack_by` 之外的任何东西，转派只改 `assigned_to`；
    - 升级只命中未确认、非演练、未被稍后提醒挡住的记录。

    它**不提供跨重启存活**：内存形态用于开发与测试，生产用 SQL 那份，
    能力面里如实标注 `alerts_persistent: false`，不假装。
    """

    def __init__(self, maxlen: int = 2_000) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._by_warning: dict[str, str] = {}
        # 与 WarningStore 同法：显式淘汰（有界 deque 会留孤儿行，见 ControlActionStore）。
        self._order: deque[str] = deque()
        self._maxlen = max(1, int(maxlen))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _iso(value: datetime | None) -> str | None:
        return None if value is None else value.isoformat()

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "ack_at": self._iso(row["ack_at"]),
            "snooze_until": self._iso(row["snooze_until"]),
            "escalated_at": self._iso(row["escalated_at"]),
            "created_at": self._iso(row["created_at"]),
        }

    def _evict(self) -> None:
        while len(self._rows) > self._maxlen:
            oldest = self._order.popleft()
            dropped = self._rows.pop(oldest, None)
            if dropped is not None:
                self._by_warning.pop(dropped["warning_id"], None)

    async def raise_alert(
        self,
        *,
        alert_id: str,
        warning_id: str,
        level: int,
        region_code: str,
        drill: bool,
    ) -> tuple[dict[str, Any], bool]:
        existing_id = self._by_warning.get(warning_id)
        if existing_id is not None and existing_id in self._rows:
            return self._public(self._rows[existing_id]), False
        row: dict[str, Any] = {
            "alert_id": alert_id,
            "warning_id": warning_id,
            "level": int(level),
            "region_code": region_code,
            "status": "raised",
            "ack_by": None,
            "ack_at": None,
            "assigned_to": None,
            "snooze_until": None,
            "escalated_at": None,
            "drill": bool(drill),
            "created_at": self._now(),
        }
        self._rows[alert_id] = row
        self._by_warning[warning_id] = alert_id
        self._order.append(alert_id)
        self._evict()
        return self._public(row), True

    async def get_alert(self, alert_id: str) -> dict[str, Any] | None:
        row = self._rows.get(alert_id)
        return None if row is None else self._public(row)

    def is_drill(self, warning_id: str) -> bool:
        return bool(self._rows.get(self._by_warning.get(warning_id, ""), {}).get("drill"))

    async def list_alerts(
        self,
        *,
        open_only: bool = True,
        status: str | None = None,
        level: int | None = None,
        drill: bool | None = None,
        limit: int = 50,
        after: str | None = None,
        warning_id: str | None = None,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 200))
        rows = [self._rows[aid] for aid in self._order if aid in self._rows]
        if status:
            rows = [row for row in rows if row["status"] == status]
        elif open_only:
            rows = [row for row in rows if row["status"] in OPEN_STATUSES]
        if level is not None:
            rows = [row for row in rows if row["level"] == int(level)]
        if drill is not None:
            rows = [row for row in rows if row["drill"] is bool(drill)]
        if warning_id:
            rows = [row for row in rows if row["warning_id"] == warning_id]

        def cursor(row: dict[str, Any]) -> tuple[int, datetime, str]:
            return -row["level"], row["created_at"], row["alert_id"]

        if after:
            anchor = self._rows.get(after)
            if not anchor:
                return []
            rows = [row for row in rows if cursor(row) < cursor(anchor)]
        rows.sort(key=cursor, reverse=True)
        return [self._public(row) for row in rows[:capped]]

    def open_rows(self) -> list[dict[str, Any]]:
        return [row for row in self._rows.values() if row["status"] in OPEN_STATUSES]

    async def urgent_alert_counts(self, *, as_of: datetime) -> tuple[int, int]:
        count = drills = 0
        for row in self.urgent_rows(as_of):
            count += 1
            drills += int(row["drill"])
        return count, drills

    def urgent_rows(self, as_of: datetime) -> Iterator[dict[str, Any]]:
        for row in self._rows.values():
            if row["level"] <= 2 and row["status"] in ACTIONABLE_STATUSES and (row["snooze_until"] is None or row["snooze_until"] <= as_of):
                yield row

    async def ack_alert(self, alert_id: str, operator_id: str) -> dict[str, Any] | None:
        row = self._rows.get(alert_id)
        if row is None or row["status"] not in ACTIONABLE_STATUSES:
            return None
        now = self._now()
        row["status"] = "acked"
        row["ack_by"] = operator_id
        row["ack_at"] = now
        row["assigned_to"] = row["assigned_to"] or operator_id
        return self._public(row)

    async def transfer_alert(self, alert_id: str, assignee: str) -> dict[str, Any] | None:
        row = self._rows.get(alert_id)
        if row is None or row["status"] not in OPEN_STATUSES:
            return None
        row["assigned_to"] = assignee
        return self._public(row)

    async def snooze_alert(self, alert_id: str, minutes: int) -> dict[str, Any] | None:
        row = self._rows.get(alert_id)
        if row is None or row["status"] not in OPEN_STATUSES:
            return None
        row["snooze_until"] = self._now() + timedelta(minutes=int(minutes))
        return self._public(row)

    async def snooze_by_warning(self, warning_id: str, minutes: int) -> dict[str, Any] | None:
        """按预警静默，与 SQL 版同一不变量：只改 snooze_until，状态不变。"""
        alert_id = self._by_warning.get(warning_id)
        row = self._rows.get(alert_id) if alert_id else None
        if row is None or row["status"] not in OPEN_STATUSES:
            return None
        row["snooze_until"] = self._now() + timedelta(minutes=int(minutes))
        return self._public(row)

    async def escalate_due(self, *, after_minutes: int) -> list[dict[str, Any]]:
        now = self._now()
        cutoff = timedelta(minutes=int(after_minutes))
        escalated: list[dict[str, Any]] = []
        for row in self._rows.values():
            if row["status"] not in {"raised", "delivered"} or row["drill"]:
                continue
            if now - row["created_at"] < cutoff:
                continue
            if row["snooze_until"] is not None and row["snooze_until"] > now:
                continue
            row["status"] = "escalated"
            row["escalated_at"] = now
            escalated.append(self._public(row))
        return escalated


class HandlingTaskStore:
    """处置空间/任务的内存实现：与 `persistence/handling_tasks.py` 同一套不变量。

    `version` 是乐观锁：每次迁移都带 expected_version，命中不上就是"被别人抢先改过"。
    它不提供跨重启存活，能力面用 `collab_persistent: false` 如实标注。
    """

    def __init__(self, maxlen: int = 5_000) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._spaces: dict[str, dict[str, Any]] = {}
        self._space_order: deque[str] = deque(maxlen=maxlen)
        self._by_stu: dict[tuple[str, str], str] = {}
        # 与 WarningStore 同法：显式淘汰（有界 deque 会留孤儿行）。
        self._order: deque[str] = deque()
        self._maxlen = max(1, int(maxlen))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _iso(value: Any) -> str | None:
        return None if value is None else value.isoformat()

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "updated_at": self._iso(row["updated_at"])}

    def _space_public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "created_at": self._iso(row["created_at"]), "closed_at": self._iso(row["closed_at"])}

    async def ensure_space(self, *, space_id: str, warning_id: str) -> dict[str, Any]:
        if space_id not in self._spaces:
            # 内存形态也要有界：空间满了就丢最旧那个，并连带清掉它的任务，
            # 否则"任务有界、空间无界"会让长时间演练悄悄吃内存。
            if self._space_order.maxlen and len(self._spaces) >= self._space_order.maxlen:
                dropped = self._space_order.popleft()
                self._spaces.pop(dropped, None)
                for task_id, row in list(self._rows.items()):
                    if row["space_id"] == dropped:
                        self._rows.pop(task_id, None)
                        self._by_stu.pop((dropped, row["stu_id"]), None)
            self._spaces[space_id] = {
                "space_id": space_id,
                "warning_id": warning_id,
                "status": "open",
                "created_at": self._now(),
                "closed_at": None,
            }
            self._space_order.append(space_id)
        return self._space_public(self._spaces[space_id])

    async def get_space(self, space_id: str) -> dict[str, Any] | None:
        row = self._spaces.get(space_id)
        return None if row is None else self._space_public(row)

    async def list_spaces(self, *, open_only: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        """空间列表带任务计数。

        计数**一次遍历**算完（先按 space_id 归拢，再取各空间的那两格），
        与 SQL 侧的 `GROUP BY` 同形。此前是"每个空间全扫一遍 `_rows`"（N+1），
        而本方法的文档对外声称"内存侧同语义，不做 N+1"——代码与承诺不一致，
        实测 200 空间 × 20000 任务 = 26 ms，且随任务数线性放大。
        """
        rows = [row for row in self._spaces.values() if not open_only or row["status"] == "open"]
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        capped = max(1, min(int(limit), 200))
        # 先算这批空间的任务计数（一次遍历 _rows），再按空间取用
        wanted = {row["space_id"] for row in rows[:capped]}
        total_by_space: dict[str, int] = {}
        open_by_space: dict[str, int] = {}
        for item in self._rows.values():
            space_id = item["space_id"]
            if space_id not in wanted:
                continue
            total_by_space[space_id] = total_by_space.get(space_id, 0) + 1
            if item["status"] != "closed":
                open_by_space[space_id] = open_by_space.get(space_id, 0) + 1
        summaries: list[dict[str, Any]] = []
        for row in rows[:capped]:
            total = total_by_space.get(row["space_id"], 0)
            open_count = open_by_space.get(row["space_id"], 0)
            summaries.append(
                {
                    **self._space_public(row),
                    "tasks_total": total,
                    "tasks_open": open_count,
                    "tasks_closed": total - open_count,
                }
            )
        return summaries

    async def ensure_task(self, *, space_id: str, stu_id: str) -> tuple[dict[str, Any], bool]:
        key = (space_id, stu_id)
        existing = self._by_stu.get(key)
        if existing is not None and existing in self._rows:
            return self._public(self._rows[existing]), False
        row: dict[str, Any] = {
            "task_id": stu_id,
            "space_id": space_id,
            "stu_id": stu_id,
            "assignee": None,
            "status": "pending",
            "version": 1,
            "updated_at": self._now(),
        }
        self._rows[stu_id] = row
        self._by_stu[key] = stu_id
        self._order.append(stu_id)
        while len(self._rows) > self._maxlen:
            dropped = self._rows.pop(self._order.popleft(), None)
            if dropped is not None:
                self._by_stu.pop((dropped["space_id"], dropped["stu_id"]), None)
        return self._public(row), True

    async def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self._rows.get(task_id)
        return None if row is None else self._public(row)

    async def list_tasks(
        self,
        *,
        space_id: str | None = None,
        assignee: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        rows = [self._rows[tid] for tid in self._order if tid in self._rows]
        if space_id:
            rows = [row for row in rows if row["space_id"] == space_id]
        if assignee:
            rows = [row for row in rows if row["assignee"] == assignee]
        if status:
            rows = [row for row in rows if row["status"] == status]
        rows.sort(key=lambda row: row["updated_at"], reverse=True)
        return [self._public(row) for row in rows[: max(1, min(int(limit), 200))]]

    async def _move(
        self,
        task_id: str,
        *,
        expected_version: int,
        allowed: frozenset[str],
        status: str | None = None,
        assignee: str | None = None,
    ) -> dict[str, Any] | None:
        row = self._rows.get(task_id)
        if row is None or row["status"] not in allowed or row["version"] != int(expected_version):
            return None
        row["version"] += 1
        row["updated_at"] = self._now()
        if status is not None:
            row["status"] = status
        if assignee is not None:
            row["assignee"] = assignee
        return self._public(row)

    async def claim_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self._move(
            task_id,
            expected_version=expected_version,
            allowed=CLAIMABLE_STATUSES,
            status="claimed",
            assignee=operator_id,
        )

    async def ack_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self._move(task_id, expected_version=expected_version, allowed=ACKABLE_STATUSES, status="acked")

    async def assign_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await self._move(task_id, expected_version=expected_version, allowed=OPEN_TASK_STATUSES, status="claimed", assignee=assignee)

    async def transfer_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await self._move(task_id, expected_version=expected_version, allowed=OPEN_TASK_STATUSES, assignee=assignee)

    async def close_task(self, task_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self._move(task_id, expected_version=expected_version, allowed=OPEN_TASK_STATUSES, status="closed")


class NotificationStore:
    """站内通知的内存实现：与 `persistence/notifications.py` 同一套字段与已读语义。"""

    def __init__(self, maxlen: int = 2_000) -> None:
        self._rows: dict[int, dict[str, Any]] = {}
        # 与 WarningStore 同法：显式淘汰（有界 deque 会留孤儿行）。
        self._order: deque[int] = deque()
        self._maxlen = max(1, int(maxlen))
        self._next_id = 1

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _iso(value: Any) -> str | None:
        return None if value is None else value.isoformat()

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "created_at": self._iso(row["created_at"]),
            "read_at": self._iso(row["read_at"]),
            "delivered_at": self._iso(row.get("delivered_at")),
        }

    async def insert_notification(
        self, *, recipient: str, message: str, kind: str, sender: str = "", space_id: str | None = None
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "id": self._next_id,
            "recipient": recipient,
            "message": message,
            "kind": kind,
            "sender": sender,
            "space_id": space_id,
            "created_at": self._now(),
            "read_at": None,
            # 投递状态（P4 外部通知，设计 §14.2）：默认"只在站内"。
            "delivery_channel": "in_app",
            "delivery_status": "in_app",
            "delivery_error": None,
            "delivered_at": None,
        }
        self._next_id += 1
        self._rows[row["id"]] = row
        self._order.append(row["id"])
        while len(self._rows) > self._maxlen:
            self._rows.pop(self._order.popleft(), None)
        return self._public(row)

    async def list_notifications(self, *, recipient: str, unread_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        rows = [self._rows[nid] for nid in self._order if nid in self._rows]
        rows = [row for row in rows if row["recipient"] == recipient]
        if unread_only:
            rows = [row for row in rows if row["read_at"] is None]
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return [self._public(row) for row in rows[: max(1, min(int(limit), 200))]]

    async def mark_read(self, notification_id: int, recipient: str) -> dict[str, Any] | None:
        row = self._rows.get(int(notification_id))
        if row is None or row["recipient"] != recipient or row["read_at"] is not None:
            return None
        row["read_at"] = self._now()
        return self._public(row)

    async def set_notification_delivery(self, notification_id: int, *, status: str, error: str | None = None) -> dict[str, Any]:
        """写外部通道的投递结果。站内那一条不因外发失败而回退（设计 §14.2）。"""
        row = self._rows.get(int(notification_id))
        if row is None:
            raise KeyError(f"通知不存在：{notification_id}")
        row["delivery_status"] = status
        row["delivery_error"] = error
        row["delivered_at"] = self._now()
        return self._public(row)


class PlatformStore:
    """平台运行态聚合入口。"""

    def __init__(self, *, telemetry_maxlen: int = 50_000) -> None:
        self.telemetry = TelemetryStore(telemetry_maxlen)
        self.warnings = WarningStore()
        self.tasks = TaskStore()
        self.chains: BoundedCollection[ChainResult] = BoundedCollection(
            2_000, on_add=self._chain_index_add, on_evict=self._chain_index_evict
        )
        # trace_id/event_id → ChainResult 旁路索引：assistant 的 explain 动作此前每次
        # 全量 snapshot + 逐行 as_dict（2000 行 × 一次 dict 构造）。索引挂在集合回调上
        # （与 region 桶同模式），淘汰自动同步。
        self._chain_index: dict[str, ChainResult] = {}
        # 动作执行记录（内存态）：写动作的"待确认 → 执行"在这里落账，重启即失——
        # 能力面用 `control_actions_persistent: false` 如实标注，不假装跨重启。
        self.control_actions = ControlActionStore()
        # 告警实例（内存态）：同一预警只留一条，重启即失——能力面用
        # `alerts_persistent: false` 如实标注，不假装。
        self.alerts = AlertStore()
        self.handling_tasks = HandlingTaskStore()
        self.notifications = NotificationStore()
        # 站点维表（内存态）：与 PostgreSQL 那份同构，由 `scripts/import_stations.py` 显式写入。
        # 内存视图没有持久层，导入只活到进程结束——这一条由导入命令在结果里说清楚。
        self._station_dim: dict[str, dict[str, object]] = {}
        # 区域级站点画像（内存态）：静态孕灾属性，由 `scripts/import_site_profiles.py` 显式写入。
        self.site_profiles = SiteProfileStore()

    def get_chain(self, wanted: str) -> dict[str, Any] | None:
        """按 trace_id/event_id 取链路读视图（O(1) 旁路索引；未命中 None）。"""
        row = self._chain_index.get(wanted)
        return None if row is None else row.as_dict()

    def _chain_index_add(self, result: ChainResult) -> None:
        for key in (result.trace_id, result.event_id):
            if key:
                self._chain_index[key] = result

    def _chain_index_evict(self, result: ChainResult) -> None:
        # 校验身份再删：同 trace_id/event_id 的新行可能已覆盖索引（重执行复用 id），
        # 直接 pop 会把仍存活的新行索引一并删掉（get_chain 误报 None）。
        for key in (result.trace_id, result.event_id):
            if self._chain_index.get(key) is result:
                self._chain_index.pop(key, None)

    async def upsert_station(
        self,
        station_id: str,
        region_code: str,
        lon: float | None,
        lat: float | None,
        *,
        name_zh: str = "",
        hazard_focus: Sequence[str] = (),
        elevation_m: float | None = None,
    ) -> None:
        """登记/更新一个站点。与 PostgresStore 同签名同语义，让同一套台账能导入任一端。

        成对坐标是这里唯一的硬校验：只给一半会被 Postgres 侧拒掉，
        两端都在写入前把关，才不会等到现场导入时才发现一半的行了。
        """
        if not station_id.strip():
            raise ValueError("station_id 不能为空")
        if not region_code.strip():
            raise ValueError("region_code 不能为空")
        if (lon is None) != (lat is None):
            raise ValueError("坐标必须成对给出")
        geom = None if lon is None or lat is None else f"SRID=4326;POINT({lon} {lat})"
        self._station_dim[station_id] = {
            "region_code": region_code,
            "name_zh": name_zh,
            "hazard_focus": list(hazard_focus),
            "elevation_m": elevation_m,
            "lon": lon,
            "lat": lat,
            "geom": geom,
        }

    async def list_stations(
        self, *, region_code: str | None = None, station_id: str | None = None, limit: int = 500
    ) -> list[dict[str, object]]:
        """站点清单（内存视图）：维表行优先，再用"报过数但没登记"的站点补齐。

        维表没有的字段就留 None/空表——绝不拿遥字段拼一个看似完整的站点出来。
        缺坐标的条目由前端归入"未定位"列表，而不是从地图上凭空消失。
        """
        if limit <= 0:
            raise ValueError("limit 必须为正")
        rows: list[dict[str, object]] = []
        seen: set[str] = set()
        if station_id is None:
            dim_rows = sorted(self._station_dim.items())
        else:
            selected = self._station_dim.get(station_id)
            dim_rows = [(station_id, selected)] if selected is not None else []
        for row_id, dim in dim_rows:
            if region_code and dim["region_code"] != region_code:
                continue
            seen.add(row_id)
            fields = {key: value for key, value in dim.items() if key != "region_code"}
            rows.append(station_ledger_row(row_id, str(dim["region_code"]), **fields))  # type: ignore[arg-type]
            if len(rows) == limit:
                return rows
        for row_id, region in self.telemetry.observed_stations(station_id):
            if row_id in seen or (region_code and region != region_code):
                continue
            rows.append(station_ledger_row(row_id, region))
            if len(rows) == limit:
                break
        return rows

    async def upsert_site_profile(self, profile: SiteProfile) -> None:
        self.site_profiles.upsert(profile)

    async def get_site_profile(self, region_code: str) -> SiteProfile | None:
        return self.site_profiles.get(region_code)

    async def list_site_profiles(self, *, region_code: str | None = None, limit: int = 200) -> list[SiteProfile]:
        return self.site_profiles.list(region_code=region_code, limit=limit)

    # ---------- 动作执行记录（可选能力面：SupportsControlActions） ----------

    async def create_action(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return await self.control_actions.create_action(**kwargs)

    async def confirm_action(self, action_id: str) -> dict[str, Any] | None:
        return await self.control_actions.confirm_action(action_id)

    async def review_action(self, action_id: str, reviewer: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
        return await self.control_actions.review_action(action_id, reviewer)

    async def mark_action_executed(self, action_id: str, result: dict[str, Any], **kwargs: Any) -> dict[str, Any] | None:
        return await self.control_actions.mark_action_executed(action_id, result, **kwargs)

    async def mark_action_failed(self, action_id: str, error: dict[str, Any], **kwargs: Any) -> dict[str, Any] | None:
        return await self.control_actions.mark_action_failed(action_id, error, **kwargs)

    async def record_audit(self, audit: AuditRecord) -> None:
        return await self.control_actions.record_audit(audit)

    def audit_snapshot(self) -> list[dict[str, Any]]:
        return self.control_actions.audit_snapshot()

    async def read_audit(
        self,
        *,
        operator_id: str | None = None,
        action: str | None = None,
        phase: str | None = None,
        space_id: str | None = None,
        action_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """审计读面（设计 §14.3）：内存形态也读得到，只是重启即失。

        过滤与排序口径与 SQL 侧一致（最近在前、同值按 id 兜底），免得两套实现给出两种顺序。
        时间过滤用**字符串比较**：`audit_ops.as_row()` 存的时间是 ISO 串，
        同格式的 ISO 串字典序即时间序（同一时区偏移下成立，跨时区不成立——
        而本仓的时间戳统一是 UTC）。
        """
        rows = self.control_actions.audit_snapshot()
        filtered = [
            row
            for row in rows
            if (operator_id is None or row.get("operator_id") == operator_id)
            and (action is None or row.get("action") == action)
            and (phase is None or row.get("phase") == phase)
            and (space_id is None or row.get("space_id") == space_id)
            and (action_id is None or row.get("action_id") == action_id)
            and (since is None or str(row.get("ts") or "") >= str(since))
            and (until is None or str(row.get("ts") or "") <= str(until))
        ]
        filtered.sort(key=lambda row: (str(row.get("ts") or ""), int(row.get("id") or 0)), reverse=True)
        capped = max(1, min(int(limit), 200))
        skip = max(0, int(offset))
        return filtered[skip : skip + capped]

    async def revoke_action(self, action_id: str) -> dict[str, Any] | None:
        return await self.control_actions.revoke_action(action_id)

    async def get_action(self, action_id: str) -> dict[str, Any] | None:
        return await self.control_actions.get_action(action_id)

    async def cancel_proposal(self, action_id: str, *, audit: AuditRecord) -> dict[str, Any] | None:
        return await self.control_actions.cancel_proposal(action_id, audit=audit)

    async def list_actions(self, *, operator_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return await self.control_actions.list_actions(operator_id=operator_id, status=status, limit=limit)

    async def expire_actions(self) -> int:
        return await self.control_actions.expire_actions()

    async def recover_stuck_actions(self) -> int:
        return await self.control_actions.recover_stuck_actions()

    # ---------- 告警实例（可选能力面：SupportsAlerts） ----------

    async def raise_alert(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return await self.alerts.raise_alert(**kwargs)

    async def get_alert(self, alert_id: str) -> dict[str, Any] | None:
        return await self.alerts.get_alert(alert_id)

    def _alert_source(self, drill: bool, warning: WarningRecord | None) -> OverviewSource:
        chain = self._chain_index.get(warning.trace_id) if warning else None
        if not chain or not warning or chain.trace_id != warning.trace_id or chain.event_id != warning.event_id:
            return chain_source(None, drill=drill)
        return self._chain_source(chain, drill=drill)

    @staticmethod
    def _chain_source(chain: ChainResult, *, drill: bool) -> OverviewSource:
        return chain_source(
            {"risk": chain.verdict.as_payload() if chain.verdict else None, "stage_notes": chain.stage_notes},
            drill=drill,
        )

    async def list_alerts(self, **kwargs: Any) -> list[dict[str, Any]]:
        # 与持久化模式的 LEFT JOIN 一致。广播到达时可能还没有预警，查询时再取最新标题。
        rows = await self.alerts.list_alerts(**kwargs)
        for row in rows:
            warning = self.warnings.get(row["warning_id"])
            row["source"] = self._alert_source(row["drill"], warning)
            row["title"] = warning.title_zh if warning else ""
            row["hazard_type"] = warning.hazard_type if warning else ""
        return rows

    async def open_alert_counts(self, *, as_of: datetime) -> dict[str, dict[str, int]]:
        result: dict[str, dict[str, int]] = {"open_counts": {}, "urgent_counts": {}}
        for row in self.alerts.open_rows():
            source = self._alert_source(row["drill"], self.warnings.get(row["warning_id"]))
            counts = result["open_counts"]
            counts[source] = counts.get(source, 0) + 1
            if row["status"] in ACTIONABLE_STATUSES and row["level"] <= 2 and (row["snooze_until"] is None or row["snooze_until"] <= as_of):
                counts = result["urgent_counts"]
                counts[source] = counts.get(source, 0) + 1
        return result

    async def urgent_alert_counts(self, *, as_of: datetime) -> tuple[int, int]:
        return await self.alerts.urgent_alert_counts(as_of=as_of)

    async def urgent_inbox(
        self,
        as_of: datetime,
        *,
        source: OverviewSource | None = None,
        limit: int = 0,
        region_code: str | None = None,
        risk_level: int | None = None,
    ) -> UrgentInbox:
        summary = UrgentInbox()

        # Use the unique alert ID as a tie breaker. Summary calls never build a sorted list.
        latest: list[tuple[datetime, str, dict[str, Any], OverviewSource]] = []
        for row in self.alerts.urgent_rows(as_of):
            if (region_code and row["region_code"] != region_code) or (risk_level and row["level"] != risk_level):
                continue
            scope = self._alert_source(row["drill"], self.warnings.get(row["warning_id"]))
            if source and source != scope:
                continue
            summary.counts[scope] += 1
            if scope == "field":
                summary.field_level = min(summary.field_level or 2, row["level"])
            if limit > 0:
                entry = (row["created_at"], row["alert_id"], row, scope)
                if len(latest) < limit:
                    heapq.heappush(latest, entry)
                else:
                    heapq.heappushpop(latest, entry)
        for _, _, row, scope in sorted(latest, reverse=True):
            warning = self.warnings.get(row["warning_id"])
            summary.items.append(
                {
                    "warning_id": row["warning_id"],
                    "title": warning.title_zh if warning else "",
                    "region_code": row["region_code"],
                    "level": row["level"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "source": scope,
                }
            )
        return summary

    async def waiting_counts(self, refs: Mapping[WaitingRef, int]) -> dict[OverviewSource, int]:
        counts = dict.fromkeys(OVERVIEW_SOURCES, 0)
        chains = await self.overview_chains(list({ref.trace_id for ref in refs if ref.event_id and not ref.replay}))
        for ref, n in refs.items():
            counts[ref.source(chains)] += n
        return counts

    async def overview_chains(self, traces: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        for trace in traces:
            chain = self._chain_index.get(trace)
            if chain and chain.trace_id == trace:
                rows[trace, chain.event_id] = {
                    "source_scope": self._chain_source(chain, drill=False),
                    "drill": bool(chain.warning and self.alerts.is_drill(chain.warning.warning_id)),
                }
        return rows

    async def ack_alert(self, alert_id: str, operator_id: str) -> dict[str, Any] | None:
        return await self.alerts.ack_alert(alert_id, operator_id)

    async def transfer_alert(self, alert_id: str, assignee: str) -> dict[str, Any] | None:
        return await self.alerts.transfer_alert(alert_id, assignee)

    async def snooze_alert(self, alert_id: str, minutes: int) -> dict[str, Any] | None:
        return await self.alerts.snooze_alert(alert_id, minutes)

    async def snooze_by_warning(self, warning_id: str, minutes: int) -> dict[str, Any] | None:
        return await self.alerts.snooze_by_warning(warning_id, minutes)

    async def escalate_due(self, *, after_minutes: int) -> list[dict[str, Any]]:
        return await self.alerts.escalate_due(after_minutes=after_minutes)

    # ---------- 处置任务（可选能力面：SupportsHandlingTasks） ----------

    async def ensure_space(self, *, space_id: str, warning_id: str) -> dict[str, Any]:
        return await self.handling_tasks.ensure_space(space_id=space_id, warning_id=warning_id)

    async def get_space(self, space_id: str) -> dict[str, Any] | None:
        return await self.handling_tasks.get_space(space_id)

    async def list_spaces(self, *, open_only: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        return await self.handling_tasks.list_spaces(open_only=open_only, limit=limit)

    async def ensure_task(self, *, space_id: str, stu_id: str) -> tuple[dict[str, Any], bool]:
        return await self.handling_tasks.ensure_task(space_id=space_id, stu_id=stu_id)

    async def get_task(self, task_id: str) -> dict[str, Any] | None:
        return await self.handling_tasks.get_task(task_id)

    async def list_tasks(
        self, *, space_id: str | None = None, assignee: str | None = None, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        return await self.handling_tasks.list_tasks(space_id=space_id, assignee=assignee, status=status, limit=limit)

    async def claim_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self.handling_tasks.claim_task(task_id, operator_id, expected_version)

    async def ack_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self.handling_tasks.ack_task(task_id, operator_id, expected_version)

    async def assign_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await self.handling_tasks.assign_task(task_id, assignee, expected_version)

    async def transfer_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await self.handling_tasks.transfer_task(task_id, assignee, expected_version)

    async def close_task(self, task_id: str, expected_version: int) -> dict[str, Any] | None:
        return await self.handling_tasks.close_task(task_id, expected_version)

    # ---------- 站内通知（可选能力面：SupportsNotifications） ----------

    async def insert_notification(
        self, *, recipient: str, message: str, kind: str, sender: str = "", space_id: str | None = None
    ) -> dict[str, Any]:
        return await self.notifications.insert_notification(
            recipient=recipient, message=message, kind=kind, sender=sender, space_id=space_id
        )

    async def list_notifications(self, *, recipient: str, unread_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        return await self.notifications.list_notifications(recipient=recipient, unread_only=unread_only, limit=limit)

    async def mark_read(self, notification_id: int, recipient: str) -> dict[str, Any] | None:
        return await self.notifications.mark_read(notification_id, recipient)

    async def set_notification_delivery(self, notification_id: int, *, status: str, error: str | None = None) -> dict[str, Any]:
        return await self.notifications.set_notification_delivery(notification_id, status=status, error=error)

    async def record_chain(self, result: ChainResult) -> None:
        await self.chains.add(result)
        await self.tasks.put_many(result.task_units)
        if result.warning is not None:
            await self.warnings.put(result.warning)

    async def overview_warnings(self, region_code: str | None, limit: int) -> list[WarningRecord]:
        def priority(record: WarningRecord) -> tuple[bool, datetime, str]:
            source = self._alert_source(self.alerts.is_drill(record.warning_id), record)
            active = source == "field" and bool(record.released_at) and not record.revoked_at
            return active, _to_utc_moment(record.released_at or record.generated_at) or datetime.min.replace(tzinfo=UTC), record.warning_id

        records = self.warnings.list(limit=self.warnings.size, region_code=region_code)
        return sorted(records, key=priority, reverse=True)[:limit]

    async def recent_risks(self, *, region_code: str | None, limit: int) -> list[dict[str, Any]]:
        scopes: dict[str, list[dict[str, Any]]] = {"field": [], "drill": [], "unverified": []}
        for chain in reversed(self.chains.snapshot()):
            verdict = chain.verdict
            if verdict is None or (region_code and verdict.region_code != region_code):
                continue
            risk = verdict.as_payload()
            drill = bool(chain.warning and self.alerts.is_drill(chain.warning.warning_id))
            scope = chain_source({"risk": risk, "stage_notes": chain.stage_notes}, drill=drill)
            if scope == "replay":
                continue
            if len(scopes[scope]) < limit:
                scopes[scope].append(
                    {
                        "risk": risk,
                        "scope": scope,
                        "trace_id": chain.trace_id,
                        "warning_id": chain.warning.warning_id if chain.warning else None,
                        "degradations": chain.degradations,
                    }
                )
            if all(len(scope) == limit for scope in scopes.values()):
                break
        return [row for scope in scopes.values() for row in scope]

    async def warning_regions(self) -> list[str]:
        return sorted({code for warning in self.warnings.list(limit=self.warnings.size) for code in warning.region_codes})

    async def search_warnings(self, filters: WarningFilter, *, limit: int, offset: int) -> tuple[list[WarningRecord], int]:
        term = filters.search.lower()
        matches = [
            row
            for row in self.warnings.list(limit=self.warnings.size)
            if (filters.region_code is None or filters.region_code in row.region_codes)
            and (filters.hazard_type is None or filters.hazard_type == row.hazard_type)
            and (filters.risk_level is None or filters.risk_level == int(row.risk_level))
            and (filters.channel is None or filters.channel in row.channels)
            and (filters.released is None or bool(row.released_at) is filters.released)
            and (filters.status is None or row.status == filters.status)
            and any(term in field.lower() for field in (row.warning_id, row.title_zh, str(row.hazard_type), *row.region_codes))
        ]
        matches.sort(key=lambda row: (parse_iso(row.generated_at), row.warning_id), reverse=True)
        return matches[offset : offset + limit], len(matches)

    async def load_warning(self, warning_id: str) -> WarningRecord | None:
        return self.warnings.get(warning_id)

    async def load_tasks_by_event(self, event_id: str) -> list[StandardizedTaskUnit]:
        return list({unit.task_unit_id: unit for unit in self.tasks.by_event(event_id)}.values())

    def snapshot(self) -> dict[str, object]:
        return {
            "telemetry_count": self.telemetry.size,
            "warning_count": self.warnings.size,
            "task_count": self.tasks.size,
            "chain_count": len(self.chains),
            "site_profile_count": self.site_profiles.size,
        }


# ---------- 存储面：调用方只依赖这张面，不依赖具体实现 ----------
#
# 放在这里而不是持久层适配器里，是本模块头那句承诺的兑现：抽象归被依赖的一侧，
# 换成 PostgreSQL 实现时上游代码不必改动，也不该被迫 import 某个具体后端。


class TelemetryPort(Protocol):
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
    ) -> list[TelemetryReading]: ...

    async def add(self, readings: Iterable[TelemetryReading]) -> int: ...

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
    ) -> list[TelemetryReading]: ...

    def overview_readings(
        self,
        *,
        region_code: str | None,
        station_id: str | None,
        metric: str | None,
        limit: int,
        field_only: bool = False,
    ) -> tuple[list[TelemetryReading], list[str]]: ...

    @property
    def size(self) -> int: ...


class WarningPort(Protocol):
    async def put(self, record: WarningRecord) -> None: ...

    def get(self, warning_id: str) -> WarningRecord | None: ...

    def list(
        self,
        *,
        limit: int = 50,
        region_code: str | None = None,
        released: bool | None = None,
        status: str | None = None,
    ) -> list[WarningRecord]: ...

    @property
    def size(self) -> int: ...


class TaskPort(Protocol):
    async def put_many(self, units: Iterable[StandardizedTaskUnit]) -> int: ...

    def get(self, task_unit_id: str) -> StandardizedTaskUnit | None: ...

    def by_event(self, event_id: str) -> list[StandardizedTaskUnit]: ...

    def list(self, *, limit: int = 50, region_code: str | None = None) -> list[StandardizedTaskUnit]: ...

    @property
    def size(self) -> int: ...


class StoreProtocol(Protocol):
    """存储面。四个子集合声明为只读：调用方只取用、从不替换，
    写成可写属性会让协议变成不变匹配，内存实现反而过不了类型检查。"""

    @property
    def telemetry(self) -> TelemetryPort: ...

    @property
    def warnings(self) -> WarningPort: ...

    @property
    def tasks(self) -> TaskPort: ...

    def get_chain(self, wanted: str) -> dict[str, Any] | None:
        """旁路索引读（O(1)）；实现方必须提供（部署形态的 PostgresStore 委托它）。"""
        ...

    @property
    def chains(self) -> BoundedCollection[ChainResult]: ...

    async def record_chain(self, result: ChainResult) -> None: ...

    async def overview_warnings(self, region_code: str | None, limit: int) -> list[WarningRecord]: ...

    async def recent_risks(self, *, region_code: str | None, limit: int) -> list[dict[str, Any]]: ...

    async def urgent_inbox(
        self,
        as_of: datetime,
        *,
        source: OverviewSource | None = None,
        limit: int = 0,
        region_code: str | None = None,
        risk_level: int | None = None,
    ) -> UrgentInbox: ...

    async def overview_chains(self, traces: list[str]) -> dict[tuple[str, str], dict[str, Any]]: ...

    async def waiting_counts(self, refs: Mapping[WaitingRef, int]) -> dict[OverviewSource, int]: ...

    async def warning_regions(self) -> list[str]: ...

    async def search_warnings(self, filters: WarningFilter, *, limit: int, offset: int) -> tuple[list[WarningRecord], int]: ...

    async def load_warning(self, warning_id: str) -> WarningRecord | None: ...

    async def load_tasks_by_event(self, event_id: str) -> list[StandardizedTaskUnit]: ...

    async def list_stations(
        self, *, region_code: str | None = None, station_id: str | None = None, limit: int = 500
    ) -> list[dict[str, object]]: ...

    async def upsert_station(
        self,
        station_id: str,
        region_code: str,
        lon: float | None,
        lat: float | None,
        *,
        name_zh: str = "",
        hazard_focus: Sequence[str] = (),
        elevation_m: float | None = None,
    ) -> None: ...

    async def upsert_site_profile(self, profile: SiteProfile) -> None: ...

    async def get_site_profile(self, region_code: str) -> SiteProfile | None: ...

    async def list_site_profiles(self, *, region_code: str | None = None, limit: int = 200) -> list[SiteProfile]: ...

    def snapshot(self) -> dict[str, object]: ...


@runtime_checkable
class SupportsGeoQueries(Protocol):
    """几何查询能力：半径内站点、面内站点、轨迹面汇总。

    这是一个**可选能力面**，不并进 `StoreProtocol`：内存实现没有 PostGIS，硬要"也能查"
    就得另养一份 haversine / 射线法，于是同一个"这个站在不在范围内"有了两套口径，
    而验收时看不出差别。缺能力必须可判别，而不是被近似值冒充。

    几何口径由 `aegis.persistence.geo` 唯一确定（geography 类型、SRID=4326、经度在前）。
    """

    async def stations_within(self, *, lon: float, lat: float, radius_m: float, limit: int = 50) -> list[dict[str, Any]]: ...

    async def stations_in_polygon(self, *, polygon_wkt: str, region_code: str | None = None) -> list[dict[str, Any]]: ...

    async def hazard_trace_summary(
        self, *, polygon_wkt: str, since: datetime, until: datetime | None = None, hazard_type: str | None = None
    ) -> dict[str, Any]: ...


def geo_query_port(store: object) -> SupportsGeoQueries | None:
    """能力发现：三个几何查询都在才算支持。

    用 `isinstance` 对 runtime_checkable 协议做结构检查，只认方法存在性——签名漂移
    由 `tests/api/test_geo_endpoints.py` 里对着 `PostgresStore` 的那条用例兜住。
    """
    return store if isinstance(store, SupportsGeoQueries) else None


@runtime_checkable
class SupportsRuleLibrary(Protocol):
    """触发条件规则库（批次 C2）的可选能力面。

    不进 `StoreProtocol`：内存读视图没有"版本化阈值"这件事，内置种子就是唯一版本；
    把两个后端的差别变成协议上的一行，比让内存实现假装能查版本要诚实。
    """

    async def trigger_rules(self, *, status: str = "active", hazard_type: str | None = None, limit: int = 200) -> list[dict[str, Any]]: ...


def rule_library_port(store: object) -> SupportsRuleLibrary | None:
    return store if isinstance(store, SupportsRuleLibrary) else None


@runtime_checkable
class SupportsThresholdSuggestions(Protocol):
    """阈值建议台账（§3.5 后半截）的可选能力面：入账、读清单、确认落地、驳回。

    同样不进 `StoreProtocol`——理由与规则库那一面相同：内存读视图里"确认之后写一个新版本"
    没有对应的事实可写。让内存实现假装收下建议，表现就是值班员按了确认、台账上写着已确认，
    而判据一个字都没变。缺这条能力时端点如实 503。
    """

    async def put_threshold_suggestion(self, row: Mapping[str, Any]) -> dict[str, Any]: ...

    async def threshold_suggestions(self, *, status: str = "pending_human_review", limit: int = 100) -> list[dict[str, Any]]: ...

    async def confirm_threshold_suggestion(
        self,
        *,
        suggestion_id: str,
        rule_id: str,
        metric: str,
        threshold: float,
        decided_by: str,
        note: str = "",
        expected_version: int,
    ) -> dict[str, Any]: ...

    async def reject_threshold_suggestion(self, *, suggestion_id: str, decided_by: str, note: str = "") -> dict[str, Any]: ...


def suggestion_ledger_port(store: object) -> SupportsThresholdSuggestions | None:
    return store if isinstance(store, SupportsThresholdSuggestions) else None


@runtime_checkable
class SupportsOperators(Protocol):
    """席位台账的可选能力面：只有持久层实现。

    内存读视图不实现这一面——席位是"谁在班上"的业务真源，重启即失的内存 dict
    会让权限判定在重启后变成"所有人都不存在"。缺这条能力时端点如实 503。
    """

    async def upsert_operator(self, operator: Operator) -> Operator: ...

    async def create_operator(self, operator: Operator) -> Operator | None:
        """不存在才创建；已存在返回 None（并发下也只有一个成功）。"""
        ...

    async def get_operator(self, operator_id: str) -> Operator | None: ...

    async def list_operators(self, *, active_only: bool = True, limit: int = 200) -> list[Operator]: ...


@runtime_checkable
class SupportsAuditOps(Protocol):
    """审计读面（P4 读面需求，设计 §14.3）：按人/动作/阶段/空间/时间读流水。

    内存与持久两套都实现——审计在内存形态下也在写（`ControlActionStore._audit`），
    只是重启即失；读面不因为"内存形态数据会丢"就说 503，那会让离线演练查不到账。
    """

    async def read_audit(
        self,
        *,
        operator_id: str | None = None,
        action: str | None = None,
        phase: str | None = None,
        space_id: str | None = None,
        action_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...


def audit_read_port(store: object) -> SupportsAuditOps | None:
    return store if isinstance(store, SupportsAuditOps) else None


@runtime_checkable
class SupportsOperatorKeys(Protocol):
    """按人令牌台账的可选能力面：与 `SupportsOperators` 一样**只有持久层实现**。

    内存形态不实现这一面——令牌是"可验证凭据"，重启即失等于"这把钥匙还有效但门锁忘了"，
    比"没有钥匙"更危险。缺这条能力时端点如实 503（与 `OperatorService` 同一口径）。
    """

    async def create_operator_key(self, *, key_id: str, operator_id: str, key_hash: str) -> dict[str, Any]: ...

    async def get_operator_key_by_hash(self, key_hash: str) -> dict[str, Any] | None:
        """按摘要找钥匙。认证路径要用 `active` 与 `key_id`，所以返回原始 dict（含摘要），
        由调用方自己挑字段——读接口那条路不经这里，不会外泄摘要。
        """
        ...

    async def list_operator_keys(self, operator_id: str) -> list[dict[str, Any]]:
        """列某席位的令牌元数据。**不含摘要、不含明文**。"""
        ...

    async def revoke_operator_key(self, key_id: str) -> bool: ...

    async def touch_operator_key(self, key_id: str) -> None: ...

    async def get_key_attempts(self, operator_id: str) -> dict[str, Any] | None: ...

    async def record_key_failure(self, *, operator_id: str, max_attempts: int, lock_minutes: int) -> dict[str, Any]:
        """记一次失败并按阈值锁定：一条语句内完成读改写，且已锁定的窗口不被延长。"""
        ...

    async def clear_key_failures(self, operator_id: str) -> None: ...


def operator_key_port(store: object) -> SupportsOperatorKeys | None:
    return store if isinstance(store, SupportsOperatorKeys) else None


def operator_ledger_port(store: object) -> SupportsOperators | None:
    return store if isinstance(store, SupportsOperators) else None


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """一行 `audit_ops` 审计流水（010 建表，012 起按月分区）。

    这是**服务层与台账层共同认得的行形状**：`services/assistant` 负责填它（执行器第 8 步），
    `storage/` 与 `persistence/` 只负责落库，谁都不许绕过它另拼一份 INSERT 字段清单。
    `before/after` 的口径：`before` 暂空（动作级的前值快照留给以后按需补），`after` 记
    结构化结果 / 错误 / 拒绝原因；`operator_id` 允许 `unknown`（越权匿名），列不加 FK。
    """

    phase: str  # 'intent'（执行前）| 'result'（执行后/被拒）
    action_id: str
    operator_id: str
    role: str
    action: str
    space_id: str | None = None
    target: str = ""
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    utterance: str = ""
    resolved_args: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str | None = None
    identity_kind: str = "declared"

    def as_row(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "action_id": self.action_id,
            "operator_id": self.operator_id,
            "role": self.role,
            "action": self.action,
            "space_id": self.space_id,
            "target": self.target,
            "before": self.before,
            "after": self.after,
            "utterance": self.utterance,
            "resolved_args": dict(self.resolved_args),
            "idempotency_key": self.idempotency_key,
            "identity_kind": self.identity_kind,
        }


@runtime_checkable
class SupportsControlActions(Protocol):
    """动作执行记录的可选能力面：只有持久层实现。

    内存形态没有这张表——写动作的"待确认 → 执行"必须跨重启存活，内存 dict 做不到，
    所以缺这条能力时写动作如实拒绝，而不是退化成"重启就丢"的内存 pending。
    """

    async def create_action(
        self,
        *,
        action_id: str,
        operator_id: str,
        action: str,
        space_id: str | None,
        utterance: str,
        resolved_args: dict[str, Any],
        impact_scope: dict[str, Any],
        expires_in_seconds: int,
        idempotency_key: str | None,
        review_required: int = 0,
        audit: AuditRecord | None = None,
    ) -> tuple[dict[str, Any], bool]: ...

    async def confirm_action(self, action_id: str) -> dict[str, Any] | None: ...

    async def review_action(self, action_id: str, reviewer: dict[str, Any]) -> tuple[dict[str, Any], bool] | None: ...

    async def mark_action_executed(
        self, action_id: str, result: dict[str, Any], *, audit: AuditRecord | None = None
    ) -> dict[str, Any] | None: ...

    async def mark_action_failed(
        self, action_id: str, error: dict[str, Any], *, audit: AuditRecord | None = None
    ) -> dict[str, Any] | None: ...

    async def revoke_action(self, action_id: str) -> dict[str, Any] | None: ...

    async def get_action(self, action_id: str) -> dict[str, Any] | None: ...

    async def cancel_proposal(self, action_id: str, *, audit: AuditRecord) -> dict[str, Any] | None: ...

    async def list_actions(self, *, operator_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]: ...

    async def expire_actions(self) -> int: ...

    async def recover_stuck_actions(self) -> int: ...

    async def record_audit(self, audit: AuditRecord) -> None: ...


def control_action_port(store: object) -> SupportsControlActions | None:
    return store if isinstance(store, SupportsControlActions) else None


@runtime_checkable
class SupportsNotifications(Protocol):
    """站内通知台账：内存与持久两套都实现，语义逐条对齐。"""

    async def insert_notification(
        self, *, recipient: str, message: str, kind: str, sender: str = "", space_id: str | None = None
    ) -> dict[str, Any]: ...

    async def list_notifications(self, *, recipient: str, unread_only: bool = False, limit: int = 50) -> list[dict[str, Any]]: ...

    async def mark_read(self, notification_id: int, recipient: str) -> dict[str, Any] | None: ...

    async def set_notification_delivery(self, notification_id: int, *, status: str, error: str | None = None) -> dict[str, Any]:
        """写外部通道的投递结果（设计 §14.2）。

        `status` 三值：`in_app`（仅站内）/ `delivered`（外发成功）/ `failed`（外发失败）。
        站内那一条**不因外发失败而回退**：真源是站内，外发只是加速器。
        """
        ...


def notification_port(store: object) -> SupportsNotifications | None:
    return store if isinstance(store, SupportsNotifications) else None


@runtime_checkable
class SupportsHandlingTasks(Protocol):
    """处置任务台账：内存与持久两套都实现，语义逐条对齐（含 version 乐观锁）。"""

    async def ensure_space(self, *, space_id: str, warning_id: str) -> dict[str, Any]: ...

    async def get_space(self, space_id: str) -> dict[str, Any] | None: ...

    async def list_spaces(self, *, open_only: bool = True, limit: int = 50) -> list[dict[str, Any]]: ...

    async def ensure_task(self, *, space_id: str, stu_id: str) -> tuple[dict[str, Any], bool]: ...

    async def get_task(self, task_id: str) -> dict[str, Any] | None: ...

    async def list_tasks(
        self, *, space_id: str | None = None, assignee: str | None = None, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    async def claim_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None: ...

    async def ack_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None: ...

    async def assign_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None: ...

    async def transfer_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None: ...

    async def close_task(self, task_id: str, expected_version: int) -> dict[str, Any] | None: ...


def handling_task_port(store: object) -> SupportsHandlingTasks | None:
    return store if isinstance(store, SupportsHandlingTasks) else None


@runtime_checkable
class SupportsAlerts(Protocol):
    """告警台账的可选能力面：内存与持久两套都实现，语义逐条对齐。

    与 `SupportsControlActions` 不同，这里**内存形态也实现**：告警是"看板 + 确认"的
    交互态，开发与演示需要它能跑；代价是重启即失，由 `alerts_persistent` 如实标注。
    """

    async def raise_alert(
        self,
        *,
        alert_id: str,
        warning_id: str,
        level: int,
        region_code: str,
        drill: bool,
    ) -> tuple[dict[str, Any], bool]: ...

    async def get_alert(self, alert_id: str) -> dict[str, Any] | None: ...

    async def list_alerts(
        self,
        *,
        open_only: bool = True,
        status: str | None = None,
        level: int | None = None,
        drill: bool | None = None,
        limit: int = 50,
        after: str | None = None,
        warning_id: str | None = None,
    ) -> list[dict[str, Any]]: ...

    async def open_alert_counts(self, *, as_of: datetime) -> dict[str, dict[str, int]]: ...

    async def urgent_alert_counts(self, *, as_of: datetime) -> tuple[int, int]: ...

    async def ack_alert(self, alert_id: str, operator_id: str) -> dict[str, Any] | None: ...

    async def transfer_alert(self, alert_id: str, assignee: str) -> dict[str, Any] | None: ...

    async def snooze_alert(self, alert_id: str, minutes: int) -> dict[str, Any] | None: ...

    async def snooze_by_warning(self, warning_id: str, minutes: int) -> dict[str, Any] | None: ...

    async def escalate_due(self, *, after_minutes: int) -> list[dict[str, Any]]: ...


def alert_ledger_port(store: object) -> SupportsAlerts | None:
    return store if isinstance(store, SupportsAlerts) else None


def _to_utc_moment(moment: datetime | str | None) -> datetime | None:
    """查询边界统一成 UTC datetime：字符串边界先 parse；naive 当 UTC（旧口径），非 UTC 偏移归一。"""
    if moment is None:
        return None
    parsed = parse_iso(moment) if isinstance(moment, str) else moment
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
