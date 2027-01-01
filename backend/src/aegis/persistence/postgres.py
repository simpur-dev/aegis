"""PostgreSQL 17 + PostGIS + pgvector 持久层：`StoreProtocol` 的实现，组合 rows 与 WriteBuffer。

与内存实现的分工（本模块的核心架构决定）：

- **读路径留在内存读模型**（`aegis.storage.store.PlatformStore`）。运行态存储的读接口全是同步的
  （`telemetry.query()` / `warnings.get()` / `chains.latest()`，见 api 与 connectors 的调用点），
  把同步读改成 asyncpg 只能靠阻塞事件循环实现 —— 那才是热路径上真正不可接受的事。
  读模型语义与替换前逐字节一致，因此调用点零改动。
- **写路径先落读模型、再把行参数投给 WriteBuffer**，由后台任务批量落库。
  库不可达（高原弱网、边缘断连）时预警链路照跑，恢复后按批次补齐；
  DB 侧以契约 ID 为键幂等吸收重放，所以"至少一次"投递不会放大计数。
- Postgres 因此是**持久事实与审计面**，不是读路径的运行时依赖。

SQL 文本里的标识符只来自代码常量（表名、`rows.*_COLUMNS`），所有取值一律走 `$n` 占位符。
"""

from __future__ import annotations

import hashlib
import importlib
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import orjson

from aegis.config import Settings, get_settings
from aegis.domain.field_report import MAX_FIELD_REPORT_SUPPLEMENTS, FieldReport, FieldReportSupplement
from aegis.domain.messages import StandardizedTaskUnit, WarningRecord, utc_now
from aegis.domain.operator import Operator
from aegis.domain.overview_source import OVERVIEW_SOURCES, OverviewSource, UrgentInbox, WaitingRef
from aegis.domain.provenance import FIELD_OBSERVATION_SOURCES
from aegis.domain.site import SiteProfile
from aegis.persistence import (
    accuracy,
    alerts,
    audit_ops,
    control_actions,
    geo,
    handling_tasks,
    notifications,
    operator_keys,
    operators,
    rows,
    vectors,
)
from aegis.persistence.dsn import dsn_label, normalize_dsn, redact_dsn
from aegis.persistence.errors import (
    ConnectionFailedError,
    MappingError,
    MigrationError,
    NotReadyError,
    QueryFailedError,
    VectorEmbeddingError,
    describe,
)
from aegis.persistence.telemetry import KIND_TELEMETRY, TelemetryFacade
from aegis.persistence.write_buffer import (
    DEFAULT_BACKOFF_BASE_MS,
    DEFAULT_BACKOFF_CAP_MS,
    DEFAULT_BATCH_ROWS,
    DEFAULT_CAPACITY_ROWS,
    DEFAULT_FLUSH_INTERVAL_MS,
    DEFAULT_JITTER_RATIO,
    WriteBuffer,
    WriteReceipt,
    WriteRequest,
)
from aegis.storage.store import (
    AuditRecord,
    BoundedCollection,
    PlatformStore,
    StoreProtocol,
    TaskPort,
    TelemetryPort,
    WarningFilter,
    WarningPort,
    station_ledger_row,
)
from aegis.workflow.model import WorkflowDef, WorkflowInstance
from aegis.workflow.persistence import InstanceCheckpoint

if TYPE_CHECKING:  # 仅用于类型标注：ChainResult 的载荷只在写出时按方法调用取用
    from aegis.domain.chain import ChainResult

log = logging.getLogger("aegis.persistence")

SQL_DIR = Path(__file__).resolve().parent / "sql"
MIGRATIONS_TABLE = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    " name text PRIMARY KEY,"
    " checksum text NOT NULL,"
    " applied_at timestamptz NOT NULL DEFAULT now())"
)

KIND_TASKS = "tasks"
KIND_WARNING = "warning"
KIND_CHAIN = "chain"
KIND_WORKFLOW_DEF = "workflow_definition"
KIND_WORKFLOW_INSTANCE = "workflow_instance"

TELEMETRY_TABLE = "telemetry_readings"
TASKS_TABLE = "standardized_task_units"
WARNINGS_TABLE = "warnings"
RECEIPTS_TABLE = "warning_receipts"
CHAINS_TABLE = "chain_runs"
STATIONS_TABLE = "monitoring_stations"
SITE_PROFILES_TABLE = "site_profiles"
FIELD_REPORTS_TABLE = "field_reports"
FIELD_REPORT_SUPPLEMENTS_TABLE = "field_report_supplements"
WF_DEF_TABLE = "workflow_definitions"
WF_INSTANCE_TABLE = "workflow_instances"
WF_NODE_TABLE = "workflow_node_states"


def _columns(clause: Sequence[str]) -> str:
    return ", ".join(clause)


def _placeholders(count: int) -> str:
    return ", ".join(f"${index + 1}" for index in range(count))


def insert_ignore(table: str, columns: Sequence[str], conflict: Sequence[str]) -> str:
    """幂等插入：重复的自然键直接吸收（弱网重传的正常形态，不是错误）。"""
    return f"INSERT INTO {table} ({_columns(columns)}) VALUES ({_placeholders(len(columns))}) ON CONFLICT ({_columns(conflict)}) DO NOTHING"


def insert_upsert(table: str, columns: Sequence[str], conflict: Sequence[str], updating: Sequence[str]) -> str:
    """幂等 upsert：后到的同一契约 ID 用新值刷新观测列。"""
    assignments = ", ".join(f"{name} = EXCLUDED.{name}" for name in updating)
    head = f"INSERT INTO {table} ({_columns(columns)}) VALUES ({_placeholders(len(columns))})"
    return f"{head} ON CONFLICT ({_columns(conflict)}) DO UPDATE SET {assignments}"


def _refreshable(columns: Sequence[str], keep: Sequence[str] = ()) -> list[str]:
    return [name for name in columns if name not in keep]


SQL_TASK_UPSERT = insert_upsert(
    TASKS_TABLE, rows.TASK_COLUMNS, ("task_unit_id",), _refreshable(rows.TASK_COLUMNS, ("task_unit_id", "created_at"))
)
SQL_WARNING_UPSERT = insert_upsert(
    WARNINGS_TABLE,
    rows.WARNING_COLUMNS,
    ("warning_id",),
    _refreshable(rows.WARNING_COLUMNS, ("warning_id", "event_id", "generated_at")),
)
SQL_RECEIPT_IGNORE = insert_ignore(RECEIPTS_TABLE, rows.RECEIPT_COLUMNS, ("warning_id", "channel", "attempted_at"))
SQL_CHAIN_UPSERT = insert_upsert(
    CHAINS_TABLE, rows.CHAIN_COLUMNS, ("trace_id", "event_id"), _refreshable(rows.CHAIN_COLUMNS, ("trace_id", "event_id"))
)
SQL_STATION_UPSERT = insert_upsert(STATIONS_TABLE, rows.STATION_COLUMNS, ("station_id",), _refreshable(rows.STATION_COLUMNS))
SQL_SITE_PROFILE_COLUMNS = ("region_code", "name", "hazard_types", "attributes", "provenance")
SQL_SITE_PROFILE_UPSERT = insert_upsert(
    SITE_PROFILES_TABLE, SQL_SITE_PROFILE_COLUMNS, ("region_code",), _refreshable(SQL_SITE_PROFILE_COLUMNS)
)
SQL_FIELD_REPORT_UPSERT = insert_upsert(
    FIELD_REPORTS_TABLE, rows.FIELD_REPORT_COLUMNS, ("report_id",), _refreshable(rows.FIELD_REPORT_COLUMNS, ("report_id", "created_at"))
)
SQL_FIELD_REPORT_SUPPLEMENT_IGNORE = insert_ignore(FIELD_REPORT_SUPPLEMENTS_TABLE, rows.FIELD_REPORT_SUPPLEMENT_COLUMNS, ("supplement_id",))
SQL_WF_DEF_UPSERT = insert_upsert(WF_DEF_TABLE, rows.WORKFLOW_DEF_COLUMNS, ("workflow_id",), _refreshable(rows.WORKFLOW_DEF_COLUMNS))
SQL_WF_INSTANCE_UPSERT = insert_upsert(
    WF_INSTANCE_TABLE, rows.WORKFLOW_INSTANCE_COLUMNS, ("instance_id",), _refreshable(rows.WORKFLOW_INSTANCE_COLUMNS)
)
SQL_NODE_STATE_UPSERT = insert_upsert(
    WF_NODE_TABLE, rows.NODE_STATE_COLUMNS, ("instance_id", "node_id"), _refreshable(rows.NODE_STATE_COLUMNS, ("instance_id", "node_id"))
)
SQL_TASK_EMBEDDING = "UPDATE standardized_task_units SET embedding = $1::vector, embedded_model = $2 WHERE task_unit_id = $3"

# 遥测走 COPY 到临时暂存表再一次性插入：单批常见数百行，executemany 是逐批参数往返，
# COPY 是流式单命令（本机实测见集成测试报告）；幂等由 INSERT..SELECT..ON CONFLICT 保住，
# 同一语句内也吸收批内重复。低频实体仍用 executemany：行数小，多一次解析比建暂存表更便宜。
SQL_TELEMETRY_STAGED = (
    f"INSERT INTO {TELEMETRY_TABLE} ({_columns(rows.TELEMETRY_COLUMNS)})\n"
    f"SELECT DISTINCT ON (station_id, metric, observed_at) {_columns(rows.TELEMETRY_COLUMNS)} FROM _stg_telemetry\n"
    "ORDER BY station_id, metric, observed_at, ingested_at DESC, ctid DESC "
    "ON CONFLICT (station_id, metric, observed_at) DO UPDATE SET "
    "value=excluded.value, unit=excluded.unit, region_code=excluded.region_code, source=excluded.source, "
    "quality_flag=excluded.quality_flag, ingested_at=excluded.ingested_at "
    "WHERE excluded.ingested_at > telemetry_readings.ingested_at"
)
# LIKE 只带走 id 的 NOT NULL，不带走它的 IDENTITY 生成子句：COPY 不供 id，
# 因此暂存侧必须放开该约束，真实 id 仍由目标表 GENERATED ALWAYS AS IDENTITY 产生。
SQL_TELEMETRY_STAGING_DDL = (
    "CREATE TEMP TABLE IF NOT EXISTS _stg_telemetry (LIKE telemetry_readings INCLUDING DEFAULTS) ON COMMIT DROP",
    "ALTER TABLE _stg_telemetry ALTER COLUMN id DROP NOT NULL",
)


def migration_files(directory: Path = SQL_DIR) -> list[Path]:
    """迁移脚本按文件名字典序即应用顺序（001_、002_、003_）。"""
    return sorted(path for path in directory.glob("*.sql") if path.is_file())


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]


# ---------- 运行态存储面 ----------
#
# 面定义在 `aegis.storage.store`（被依赖的一侧），本模块只提供实现：
# 上游按 `StoreProtocol` 编程即可在内存与 PostgreSQL 之间无痛切换。


class _WarningFacade:
    def __init__(self, store: PostgresStore, inner: WarningPort) -> None:
        self._store = store
        self._inner = inner

    async def put(self, record: WarningRecord) -> None:
        # 预警与其回执是一个原子单元：回执表外键指向预警，拆成两次入队就可能被溢出策略切成孤儿
        self._store.enqueue_mapped(KIND_WARNING, [record], lambda item: (rows.warning_params(item), rows.receipt_params(item)))
        await self._inner.put(record)

    def get(self, warning_id: str) -> WarningRecord | None:
        return self._inner.get(warning_id)

    def list(
        self, *, limit: int = 50, region_code: str | None = None, released: bool | None = None, status: str | None = None
    ) -> list[WarningRecord]:
        return self._inner.list(limit=limit, region_code=region_code, released=released, status=status)

    @property
    def size(self) -> int:
        return self._inner.size


class _TaskFacade:
    def __init__(self, store: PostgresStore, inner: TaskPort) -> None:
        self._store = store
        self._inner = inner

    async def put_many(self, units: Iterable[StandardizedTaskUnit]) -> int:
        items = list(units)
        self._store.enqueue_mapped(KIND_TASKS, items, rows.task_params)
        return await self._inner.put_many(items)

    def get(self, task_unit_id: str) -> StandardizedTaskUnit | None:
        return self._inner.get(task_unit_id)

    def by_event(self, event_id: str) -> list[StandardizedTaskUnit]:
        return self._inner.by_event(event_id)

    def list(self, *, limit: int = 50, region_code: str | None = None) -> list[StandardizedTaskUnit]:
        return self._inner.list(limit=limit, region_code=region_code)

    @property
    def size(self) -> int:
        return self._inner.size


class PostgresStore:
    """PostgreSQL 实现体：惰性建池、有界写缓冲、按 kind 分派的批量写入。"""

    def __init__(
        self,
        *,
        dsn: str | None = None,
        settings: Settings | None = None,
        read_model: StoreProtocol | None = None,
        pool_min_size: int = 1,
        pool_max_size: int = 8,
        command_timeout_seconds: float = 30.0,
        capacity_rows: int = DEFAULT_CAPACITY_ROWS,
        batch_rows: int = DEFAULT_BATCH_ROWS,
        flush_interval_ms: float = DEFAULT_FLUSH_INTERVAL_MS,
        backoff_base_ms: float = DEFAULT_BACKOFF_BASE_MS,
        backoff_cap_ms: float = DEFAULT_BACKOFF_CAP_MS,
        jitter_ratio: float = DEFAULT_JITTER_RATIO,
    ) -> None:
        cfg = settings or get_settings()
        self._dsn = normalize_dsn(dsn or cfg.pg_dsn)
        self._pool_min_size = pool_min_size
        self._pool_max_size = pool_max_size
        self._command_timeout = command_timeout_seconds
        self._pool: Any | None = None
        self._connect_errors = 0
        self._mapping_rejected = 0
        self._audit_retention_months = cfg.audit_retention_months

        self._read = read_model or PlatformStore()
        self._buffer = WriteBuffer(
            self._sink,
            capacity_rows=capacity_rows,
            batch_rows=batch_rows,
            flush_interval_ms=flush_interval_ms,
            backoff_base_ms=backoff_base_ms,
            backoff_cap_ms=backoff_cap_ms,
            jitter_ratio=jitter_ratio,
        )
        self.telemetry: TelemetryPort = TelemetryFacade(self, self._read.telemetry)
        self.warnings: WarningPort = _WarningFacade(self, self._read.warnings)
        self.tasks: TaskPort = _TaskFacade(self, self._read.tasks)

    # ---------- 读面（同步、非阻塞，与内存实现同语义） ----------

    @property
    def chains(self) -> BoundedCollection[ChainResult]:
        """链路读视图。落库在 `record_chain`：ChainResult 载荷含服务层类型，本层不回读重建。"""
        return self._read.chains

    def get_chain(self, wanted: str) -> dict[str, Any] | None:
        """按 trace_id/event_id 取链路读视图：委托内存读模型的旁路索引（O(1)）。

        assistant 的 explain 动作在部署形态拿到的 store 是本类——缺这个委托会落进
        `_lookup_chain` 的快照回退，而本类的 `snapshot()` 是 dict 视图，迭代出的是
        键名（str），`row.as_dict()` 当场炸（2026-11-21 真机联测实测）。"""
        return self._read.get_chain(wanted)

    def snapshot(self) -> dict[str, object]:
        return self._read.snapshot()

    # ---------- 处置任务（可选能力面：SupportsHandlingTasks） ----------

    async def ensure_space(self, *, space_id: str, warning_id: str) -> dict[str, Any]:
        return await handling_tasks.ensure_space(await self.connect(), space_id=space_id, warning_id=warning_id)

    async def get_space(self, space_id: str) -> dict[str, Any] | None:
        return await handling_tasks.get_space(await self.connect(), space_id)

    async def list_spaces(self, *, open_only: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        return await handling_tasks.list_spaces(await self.connect(), open_only=open_only, limit=limit)

    async def ensure_task(self, *, space_id: str, stu_id: str) -> tuple[dict[str, Any], bool]:
        return await handling_tasks.ensure_task(await self.connect(), space_id=space_id, stu_id=stu_id)

    async def get_task(self, task_id: str) -> dict[str, Any] | None:
        return await handling_tasks.get_task(await self.connect(), task_id)

    async def list_tasks(
        self, *, space_id: str | None = None, assignee: str | None = None, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        return await handling_tasks.list_tasks(await self.connect(), space_id=space_id, assignee=assignee, status=status, limit=limit)

    async def claim_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await handling_tasks.claim_task(await self.connect(), task_id, operator_id, expected_version)

    async def ack_task(self, task_id: str, operator_id: str, expected_version: int) -> dict[str, Any] | None:
        return await handling_tasks.ack_task(await self.connect(), task_id, operator_id, expected_version)

    async def assign_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await handling_tasks.assign_task(await self.connect(), task_id, assignee, expected_version)

    async def transfer_task(self, task_id: str, assignee: str, expected_version: int) -> dict[str, Any] | None:
        return await handling_tasks.transfer_task(await self.connect(), task_id, assignee, expected_version)

    async def close_task(self, task_id: str, expected_version: int) -> dict[str, Any] | None:
        return await handling_tasks.close_task(await self.connect(), task_id, expected_version)

    # ---------- 站内通知（可选能力面：SupportsNotifications） ----------

    async def insert_notification(
        self, *, recipient: str, message: str, kind: str, sender: str = "", space_id: str | None = None
    ) -> dict[str, Any]:
        return await notifications.insert_notification(
            await self.connect(), recipient=recipient, message=message, kind=kind, sender=sender, space_id=space_id
        )

    async def list_notifications(self, *, recipient: str, unread_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        return await notifications.list_notifications(await self.connect(), recipient=recipient, unread_only=unread_only, limit=limit)

    async def mark_read(self, notification_id: int, recipient: str) -> dict[str, Any] | None:
        return await notifications.mark_read(await self.connect(), notification_id, recipient)

    async def set_notification_delivery(self, notification_id: int, *, status: str, error: str | None = None) -> dict[str, Any]:
        return await notifications.set_delivery(await self.connect(), notification_id, status=status, error=error)

    # ---------- 席位台账（可选能力面：SupportsOperators） ----------

    async def upsert_operator(self, operator: Operator) -> Operator:
        return await operators.upsert_operator(await self.connect(), operator)

    async def create_operator(self, operator: Operator) -> Operator | None:
        return await operators.create_operator(await self.connect(), operator)

    async def get_operator(self, operator_id: str) -> Operator | None:
        return await operators.get_operator(await self.connect(), operator_id)

    async def access_snapshot(self, operator_id: str, key_digest: str) -> dict[str, Any] | None:
        from aegis.persistence.access import snapshot

        return await snapshot(await self.connect(), operator_id, key_digest)

    async def record_access(self, *args: Any) -> None:
        from aegis.persistence.access import record

        await record(await self.connect(), *args)

    async def list_operators(self, *, active_only: bool = True, limit: int = 200) -> list[Operator]:
        return await operators.list_operators(await self.connect(), active_only=active_only, limit=limit)

    # ---------- 按人令牌台账（可选能力面：SupportsOperatorKeys） ----------

    async def create_operator_key(self, *, key_id: str, operator_id: str, key_hash: str) -> dict[str, Any]:
        return await operator_keys.create_operator_key(await self.connect(), key_id=key_id, operator_id=operator_id, key_hash=key_hash)

    async def get_operator_key_by_hash(self, key_hash: str) -> dict[str, Any] | None:
        return await operator_keys.get_operator_key_by_hash(await self.connect(), key_hash)

    async def list_operator_keys(self, operator_id: str) -> list[dict[str, Any]]:
        return await operator_keys.list_operator_keys(await self.connect(), operator_id)

    async def revoke_operator_key(self, key_id: str) -> bool:
        return await operator_keys.revoke_operator_key(await self.connect(), key_id)

    async def touch_operator_key(self, key_id: str) -> None:
        await operator_keys.touch_operator_key(await self.connect(), key_id)

    async def get_key_attempts(self, operator_id: str) -> dict[str, Any] | None:
        return await operator_keys.get_key_attempts(await self.connect(), operator_id)

    async def record_key_failure(self, *, operator_id: str, max_attempts: int, lock_minutes: int) -> dict[str, Any]:
        return await operator_keys.record_key_failure(
            await self.connect(), operator_id=operator_id, max_attempts=max_attempts, lock_minutes=lock_minutes
        )

    async def clear_key_failures(self, operator_id: str) -> None:
        await operator_keys.clear_key_failures(await self.connect(), operator_id)

    # ---------- 动作执行记录（可选能力面：SupportsControlActions） ----------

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
        """落一条 `proposed`。带 `audit` 时，intent 审计行与状态迁移在**同一事务**（设计 §4.5）。

        幂等重放不写审计：重复提交不是新意图，首次那条已经记过。
        """
        if audit is None:
            return await control_actions.create_proposed(
                await self.connect(),
                action_id=action_id,
                operator_id=operator_id,
                action=action,
                space_id=space_id,
                utterance=utterance,
                resolved_args=resolved_args,
                impact_scope=impact_scope,
                expires_in_seconds=expires_in_seconds,
                idempotency_key=idempotency_key,
                review_required=review_required,
            )
        pool = await self.connect()
        async with pool.acquire() as conn:
            async with conn.transaction():
                record, replayed = await control_actions.create_proposed(
                    conn,
                    action_id=action_id,
                    operator_id=operator_id,
                    action=action,
                    space_id=space_id,
                    utterance=utterance,
                    resolved_args=resolved_args,
                    impact_scope=impact_scope,
                    expires_in_seconds=expires_in_seconds,
                    idempotency_key=idempotency_key,
                    review_required=review_required,
                )
                if not replayed:
                    await audit_ops.insert(conn, **audit.as_row())
            return record, replayed

    async def confirm_action(self, action_id: str) -> dict[str, Any] | None:
        return await control_actions.confirm_action(await self.connect(), action_id)

    async def review_action(self, action_id: str, reviewer: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
        return await control_actions.review_action(await self.connect(), action_id, reviewer)

    async def mark_action_executed(
        self, action_id: str, result: dict[str, Any], *, audit: AuditRecord | None = None
    ) -> dict[str, Any] | None:
        return await self._mark_with_audit(control_actions.mark_executed, action_id, result=result, audit=audit)

    async def mark_action_failed(self, action_id: str, error: dict[str, Any], *, audit: AuditRecord | None = None) -> dict[str, Any] | None:
        return await self._mark_with_audit(control_actions.mark_failed, action_id, error=error, audit=audit)

    async def _mark_with_audit(
        self, transition: Any, action_id: str, *, audit: AuditRecord | None = None, **kwargs: Any
    ) -> dict[str, Any] | None:
        """状态迁移与 result 审计行同事务：迁移没命中（0 行）就不写审计，两条永远成对。"""
        pool = await self.connect()
        if audit is None:
            return await transition(pool, action_id, **kwargs)
        async with pool.acquire() as conn:
            async with conn.transaction():
                record = await transition(conn, action_id, **kwargs)
                if record is not None:
                    await audit_ops.insert(conn, **audit.as_row())
            return record

    async def record_audit(self, audit: AuditRecord) -> None:
        """不带状态迁移的独立审计行（越权被拒、直接执行写动作的 intent/result）。"""
        await audit_ops.insert(await self.connect(), **audit.as_row())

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
        """审计读面（设计 §14.3）。只 SELECT——读面自己不产生审计行。"""
        return await audit_ops.query(
            await self.connect(),
            duty_only=True,
            operator_id=operator_id,
            action=action,
            phase=phase,
            space_id=space_id,
            action_id=action_id,
            since=since,
            until=until,
            limit=limit,
            offset=offset,
        )

    async def revoke_action(self, action_id: str) -> dict[str, Any] | None:
        return await control_actions.revoke_action(await self.connect(), action_id)

    async def get_action(self, action_id: str) -> dict[str, Any] | None:
        return await control_actions.get_action(await self.connect(), action_id)

    async def cancel_proposal(self, action_id: str, *, audit: AuditRecord) -> dict[str, Any] | None:
        return await self._mark_with_audit(control_actions.cancel_proposal, action_id, audit=audit)

    async def list_actions(self, *, operator_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return await control_actions.list_actions(await self.connect(), operator_id=operator_id, status=status, limit=limit)

    async def expire_actions(self) -> int:
        return await control_actions.expire_actions(await self.connect())

    async def recover_stuck_actions(self) -> int:
        return await control_actions.recover_stuck(await self.connect())

    # ---------- 告警实例（可选能力面：SupportsAlerts） ----------

    async def raise_alert(
        self,
        *,
        alert_id: str,
        warning_id: str,
        level: int,
        region_code: str,
        drill: bool,
    ) -> tuple[dict[str, Any], bool]:
        return await alerts.raise_alert(
            await self.connect(),
            alert_id=alert_id,
            warning_id=warning_id,
            level=level,
            region_code=region_code,
            drill=drill,
        )

    async def get_alert(self, alert_id: str) -> dict[str, Any] | None:
        return await alerts.get_alert(await self.connect(), alert_id)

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
        return await alerts.list_alerts(
            await self.connect(),
            open_only=open_only,
            status=status,
            level=level,
            drill=drill,
            limit=limit,
            after=after,
            warning_id=warning_id,
        )

    async def open_alert_counts(self, *, as_of: datetime) -> dict[str, dict[str, int]]:
        return await alerts.open_alert_counts(await self.connect(), as_of=as_of)

    async def urgent_alert_counts(self, *, as_of: datetime) -> tuple[int, int]:
        return await alerts.urgent_alert_counts(await self.connect(), as_of=as_of)

    async def urgent_inbox(
        self,
        as_of: datetime,
        *,
        source: OverviewSource | None = None,
        limit: int = 0,
        region_code: str | None = None,
        risk_level: int | None = None,
    ) -> UrgentInbox:
        async with self.acquire() as conn:
            return await alerts.urgent_inbox(conn, as_of, source=source, limit=limit, region_code=region_code, risk_level=risk_level)

    async def ack_alert(self, alert_id: str, operator_id: str) -> dict[str, Any] | None:
        return await alerts.ack_alert(await self.connect(), alert_id, operator_id)

    async def transfer_alert(self, alert_id: str, assignee: str) -> dict[str, Any] | None:
        return await alerts.transfer_alert(await self.connect(), alert_id, assignee)

    async def snooze_alert(self, alert_id: str, minutes: int) -> dict[str, Any] | None:
        return await alerts.snooze_alert(await self.connect(), alert_id, minutes)

    async def snooze_by_warning(self, warning_id: str, minutes: int) -> dict[str, Any] | None:
        return await alerts.snooze_by_warning(await self.connect(), warning_id, minutes)

    async def escalate_due(self, *, after_minutes: int) -> list[dict[str, Any]]:
        return await alerts.escalate_due(await self.connect(), after_minutes=after_minutes)

    # ---------- 启动回填（读视图） ----------
    async def backfill_read_model(self, *, limit: int = 500) -> dict[str, int]:
        """预热近期台账和每个现场观测流的最新值，历史明细始终按窗口查库。"""
        capped = max(0, min(int(limit), 5000))
        if capped == 0:
            return {"warnings": 0, "tasks": 0}
        pool = await self.connect()
        # 两个内存视图都从队尾取最近记录。按时间正序回填，同时保留派生送达状态需要的回执。
        warning_rows, _ = await self.search_warnings(WarningFilter(), limit=capped, offset=0)
        for warning in reversed(warning_rows):
            await self._read.warnings.put(warning)
        task_rows = await pool.fetch("SELECT * FROM standardized_task_units ORDER BY created_at DESC, task_unit_id DESC LIMIT $1", capped)
        await self._read.tasks.put_many([rows.task_from_row(row) for row in reversed(task_rows)])
        recent = await pool.fetch("SELECT * FROM telemetry_readings ORDER BY observed_at DESC, ingested_at DESC, id DESC LIMIT $1", capped)
        heads = await pool.fetch(
            """SELECT * FROM (SELECT DISTINCT ON (station_id, metric) * FROM telemetry_readings
               WHERE source <> 'simulator' AND source = ANY($1::text[])
               ORDER BY station_id, metric, observed_at DESC, ingested_at DESC, id DESC) head
               ORDER BY observed_at DESC, ingested_at DESC, id DESC LIMIT 50000""",
            list(FIELD_OBSERVATION_SOURCES),
        )
        unique = {r["id"]: r for r in [*recent, *heads]}
        await self._read.telemetry.add(
            rows.telemetry_from_row(row) for row in sorted(unique.values(), key=lambda r: (r["observed_at"], r["ingested_at"], r["id"]))
        )
        return {"warnings": len(warning_rows), "tasks": len(task_rows), "telemetry": len(unique)}

    @property
    def dsn_target(self) -> str:
        return dsn_label(self._dsn)

    @property
    def safe_dsn(self) -> str:
        return redact_dsn(self._dsn)

    # ---------- 生命周期 ----------

    async def __aenter__(self) -> PostgresStore:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def connect(self, *, start_buffer: bool = True) -> Any:
        """建立连接池（惰性：只有真要落库时才连库）。已建则原样复用。

        驱动用 importlib 取：asyncpg 属于 pyproject 的 `[postgres]` 可选额外依赖，
        包级静态导入会让未装该额外的部署在 import aegis 时就失败。
        """
        if self._pool is not None:
            return self._pool
        asyncpg = importlib.import_module("asyncpg")

        # 先在一裸连接上把扩展与表建好，再建带编解码器初始化的池。
        # 顺序不能反：vector 类型不存在时 _init_connection 的 register_vector 会以
        # "unknown type: public.vector" 直接失败，而空库首次启动正是边缘站点必经路径。
        try:
            bootstrap = await asyncpg.connect(self._dsn)
            try:
                await apply_migrations(bootstrap)
                # 012 把 audit_ops 换成按月分区：跨月要补未来的月分区，超过保留期的
                # 月分区摘成冷归档表。两个函数都幂等，且只在连接池首次建立时跑一次。
                await bootstrap.execute("SELECT aegis_audit_ensure_partitions(0, 2)")
                await bootstrap.execute("SELECT aegis_audit_detach_expired($1)", self._audit_retention_months)
            finally:
                await bootstrap.close()
        except Exception as exc:
            self._connect_errors += 1
            raise ConnectionFailedError(f"库结构初始化失败：{self.dsn_target}", detail=describe(exc)) from exc

        try:
            self._pool = await asyncpg.create_pool(
                dsn=self._dsn,
                min_size=self._pool_min_size,
                max_size=self._pool_max_size,
                init=_init_connection,
                command_timeout=self._command_timeout,
            )
        except Exception as exc:
            self._connect_errors += 1
            raise ConnectionFailedError(f"连接池建立失败：{self.dsn_target}", detail=describe(exc)) from exc
        if start_buffer:
            self._buffer.start()
        log.info("持久层连接池已建立", extra={"target": self.dsn_target})
        return self._pool

    @property
    def connected(self) -> bool:
        return self._pool is not None

    @property
    def buffer_running(self) -> bool:
        return self._buffer.running

    def require_pool(self) -> Any:
        if self._pool is None:
            raise NotReadyError("连接池尚未建立：先 await store.connect()")
        return self._pool

    def acquire(self) -> Any:
        """借一条池内连接的异步上下文。读侧真库查询需要先 await store.connect()。"""
        return self.require_pool().acquire()

    async def migrate(self) -> list[str]:
        await self.connect()
        # 分区维护挂在 connect() 的 bootstrap 上（每次建池一次），这里只报"本次实际应用了哪些
        # 迁移文件"——运维台账与测试断言的口径不因维护动作改变。
        return await apply_migrations(self.require_pool(), directory=SQL_DIR)

    async def flush(self, *, timeout_ms: float | None = None) -> int:
        return await self._buffer.flush(timeout_ms=timeout_ms)

    async def close(self, *, grace_ms: float = 2_000.0) -> dict[str, object]:
        metrics = await self._buffer.close(grace_ms=grace_ms)
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()
        return metrics

    # ---------- 写面 ----------

    def enqueue_mapped(
        self,
        kind: str,
        items: Sequence[Any],
        mapper: Callable[[Any], Any],
        *,
        receipt: WriteReceipt | None = None,
    ) -> int:
        """映射 + 入队。映射失败按丢弃计数而不抛出：一条脏数据不得打断预警链路。"""
        params: list[Any] = []
        for item in items:
            try:
                params.append(mapper(item))
            except MappingError as exc:
                self._mapping_rejected += 1
                log.warning("映射被拒，按丢弃计数", extra={"kind": kind, "error": exc.message, "detail": exc.detail})
        return self._buffer.submit(kind, params, receipt=receipt)

    async def record_chain(self, result: ChainResult) -> None:
        """与内存实现同序：任务 -> 预警 -> 链路，读模型即时可见，落库交后台。"""
        if result.task_units:
            await self.tasks.put_many(result.task_units)
        if result.warning is not None:
            await self.warnings.put(result.warning)
        await self._read.chains.add(result)
        self.enqueue_mapped(KIND_CHAIN, [result], lambda item: rows.chain_row(item, finished_at=utc_now()))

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
        """站点是维表：由接入/运维侧显式写入，不在热路径上，故直接 await 让失败可见。"""
        params = rows.station_params(station_id, region_code, lon, lat, name_zh=name_zh, hazard_focus=hazard_focus, elevation_m=elevation_m)
        async with self.acquire() as conn:
            await conn.execute(SQL_STATION_UPSERT, *params)

    async def upsert_site_profile(self, profile: SiteProfile) -> None:
        """画像由导入命令显式写入，不在热路径：直接 await 让失败可见；成功后再更新读视图。"""
        params = rows.site_profile_params(profile)
        async with self.acquire() as conn:
            await conn.execute(SQL_SITE_PROFILE_UPSERT, *params)
        await self._read.upsert_site_profile(profile)

    async def get_site_profile(self, region_code: str) -> SiteProfile | None:
        """单条画像：库可达时以库为准；库不可达退回读视图（画像不该因一次抖动变成 404）。"""
        if self.connected:
            try:
                async with self.acquire() as conn:
                    record = await conn.fetchrow(f"SELECT * FROM {SITE_PROFILES_TABLE} WHERE region_code = $1", region_code)
            except Exception as exc:
                log.warning("站点画像读取失败，退回读视图", extra={"region_code": region_code, "error": f"{type(exc).__name__}: {exc}"})
            else:
                return None if record is None else rows.site_profile_from_row(record)
        return await self._read.get_site_profile(region_code)

    async def list_site_profiles(self, *, region_code: str | None = None, limit: int = 200) -> list[SiteProfile]:
        if limit <= 0:
            raise ValueError("limit 必须为正")
        if self.connected:
            try:
                async with self.acquire() as conn:
                    if region_code is None:
                        fetched = await conn.fetch(f"SELECT * FROM {SITE_PROFILES_TABLE} ORDER BY region_code LIMIT $1", int(limit))
                    else:
                        fetched = await conn.fetch(
                            f"SELECT * FROM {SITE_PROFILES_TABLE} WHERE region_code = $1 ORDER BY region_code LIMIT $2",
                            region_code,
                            int(limit),
                        )
            except Exception as exc:
                log.warning("站点画像清单读取失败，退回读视图", extra={"error": f"{type(exc).__name__}: {exc}"})
            else:
                return [rows.site_profile_from_row(record) for record in fetched]
        return await self._read.list_site_profiles(region_code=region_code, limit=limit)

    async def save_field_report(self, report: FieldReport) -> None:
        """现场信息台账写入：直接 await 让失败可见；成功后再更新读视图。"""
        params = rows.field_report_params(report)
        async with self.acquire() as conn:
            await conn.execute(SQL_FIELD_REPORT_UPSERT, *params)
        await self._read.save_field_report(report)

    async def get_field_report(self, report_id: str) -> FieldReport | None:
        if self.connected:
            try:
                async with self.acquire() as conn:
                    record = await conn.fetchrow(f"SELECT * FROM {FIELD_REPORTS_TABLE} WHERE report_id = $1", report_id)
            except Exception as exc:
                log.warning("现场信息读取失败，退回读视图", extra={"report_id": report_id, "error": f"{type(exc).__name__}: {exc}"})
            else:
                return None if record is None else rows.field_report_from_row(record)
        return await self._read.get_field_report(report_id)

    async def list_field_reports(self, *, limit: int = 50, region_code: str | None = None) -> list[FieldReport]:
        if limit <= 0:
            raise ValueError("limit 必须为正")
        if self.connected:
            try:
                async with self.acquire() as conn:
                    if region_code is None:
                        fetched = await conn.fetch(
                            f"SELECT * FROM {FIELD_REPORTS_TABLE} ORDER BY created_at DESC, report_id DESC LIMIT $1",
                            int(limit),
                        )
                    else:
                        fetched = await conn.fetch(
                            f"SELECT * FROM {FIELD_REPORTS_TABLE} WHERE region_code = $1 ORDER BY created_at DESC, report_id DESC LIMIT $2",
                            region_code,
                            int(limit),
                        )
            except Exception as exc:
                log.warning("现场信息清单读取失败，退回读视图", extra={"error": f"{type(exc).__name__}: {exc}"})
            else:
                return [rows.field_report_from_row(record) for record in fetched]
        return await self._read.list_field_reports(limit=limit, region_code=region_code)

    async def add_field_report_supplement(self, supplement: FieldReportSupplement) -> None:
        """补充信息追加：存在性、幂等与单条上限在库侧一次判清，再同步读视图。"""
        params = rows.field_report_supplement_params(supplement)
        async with self.acquire() as conn, conn.transaction():
            exists = await conn.fetchval(f"SELECT 1 FROM {FIELD_REPORTS_TABLE} WHERE report_id = $1", supplement.report_id)
            if not exists:
                raise LookupError(supplement.report_id)
            duplicate = await conn.fetchval(
                f"SELECT 1 FROM {FIELD_REPORT_SUPPLEMENTS_TABLE} WHERE supplement_id = $1", supplement.supplement_id
            )
            if not duplicate:
                count = await conn.fetchval(
                    f"SELECT count(*) FROM {FIELD_REPORT_SUPPLEMENTS_TABLE} WHERE report_id = $1", supplement.report_id
                )
                if int(count or 0) >= MAX_FIELD_REPORT_SUPPLEMENTS:
                    raise ValueError(f"单条上报的补充上限为 {MAX_FIELD_REPORT_SUPPLEMENTS} 条")
                await conn.execute(SQL_FIELD_REPORT_SUPPLEMENT_IGNORE, *params)
        # 读视图里没有这条上报（进程重启后未回填）：库才是事实源，读路径仍以库为准。
        with suppress(LookupError):
            await self._read.add_field_report_supplement(supplement)

    async def list_field_report_supplements(self, report_id: str) -> list[FieldReportSupplement]:
        if self.connected:
            try:
                async with self.acquire() as conn:
                    fetched = await conn.fetch(
                        f"SELECT * FROM {FIELD_REPORT_SUPPLEMENTS_TABLE} WHERE report_id = $1 ORDER BY created_at, supplement_id",
                        report_id,
                    )
            except Exception as exc:
                log.warning("现场信息补充读取失败，退回读视图", extra={"report_id": report_id, "error": f"{type(exc).__name__}: {exc}"})
            else:
                return [rows.field_report_supplement_from_row(record) for record in fetched]
        return await self._read.list_field_report_supplements(report_id)

    async def field_report_supplement_map(self, report_ids: Sequence[str]) -> dict[str, list[FieldReportSupplement]]:
        ids = list(dict.fromkeys(str(report_id) for report_id in report_ids if report_id))
        if not ids:
            return {}
        if self.connected:
            try:
                async with self.acquire() as conn:
                    fetched = await conn.fetch(
                        f"SELECT * FROM {FIELD_REPORT_SUPPLEMENTS_TABLE} WHERE report_id = ANY($1::text[]) "
                        "ORDER BY report_id, created_at, supplement_id",
                        ids,
                    )
            except Exception as exc:
                log.warning("现场信息补充批量读取失败，退回读视图", extra={"error": f"{type(exc).__name__}: {exc}"})
            else:
                grouped: dict[str, list[FieldReportSupplement]] = {}
                for record in fetched:
                    grouped.setdefault(str(record["report_id"]), []).append(rows.field_report_supplement_from_row(record))
                return grouped
        return await self._read.field_report_supplement_map(ids)

    async def update_task_embedding(self, task_unit_id: str, embedding: Sequence[float], *, model: str) -> None:
        """向量回填由检索模块离线调用，不经写缓冲：回填失败必须让调用方看见。

        维度/非有限值改抛 VectorEmbeddingError，与 vectors.search_top_k 的读侧同一口径：
        调用方只需处理一种"这个向量不可用"的错误，恢复动作都是换模型而不是重查。
        """
        try:
            params = rows.task_embedding_params(task_unit_id, embedding, model=model)
        except MappingError as exc:
            raise VectorEmbeddingError(exc.message, detail=exc.detail) from exc
        async with self.acquire() as conn:
            await conn.execute(SQL_TASK_EMBEDDING, *params)

    # ---------- 真库读面（读模型之外的补充查询） ----------

    async def load_warning(self, warning_id: str) -> WarningRecord | None:
        async with self.acquire() as conn:
            row = await conn.fetchrow(f"SELECT * FROM {WARNINGS_TABLE} WHERE warning_id = $1", warning_id)
            if row is None:
                return None
            receipts = await conn.fetch(f"SELECT * FROM {RECEIPTS_TABLE} WHERE warning_id = $1 ORDER BY attempted_at", warning_id)
            return rows.warning_from_row(row, list(receipts))

    async def warning_regions(self) -> list[str]:
        async with self.acquire() as conn:
            records = await conn.fetch("SELECT DISTINCT unnest(region_codes) AS code FROM warnings ORDER BY code")
        return [record["code"] for record in records if record["code"]]

    async def warning_sources(self, records: Sequence[WarningRecord]) -> dict[str, OverviewSource]:
        if not records:
            return {}
        async with self.acquire() as conn:
            origins = await conn.fetch(
                f"""SELECT w.warning_id, ({alerts.SOURCE_SQL}) AS scope
                    FROM unnest($1::text[], $2::text[], $3::text[]) AS w(warning_id,trace_id,event_id)
                    LEFT JOIN assistant_alerts a ON a.warning_id=w.warning_id
                    LEFT JOIN chain_runs c ON c.trace_id=w.trace_id AND c.event_id=w.event_id""",
                [r.warning_id for r in records],
                [r.trace_id for r in records],
                [r.event_id for r in records],
            )
        return {row["warning_id"]: row["scope"] for row in origins}

    async def search_warnings(self, filters: WarningFilter, *, limit: int, offset: int) -> tuple[list[WarningRecord], int]:
        clauses = f"""FROM warnings w
            LEFT JOIN assistant_alerts a ON a.warning_id=w.warning_id
            LEFT JOIN chain_runs c ON c.trace_id=w.trace_id AND c.event_id=w.event_id
            WHERE ($1::text IS NULL OR $1 = ANY(w.region_codes))
              AND ($2::text IS NULL OR w.hazard_type = $2)
              AND ($3::smallint IS NULL OR w.risk_level = $3)
              AND ($4::text IS NULL OR $4 = ANY(w.channels))
              AND ($5::text = '' OR strpos(lower(concat_ws(' ', w.warning_id, w.title_zh,
                    w.hazard_type, array_to_string(w.region_codes, ' '))), lower($5)) > 0)
              AND ($6::boolean IS NULL OR (w.released_at IS NOT NULL) = $6)
              AND ($7::text IS NULL OR w.status = $7)
              AND ($8::text IS NULL OR ({alerts.SOURCE_SQL}) = $8)
              AND ($9::timestamptz IS NULL OR w.generated_at >= $9)
              AND ($10::timestamptz IS NULL OR w.generated_at < $10)
        """
        args = (
            filters.region_code,
            filters.hazard_type,
            filters.risk_level,
            filters.channel,
            filters.search,
            filters.released,
            filters.status,
            filters.source,
            filters.since,
            filters.until,
        )
        async with self.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
            total = await conn.fetchval(f"SELECT count(*) {clauses}", *args)
            page = await conn.fetch(
                f"SELECT w.* {clauses} ORDER BY w.generated_at DESC, w.warning_id DESC LIMIT $11 OFFSET $12",
                *args,
                limit,
                offset,
            )
            attempts = (
                await conn.fetch(
                    "SELECT * FROM warning_receipts WHERE warning_id = ANY($1::text[]) ORDER BY attempted_at",
                    [row["warning_id"] for row in page],
                )
                if page
                else []
            )
        by_warning: dict[str, list[Any]] = {}
        for attempt in attempts:
            by_warning.setdefault(attempt["warning_id"], []).append(attempt)
        return [rows.warning_from_row(row, by_warning.get(row["warning_id"], [])) for row in page], int(total)

    async def overview_warnings(self, region_code: str | None, limit: int) -> list[WarningRecord]:
        # Prioritize active field warnings in the full ledger, including cold rows
        # outside the startup cache. Keep unflushed local revisions visible too.
        async with self.acquire() as conn:
            page = await conn.fetch(
                f"""SELECT w.* FROM warnings w
                    LEFT JOIN assistant_alerts a ON a.warning_id=w.warning_id
                    LEFT JOIN chain_runs c ON c.trace_id=w.trace_id AND c.event_id=w.event_id
                    WHERE ($1::text IS NULL OR $1 = ANY(w.region_codes))
                    ORDER BY (w.released_at IS NOT NULL AND w.revoked_at IS NULL
                              AND ({alerts.SOURCE_SQL})='field') DESC,
                             coalesce(w.released_at,w.generated_at) DESC, w.warning_id DESC LIMIT $2""",
                region_code,
                limit,
            )
            attempts = (
                await conn.fetch(
                    "SELECT * FROM warning_receipts WHERE warning_id = ANY($1::text[]) ORDER BY attempted_at",
                    [item["warning_id"] for item in page],
                )
                if page
                else []
            )
        grouped: dict[str, list[Any]] = {}
        for attempt in attempts:
            grouped.setdefault(attempt["warning_id"], []).append(attempt)
        candidates = {item["warning_id"]: rows.warning_from_row(item, grouped.get(item["warning_id"], [])) for item in page}
        for record in await self._read.overview_warnings(region_code, limit):
            candidates[record.warning_id] = record
        return sorted(candidates.values(), key=lambda r: (rows.to_moment(r.released_at or r.generated_at), r.warning_id), reverse=True)

    async def recent_risks(self, *, region_code: str | None, limit: int) -> list[dict[str, Any]]:
        async with self.acquire() as conn:
            records = await conn.fetch(
                f"""
                SELECT runs.*, kinds.scope
                FROM (VALUES ('field'), ('drill'), ('unverified')) AS kinds(scope)
                CROSS JOIN LATERAL (
                    SELECT c.trace_id, c.risk, c.warning_id, c.degradations, c.finished_at
                    FROM chain_runs c
                    LEFT JOIN assistant_alerts a USING (warning_id)
                    WHERE c.risk IS NOT NULL
                      AND ($1::text IS NULL OR c.risk ->> 'region_code' = $1)
                      AND ({alerts.SOURCE_SQL}) = kinds.scope
                    ORDER BY c.finished_at DESC, c.trace_id DESC
                    LIMIT $2
                ) AS runs
                ORDER BY runs.finished_at DESC, runs.trace_id DESC
                """,
                region_code,
                limit,
            )
        return [dict(record) for record in records]

    async def waiting_counts(self, refs: Mapping[WaitingRef, int]) -> dict[OverviewSource, int]:
        """The workflow engine owns live waits. Send only unique keys, never fetch the history for a count."""
        counts = dict.fromkeys(OVERVIEW_SOURCES, 0)
        lookups = []
        for ref, n in refs.items():
            if not ref.event_id or ref.replay:
                counts[ref.source({})] += n
            else:
                lookups.append(ref)
        if not lookups:
            return counts
        local = await self._read.overview_chains(list({ref.trace_id for ref in lookups}))
        active = [local.get((ref.trace_id, ref.event_id), {}) for ref in lookups]
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT CASE WHEN coalesce(k.local_scope, c.source_scope) = 'replay' THEN 'replay'
                            WHEN k.drill OR a.drill THEN 'drill'
                            ELSE coalesce(k.local_scope, c.source_scope, 'unverified') END AS scope,
                       sum(k.total)::bigint AS total
                FROM unnest($1::text[], $2::text[], $3::boolean[], $4::text[], $5::bigint[])
                    AS k(trace_id, event_id, drill, local_scope, total)
                LEFT JOIN chain_runs c ON (c.trace_id, c.event_id) = (k.trace_id, k.event_id)
                LEFT JOIN assistant_alerts a ON a.warning_id = c.warning_id
                GROUP BY 1
                """,
                [ref.trace_id for ref in lookups],
                [ref.event_id for ref in lookups],
                [ref.drill or bool(chain.get("drill")) for ref, chain in zip(lookups, active, strict=True)],
                [chain.get("source_scope") for chain in active],
                [refs[ref] for ref in lookups],
            )
        for row in rows:
            counts[row["scope"]] += row["total"]
        return counts

    async def overview_assignments(self, operator: str, limit: int) -> list[dict[str, Any]]:
        # Count tasks before the preview limit, not alerts. One destination per warning.
        async with self.acquire() as conn:
            rows = await conn.fetch(
                f"""
                WITH assigned AS (
                    SELECT s.warning_id, count(*) AS amount, max(t.updated_at) AS updated_at
                    FROM handling_tasks t JOIN handling_spaces s USING (space_id)
                    WHERE s.status = 'open' AND t.assignee = $1 AND t.status IN ('pending', 'claimed', 'in_progress')
                    GROUP BY s.warning_id
                ), classified AS (
                    SELECT g.*, w.title_zh AS title, ({alerts.SOURCE_SQL}) AS scope
                    FROM assigned g LEFT JOIN warnings w USING (warning_id)
                    LEFT JOIN assistant_alerts a ON a.warning_id = g.warning_id
                    LEFT JOIN chain_runs c ON c.trace_id = w.trace_id AND c.event_id = w.event_id
                ), ranked AS (
                    SELECT *, sum(amount) OVER (PARTITION BY scope)::bigint AS total,
                           row_number() OVER (PARTITION BY scope ORDER BY updated_at DESC, warning_id DESC) AS rn
                    FROM classified
                )
                SELECT * FROM ranked WHERE rn <= $2 ORDER BY updated_at DESC, warning_id DESC
                """,
                operator,
                limit,
            )
        return [dict(row) for row in rows]

    async def overview_chains(self, traces: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        if not traces:
            return {}
        async with self.acquire() as conn:
            records = await conn.fetch(
                """
                SELECT c.trace_id, c.event_id, c.source_scope, a.drill
                FROM chain_runs c LEFT JOIN assistant_alerts a USING (warning_id)
                WHERE c.trace_id = ANY($1::text[])
                """,
                traces,
            )
        by_key = {(row["trace_id"], row["event_id"]): dict(row) for row in records}
        for key, chain in (await self._read.overview_chains(traces)).items():
            stored = by_key.get(key, {})
            by_key[key] = {**stored, **chain, "drill": stored.get("drill") or chain.get("drill")}
        return by_key

    async def load_tasks_by_event(self, event_id: str) -> list[StandardizedTaskUnit]:
        async with self.acquire() as conn:
            fetched = await conn.fetch(f"SELECT * FROM {TASKS_TABLE} WHERE event_id = $1 ORDER BY created_at, task_unit_id", event_id)
        tasks = {record["task_unit_id"]: rows.task_from_row(record) for record in fetched}
        tasks.update((unit.task_unit_id, unit) for unit in self.tasks.by_event(event_id))
        return list(tasks.values())

    async def load_task_units(
        self, *, task_id: str | None = None, region_code: str | None = None, limit: int = 20
    ) -> list[StandardizedTaskUnit]:
        """按业务编号或区划查询归档任务，不依赖启动时回填的数量。"""
        async with self.acquire() as conn:
            fetched = await conn.fetch(
                """SELECT * FROM standardized_task_units
                   WHERE ($1::text IS NULL OR task_unit_id = $1) AND ($2::text IS NULL OR region_code = $2)
                   ORDER BY created_at DESC, task_unit_id DESC LIMIT $3""",
                task_id,
                region_code,
                max(1, min(limit, 100)),
            )
        return [rows.task_from_row(row) for row in fetched]

    async def load_scoped_tasks(
        self,
        *,
        task_id: str | None = None,
        region_code: str | None = None,
        limit: int = 20,
        source: OverviewSource | None = None,
        hazard_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[tuple[StandardizedTaskUnit, OverviewSource]]:
        # 保留缺关联的任务为来源待核实。只从产出该任务的链路取来源，避免同一事件重跑后串到别的任务。
        async with self.acquire() as conn:
            fetched = await conn.fetch(
                f"""WITH origins AS (
                        SELECT DISTINCT ON (r.event_id, u.task_unit_id)
                            r.event_id, u.task_unit_id, r.source_scope, r.warning_id
                        FROM chain_runs r
                        CROSS JOIN LATERAL unnest(r.task_unit_ids) AS u(task_unit_id)
                        WHERE $1::text IS NULL OR u.task_unit_id = $1
                        ORDER BY r.event_id, u.task_unit_id, r.finished_at DESC, r.trace_id DESC
                    )
                    SELECT t.*, ({alerts.SOURCE_SQL}) AS scope FROM standardized_task_units t
                    LEFT JOIN origins c USING (event_id, task_unit_id)
                    LEFT JOIN assistant_alerts a USING (warning_id)
                    WHERE ($1::text IS NULL OR t.task_unit_id=$1)
                      AND ($2::text IS NULL OR t.region_code=$2)
                      AND ($3::text IS NULL OR t.hazard_type=$3)
                      AND ($4::timestamptz IS NULL OR t.created_at >= $4)
                      AND ($5::timestamptz IS NULL OR t.created_at < $5)
                      AND ($6::text IS NULL OR ({alerts.SOURCE_SQL})=$6)
                    ORDER BY t.created_at DESC, t.task_unit_id DESC LIMIT $7""",
                task_id,
                region_code,
                hazard_type,
                since,
                until,
                source,
                max(1, min(limit, 100)),
            )
        return [(rows.task_from_row(row), row["scope"]) for row in fetched]

    async def read_chain_runs(
        self,
        *,
        limit: int,
        region_code: str | None = None,
        trace_id: str | None = None,
        event_ids: list[str] | None = None,
        source: OverviewSource | None = None,
        hazard_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """按需只读台账，含演练标志。列表及批量关联只读摘要，单次解读才加载阶段详情。"""
        async with self.acquire() as conn:
            records = await conn.fetch(
                f"""
                SELECT c.trace_id, c.event_id, c.ok, c.acted, c.risk, c.warning_id, a.drill, c.source_scope,
                       c.finished_at, c.degradations, c.task_unit_ids AS task_units,
                       CASE WHEN $5 THEN c.stages END AS stages, CASE WHEN $5 THEN c.errors END AS errors
                FROM chain_runs c LEFT JOIN assistant_alerts a USING (warning_id)
                WHERE ($1::text IS NULL OR c.risk ->> 'region_code' = $1)
                  AND ($2::text IS NULL OR c.trace_id = $2)
                  AND ($3::text[] IS NULL OR c.event_id = ANY($3))
                  AND ($6::text IS NULL OR ({alerts.SOURCE_SQL}) = $6)
                  AND ($7::text IS NULL OR c.risk ->> 'hazard_type' = $7)
                  AND ($8::timestamptz IS NULL OR c.finished_at >= $8)
                  AND ($9::timestamptz IS NULL OR c.finished_at < $9)
                ORDER BY c.finished_at DESC, c.trace_id DESC, c.event_id DESC LIMIT $4
                """,
                region_code,
                trace_id,
                event_ids,
                max(1, min(limit, 100)),
                limit == 1 and (trace_id is not None or bool(event_ids)),
                source,
                hazard_type,
                since,
                until,
            )
        saved = [{**dict(row), "finished_at": row["finished_at"].isoformat()} for row in records]
        if not self._read.chains or source is not None:
            # 来源筛选涉及 PG 的演练标志。未经持久层核实的热视图行不可混入现场结果。
            return saved
        # 数据入队到批量提交之间仍应能查到刚结束的链路。已持久化的同一行保留 DB 来源与时间。
        current = await self._read.read_chain_runs(
            limit=limit,
            region_code=region_code,
            trace_id=trace_id,
            event_ids=event_ids,
            hazard_type=hazard_type,
            since=since,
            until=until,
        )
        seen = {(row["trace_id"], row["event_id"]) for row in saved}
        for item in current:
            if (item["trace_id"], item["event_id"]) not in seen:
                saved.append(item)
        saved.sort(key=lambda row: (rows.to_moment(row["finished_at"]), row["trace_id"], row["event_id"]), reverse=True)
        return saved[:limit]

    async def load_chain_audit(self, trace_id: str) -> list[dict[str, Any]]:
        """链路审计直读面：按 trace 取回库里的台账行（含各段的模型与 Prompt 凭证）。

        这条读面存在的理由是**重启之后仍然查得到**：`chains` 那个读视图是进程内的
        （见 `postgres.py` 的 `chains` 文档与待修缺陷"读视图不回填"），而台账是只追加的。
        这里只回原始 dict，不反序列化成 `ChainResult`——那张对象的载荷含服务层类型，
        持久层反向导入服务层正是 002_schema 表禁止的事。
        """
        async with self.acquire() as conn:
            fetched = await conn.fetch(
                f"SELECT trace_id, event_id, ok, acted, stages, risk, warning_id, errors, degradations, finished_at"
                f" FROM {CHAINS_TABLE} WHERE trace_id = $1 ORDER BY finished_at",
                trace_id,
            )
        return [dict(record) for record in fetched]

    async def save_workflow_definition(self, definition: WorkflowDef) -> None:
        async with self.acquire() as conn:
            await conn.execute(SQL_WF_DEF_UPSERT, *rows.workflow_def_params(definition))

    async def load_workflow_definitions(self, *, name: str | None = None, limit: int = 50) -> list[WorkflowDef]:
        if limit <= 0:
            raise QueryFailedError("limit 必须为正", detail={"limit": limit})
        sql = f"SELECT * FROM {WF_DEF_TABLE}"
        args: list[Any] = []
        if name:
            args.append(name)
            sql += " WHERE name = $1"
        args.append(limit)
        sql += f" ORDER BY name, version DESC LIMIT ${len(args)}"
        async with self.acquire() as conn:
            return [rows.workflow_def_from_row(record) for record in await conn.fetch(sql, *args)]

    async def save_workflow_instance(self, instance: WorkflowInstance) -> None:
        """实例与其节点态同事务直写：跨表 FK 要求两者一起落库，不能一半成功。"""
        instance_params = rows.workflow_instance_params(instance)
        node_params = [rows.node_state_params(instance.instance_id, run) for run in instance.nodes.values()]
        async with self.acquire() as conn, conn.transaction():
            await conn.execute(SQL_WF_INSTANCE_UPSERT, *instance_params)
            if node_params:
                await conn.executemany(SQL_NODE_STATE_UPSERT, node_params)

    async def load_workflow_instance(self, instance_id: str) -> WorkflowInstance | None:
        async with self.acquire() as conn:
            row = await conn.fetchrow(f"SELECT * FROM {WF_INSTANCE_TABLE} WHERE instance_id = $1", instance_id)
            if row is None:
                return None
            states = await conn.fetch(f"SELECT * FROM {WF_NODE_TABLE} WHERE instance_id = $1 ORDER BY node_id", instance_id)
            return rows.workflow_instance_from_row(row, list(states))

    async def load_workflow_instances(self, instance_ids: Sequence[str]) -> dict[str, WorkflowInstance]:
        """批量取实例（含节点态）：现场信息清单一次读回多条核签单，避免逐条往返。"""
        ids = list(dict.fromkeys(str(instance_id) for instance_id in instance_ids if instance_id))
        if not ids:
            return {}
        async with self.acquire() as conn:
            instance_rows = await conn.fetch(f"SELECT * FROM {WF_INSTANCE_TABLE} WHERE instance_id = ANY($1::text[])", ids)
            state_rows = await conn.fetch(
                f"SELECT * FROM {WF_NODE_TABLE} WHERE instance_id = ANY($1::text[]) ORDER BY instance_id, node_id", ids
            )
        by_instance: dict[str, list[Mapping[str, Any]]] = {}
        for state in state_rows:
            by_instance.setdefault(str(state["instance_id"]), []).append(state)
        return {
            str(row["instance_id"]): rows.workflow_instance_from_row(row, by_instance.get(str(row["instance_id"]), []))
            for row in instance_rows
        }

    async def load_open_workflow_instances(self, *, limit: int = 1_000) -> list[InstanceCheckpoint]:
        """启动恢复的读面：只取 running/waiting 的实例现场，按创建时间升序（先起先恢复）。

        快照坏掉的行不在这里抛：一张读不出来的图若继续以 running 留在库里，每次重启都会
        重新出现一遍。就地标成 failed 并写清原因，让它变成值班面上一条可见的终态事实。
        """
        if limit <= 0:
            raise QueryFailedError("limit 必须为正", detail={"limit": limit})
        async with self.acquire() as conn:
            records = await conn.fetch(
                f"SELECT * FROM {WF_INSTANCE_TABLE} WHERE status IN ('running', 'waiting') ORDER BY created_at, instance_id LIMIT $1",
                limit,
            )
            if not records:
                return []
            ids = [record["instance_id"] for record in records]
            states = await conn.fetch(
                f"SELECT * FROM {WF_NODE_TABLE} WHERE instance_id = ANY($1::text[]) ORDER BY instance_id, node_id",
                ids,
            )
            grouped: dict[str, list[Any]] = {}
            for state in states:
                grouped.setdefault(str(state["instance_id"]), []).append(state)

            checkpoints: list[InstanceCheckpoint] = []
            for record in records:
                instance_id = str(record["instance_id"])
                try:
                    checkpoints.append(rows.workflow_checkpoint_from_row(record, grouped.get(instance_id, [])))
                except MappingError as exc:
                    reason = f"恢复失败：持久化快照无法解析（{exc.message}），未自动续跑"
                    await conn.execute(
                        f"UPDATE {WF_INSTANCE_TABLE} SET status = 'failed', error = $2,"
                        f" finished_at = COALESCE(finished_at, now()) WHERE instance_id = $1",
                        instance_id,
                        reason,
                    )
                    log.warning("实例快照无法恢复，已标记失败", extra={"instance_id": instance_id, "error": exc.message})
            return checkpoints

    async def search_similar_tasks(
        self,
        embedding: Sequence[float],
        *,
        k: int = 10,
        hazard_type: str | None = None,
        region_code: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[vectors.VectorHit]:
        async with self.acquire() as conn:
            return await vectors.search_top_k(
                conn, embedding, k=k, hazard_type=hazard_type, region_code=region_code, since=since, until=until
            )

    async def stations_within(self, *, lon: float, lat: float, radius_m: float, limit: int = 50) -> list[dict[str, Any]]:
        async with self.acquire() as conn:
            return await geo.stations_within(conn, lon=lon, lat=lat, radius_m=radius_m, limit=limit)

    async def put_warning_labels(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """导入现场真值标注（按 case_id 幂等）。

        刻意走借连接直写而不是有界写缓冲：回放是离线路径，导入结果必须立即可见，
        否则"刚导入就回放"会算出一份看着像真的旧数字。
        """
        await self.connect()
        async with self.acquire() as conn:
            return await accuracy.put_labels(conn, rows)

    async def labelled_case_ids(self, case_ids: Sequence[str]) -> set[str]:
        """这批 `case_id` 里哪些已经有人签过真值标注（待办清单据此说"已消解"）。

        空入参直接回空集，不下 SQL：`= ANY('{}')` 需要显式类型注解，为一条不会发生的路径
        写特例不如把短路放在这里。超过 `MAX_CASE_LOOKUP` 也拒绝——清单页拉全库标注
        比慢查询更糟，它会把"这一条签过没有"变成一次内存爆炸。
        """
        ids = [str(case_id) for case_id in case_ids if case_id is not None and str(case_id)]
        if not ids:
            return set()
        if len(ids) > accuracy.MAX_CASE_LOOKUP:
            raise accuracy.AccuracyArgumentError(f"一次最多查 {accuracy.MAX_CASE_LOOKUP} 个 case_id", detail={"requested": len(ids)})
        await self.connect()
        async with self.acquire() as conn:
            rows = await conn.fetch(accuracy.LABELLED_QUERY, ids)
            return {str(row["case_id"]) for row in rows}

    async def accuracy_replay_cases(
        self,
        *,
        since: datetime,
        until: datetime | None = None,
        window_seconds: int = accuracy.DEFAULT_WINDOW_SECONDS,
        region_code: str | None = None,
    ) -> list[Any]:
        """真值与已落库预警的配对结果；判定口径见 `persistence/replay.case_from_row`。"""
        await self.connect()
        async with self.acquire() as conn:
            return await accuracy.replay_rows(conn, since=since, until=until, window_seconds=window_seconds, region_code=region_code)

    async def trigger_rules(
        self,
        *,
        status: str = "active",
        hazard_type: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """规则库读路径（批次 C2）。

        与几何查询不同，这里**不退回读视图**：阈值是判据，读不到就是读不到，
        静默换成另一版等于在指挥员不知情的情况下改了预警等级。失败原样上抛，
        由装配层决定"沿用内置种子并留一行事实"。
        """
        from aegis.persistence import rulebook  # 同包模块；函数内导入，避免与 rows/accuracy 的加载顺序绕圈

        await self.connect()
        async with self.acquire() as conn:
            return await rulebook.fetch_rules(conn, status=status, hazard_type=hazard_type, limit=limit)

    async def put_threshold_suggestion(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """阈值建议入账，并**从库里读回**那一行（写进去的形状由库说了算）。"""
        from aegis.persistence import suggestions

        await self.connect()
        async with self.acquire() as conn:
            return await suggestions.put_suggestion(conn, row)

    async def threshold_suggestions(self, *, status: str = "pending_human_review", limit: int = 100) -> list[dict[str, Any]]:
        from aegis.persistence import suggestions

        await self.connect()
        async with self.acquire() as conn:
            return await suggestions.fetch_suggestions(conn, status=status, limit=limit)

    async def reject_threshold_suggestion(self, *, suggestion_id: str, decided_by: str, note: str = "") -> dict[str, Any]:
        """驳回也是留痕的一种：写明谁驳的、为什么，而不是把那一行从待确认清单里抹掉。"""
        from aegis.persistence import suggestions

        await self.connect()
        async with self.acquire() as conn, conn.transaction():
            await suggestions.require_pending(conn, suggestion_id)
            sql, params = suggestions.build_reject(suggestion_id=suggestion_id, decided_by=decided_by, note=note)
            decided = await suggestions.execute_decide(conn, sql, params, suggestion_id=suggestion_id)
            if decided is None:
                raise suggestions.SuggestionConflictError("驳回没有生效：这条建议已不是待确认状态", detail={"suggestion_id": suggestion_id})
            return decided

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
    ) -> dict[str, Any]:
        """人工确认 → 规则库新版本，与建议销账在**同一个事务**里（§3.5 后半截的落点）。

        事务顺序不是随手排的：先锁建议行（并发确认时后一个必须看见前一个改过的状态），
        再 `FOR UPDATE` 取当前 active 的规则行并按 `expected_version` 核对——
        核对不上就说明"提交者看到的现场"已经不是现场了，宁可拒绝这一票，
        也不能让一个人凭三周前看到的 v2 把别人刚改出来的 v5 覆盖掉。
        换阈值、退役旧版、插入新版、销账四步全成或全不成。
        """
        from aegis.persistence import suggestions

        signer = suggestions.check_signer(decided_by)
        await self.connect()
        async with self.acquire() as conn, conn.transaction():
            await suggestions.require_pending(conn, suggestion_id)
            active = await conn.fetchrow(suggestions.LOCK_ACTIVE_RULE, rule_id)
            if active is None:
                raise suggestions.SuggestionArgumentError(
                    f"规则 {rule_id} 没有生效版本：确认要写新版本，得先有当前生效的那一版", detail={"rule_id": rule_id}
                )
            if int(active["version"]) != int(expected_version):
                raise suggestions.SuggestionConflictError(
                    f"当前生效的是 v{active['version']}，不是提交时看到的 v{expected_version}：请重新对照后再确认",
                    detail={"rule_id": rule_id, "actual_version": int(active["version"])},
                )
            conditions = suggestions.parse_conditions(active["conditions"])
            new_conditions, before = suggestions.apply_threshold(conditions, metric=metric, threshold=threshold)
            statements = suggestions.build_decide_statements(
                suggestion_id=suggestion_id,
                decided_by=signer,
                note=note,
                active=dict(active),
                new_conditions=new_conditions,
                before=before,
                threshold=float(threshold),
            )
            for sql, params in statements:
                await conn.execute(sql, *params)
            decided = await suggestions.fetch_one(conn, suggestion_id)
            if decided is None:
                raise suggestions.SuggestionConflictError("确认后读不回这条建议", detail={"suggestion_id": suggestion_id})
            return decided

    async def list_stations(
        self, *, region_code: str | None = None, station_id: str | None = None, limit: int = 500
    ) -> list[dict[str, object]]:
        """站点清单：维表行（有名称与坐标）优先，再用"报过数但不在维表"的站点补齐。

        合并而不是二选一：维表由运维导入，遥测会自己冒出没登记过的站，只回一边必然对不上真实站数。
        维表缺坐标的站照样出现在清单里（坐标为 None），前端把它们列进"未定位"，
        这比按猜想的坐标把它们画上地图要好——错的坐标会被当成实测证据。
        库不可达时退回读视图：清单是只读事实，不该因一次网络抖动变成 503。
        """
        if limit <= 0:
            raise QueryFailedError("limit 必须为正", detail={"limit": limit})

        fetched: list[dict[str, Any]] = []
        if self.connected:
            try:
                async with self.acquire() as conn:
                    fetched = await geo.stations_list(conn, region_code=region_code, station_id=station_id, limit=limit)
            except Exception as exc:
                log.warning("站点维表读取失败，清单退回读视图", extra={"error": f"{type(exc).__name__}: {exc}"})
        return await self._merge_stations(fetched, region_code, station_id, limit)

    async def station_directory(self, *, region: str | None, research: bool, limit: int) -> tuple[list[dict], list[dict]]:
        geo.check_limit(limit)
        async with self.acquire() as conn:
            entries = await conn.fetch(geo.STATION_DIRECTORY, region, research, limit)
        stations = await self._merge_stations([r["station"] for r in entries if r["station"]], region, None, limit)
        return stations, [] if stations else sorted([r["reference"] for r in entries if r["reference"]], key=lambda r: r["record_id"])

    async def _merge_stations(
        self, fetched: list[dict], region_code: str | None, station_id: str | None, limit: int
    ) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        seen: set[str] = set()
        for record in fetched:
            registered_id = str(record["station_id"])
            seen.add(registered_id)
            rows.append(
                station_ledger_row(
                    registered_id,
                    str(record.get("region_code") or ""),
                    name_zh=str(record.get("name_zh") or ""),
                    hazard_focus=record.get("hazard_focus") or (),
                    elevation_m=record.get("elevation_m"),
                    lon=record.get("lon"),
                    lat=record.get("lat"),
                    geom=record.get("geom"),
                )
            )

        for row in await self._read.list_stations(region_code=region_code, station_id=station_id, limit=limit):
            if row["station_id"] not in seen:
                rows.append(row)
        # 两个来源各排各的序，拼起来就不是序；清单要能逐轮对账，必须按同一口径重排
        rows.sort(key=lambda row: str(row["station_id"]))
        return rows[:limit]

    async def stations_in_polygon(self, *, polygon_wkt: str, region_code: str | None = None) -> list[dict[str, Any]]:
        async with self.acquire() as conn:
            return await geo.stations_in_polygon(conn, polygon_wkt=polygon_wkt, region_code=region_code)

    async def hazard_trace_summary(
        self, *, polygon_wkt: str, since: datetime, until: datetime | None = None, hazard_type: str | None = None
    ) -> dict[str, Any]:
        async with self.acquire() as conn:
            return await geo.trace_summary(conn, polygon_wkt=polygon_wkt, since=since, until=until, hazard_type=hazard_type)

    # ---------- 观测（供 metrics 模块抓取） ----------

    @property
    def metrics(self) -> dict[str, object]:
        return {
            **self._buffer.metrics,
            "depth": self._buffer.depth,
            "capacity": self._buffer.capacity,
            "connected": self.connected,
            "connect_errors": self._connect_errors,
            "mapping_rejected": self._mapping_rejected,
        }

    @property
    def counters(self) -> Any:
        return self._buffer.counters

    # ---------- sink ----------

    async def _sink(self, batch: list[WriteRequest]) -> None:
        """一批写请求落库：单事务、按 kind 分组、组内 executemany 或 COPY。"""
        await self.connect()
        groups: dict[str, list[Any]] = {}
        for request in batch:
            groups.setdefault(request.kind, []).extend(request.rows)
        async with self.acquire() as conn, conn.transaction():
            for kind, payloads in groups.items():
                await _WRITERS[kind](conn, payloads)


async def _write_telemetry(conn: Any, payloads: list[Any]) -> None:
    for ddl in SQL_TELEMETRY_STAGING_DDL:
        await conn.execute(ddl)
    await conn.copy_records_to_table("_stg_telemetry", records=payloads, columns=rows.TELEMETRY_COLUMNS)
    await conn.execute(SQL_TELEMETRY_STAGED)


async def _write_tasks(conn: Any, payloads: list[Any]) -> None:
    await conn.executemany(SQL_TASK_UPSERT, payloads)


async def _write_warning(conn: Any, payloads: list[Any]) -> None:
    await conn.executemany(SQL_WARNING_UPSERT, [payload[0] for payload in payloads])
    receipts = [receipt for payload in payloads for receipt in payload[1]]
    if receipts:
        await conn.executemany(SQL_RECEIPT_IGNORE, receipts)


async def _write_chain(conn: Any, payloads: list[Any]) -> None:
    await conn.executemany(SQL_CHAIN_UPSERT, payloads)


async def _write_workflow_definition(conn: Any, payloads: list[Any]) -> None:
    await conn.executemany(SQL_WF_DEF_UPSERT, payloads)


async def _write_workflow_instance(conn: Any, payloads: list[Any]) -> None:
    for instance_params, node_params in payloads:
        await conn.execute(SQL_WF_INSTANCE_UPSERT, *instance_params)
        if node_params:
            await conn.executemany(SQL_NODE_STATE_UPSERT, node_params)


_WRITERS: dict[str, Callable[[Any, list[Any]], Any]] = {
    KIND_TELEMETRY: _write_telemetry,
    KIND_TASKS: _write_tasks,
    KIND_WARNING: _write_warning,
    KIND_CHAIN: _write_chain,
    KIND_WORKFLOW_DEF: _write_workflow_definition,
    KIND_WORKFLOW_INSTANCE: _write_workflow_instance,
}


async def _init_connection(conn: Any) -> None:
    """建连时的编解码器注册：pgvector 的 vector，以及 jsonb/json/geography 的文本口径。

    geography 只以 EWKT 文本进、以 SQL 侧 ST_* 函数出，解码器不解析二进制 EWKB ——
    本层从不把 geography 原样读回 Python。
    """
    # pgvector 随 numpy 一起被导入：动态导入既保持"可选额外依赖"的语义，也不把驱动类型拖进静态检查
    pgvector_asyncpg = importlib.import_module("pgvector.asyncpg")
    await pgvector_asyncpg.register_vector(conn)

    def _encode(value: object) -> str:
        return orjson.dumps(value).decode()

    for type_name in ("jsonb", "json"):
        await conn.set_type_codec(
            type_name,
            schema="pg_catalog",
            encoder=_encode,
            decoder=lambda text: orjson.loads(text),
            format="text",
        )
    await conn.set_type_codec("geography", schema="public", encoder=lambda text: text, decoder=lambda text: text, format="text")


async def apply_migrations(pool_or_conn: Any, *, directory: Path = SQL_DIR) -> list[str]:
    """按文件名序应用 DDL，返回本次实际应用的文件名；传池则自行借一条连接。

    每个脚本一个事务：DDL 失败整体回滚，不留半套表。
    刻意不用 CONCURRENTLY 建索引 —— 迁移在起服前跑完，此时没有流量可挡。
    """
    files = migration_files(directory)
    if not files:
        raise MigrationError("迁移目录为空", detail={"directory": str(directory)})
    if hasattr(pool_or_conn, "acquire"):
        async with pool_or_conn.acquire() as conn:
            return await _apply_migrations(conn, files)
    return await _apply_migrations(pool_or_conn, files)


async def _apply_migrations(conn: Any, files: Sequence[Path]) -> list[str]:
    await conn.execute(MIGRATIONS_TABLE)
    ledger = {record["name"]: record["checksum"] for record in await conn.fetch("SELECT name, checksum FROM schema_migrations")}
    applied: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        digest = checksum(text)
        recorded = ledger.get(path.name)
        if recorded is not None:
            if recorded != digest:
                raise MigrationError("已应用的迁移文件发生漂移", detail={"file": path.name, "expected": recorded, "actual": digest})
            continue
        async with conn.transaction():
            await conn.execute(text)
            await conn.execute("INSERT INTO schema_migrations (name, checksum) VALUES ($1, $2)", path.name, digest)
        applied.append(path.name)
    log.info("迁移完成" if applied else "无待应用迁移", extra={"applied": applied})
    return applied
