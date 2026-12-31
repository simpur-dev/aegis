"""Persistent workbench jobs and evidence receipts."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

from aegis.connectors.trace import HISTORY_LIMIT, RoundDetail
from aegis.integrations import archive_replay
from aegis.integrations.dataset_catalog import (
    ROOT,
    Asset,
    CleanSelection,
    DatasetError,
    Record,
    Step,
    ToolRun,
    catalog,
    digest,
    prepare,
    receipt,
    run_tool,
    selected_originals,
)
from aegis.integrations.dataset_lineage import assemble, read_lineage
from aegis.integrations.rain_evidence import RainWindow, read_window
from aegis.integrations.receipt_queue import ReceiptQueue
from aegis.retrieval.docs import KnowledgeDoc
from aegis.retrieval.port import IndexedRow, IndexFilter
from aegis.services.access import current_access

log = logging.getLogger(__name__)

_PUBLIC_JOB = """id,dataset_id,input_version,operation,requested_by,status,steps,result,error,
                 created_at,started_at,finished_at,input->'options' AS parameters"""
_ACTIVE = """SELECT a.*, v.rows_count, v.created_by AS processing_batch, v.metadata->'missing' AS missing,
             v.metadata->'coverage' AS coverage
             FROM dataset_active a JOIN dataset_versions v USING(dataset_id,version)
             WHERE NOT v.research_only OR $1"""
_INDEX_FROM = """FROM dataset_documents d JOIN dataset_active a USING(dataset_id,version,model_id)
                 JOIN dataset_versions v USING(dataset_id,version)
                 JOIN dataset_records r USING(dataset_id,version,record_id)
                 WHERE NOT v.research_only AND d.model_id=$2
                 AND ($3::text IS NULL OR r.record #>> '{original,hazard,type}'=$3
                      OR (r.record #> '{original,hazard_types}') ? $3)
                 AND ($4::text IS NULL OR r.region_code=$4)
                 AND ($5::timestamptz IS NULL OR r.occurred_at >= $5)
                 AND ($6::timestamptz IS NULL OR r.occurred_at <= $6)"""


class WorkbenchUnavailable(DatasetError):
    pass


class JobConflict(DatasetError):
    pass


class DatasetWorkbench:
    def __init__(self, store: Any = None, *, embedder: Any = None, root: Path = ROOT, research: bool = False) -> None:
        self._store = store
        directory = Path(os.environ.get("AEGIS_RECEIPT_DIR") or root / ".aegis" / "receipts")
        self.receipts = ReceiptQueue(store, directory)
        self.embedder = embedder
        self.root = root
        self.research = research
        self.assets: dict[str, Asset] = {}
        self._tool_slots = asyncio.Semaphore(2)
        self.unavailable = "内存模式：处理任务需要 PostgreSQL"
        self._memory_receipts: deque[dict[str, Any]] = deque(maxlen=300)
        self.replay: Callable[..., Awaitable[dict[str, Any]]] | None = None
        self.replay_report: Callable[..., Awaitable[dict[str, Any]]] | None = None

    @property
    def configured(self) -> bool:
        return self._store is not None

    @property
    def ready(self) -> bool:
        return not self.unavailable

    def status(self) -> dict[str, object]:
        """检索端口报告可用性。各数据集是否实际建好索引仍以版本台账为准。"""
        return {
            "backend": "pgvector",
            "ready": self.ready and self.embedder is not None,
            "model_id": getattr(self.embedder, "model_id", None),
            "reason": self.unavailable or ("未装配向量模型" if self.embedder is None else ""),
        }

    async def open(self) -> None:
        self.assets = await asyncio.to_thread(catalog, self.root)
        if self._store is None:
            return
        self.unavailable = "PostgreSQL 未连接，或数据工作台迁移尚未应用"
        await self._check_connection()
        await self.receipts.retry(ready=self.ready)

    async def _check_connection(self) -> None:
        try:
            async with asyncio.timeout(5):
                if not self._store.connected:
                    await self._store.connect()
                async with self._store.acquire() as conn:
                    ready = await conn.fetchval(
                        """SELECT to_regclass('dataset_telemetry_rounds') IS NOT NULL AND EXISTS (
                            SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('dataset_consumption')
                            AND attname='receipt_key' AND NOT attisdropped)"""
                    )
                if ready:
                    self.unavailable = ""
        except Exception:
            log.warning("数据工作台连接检查失败", exc_info=True)

    async def maintain(self) -> None:
        while True:
            await asyncio.sleep(5)
            if not self.ready:
                await self._check_connection()
            await self.receipts.retry(ready=self.ready)

    def asset(self, dataset_id: str) -> Asset:
        return self.assets[dataset_id]

    def _require_pool(self) -> Any:
        if not self.ready:
            raise WorkbenchUnavailable(self.unavailable)
        return self._store.acquire()

    async def list_assets(self) -> dict[str, Any]:
        active = {}
        unavailable = self.unavailable
        if self.ready:
            try:
                async with self._store.acquire() as conn:
                    active = {row["dataset_id"]: dict(row) for row in await conn.fetch(_ACTIVE, self.research)}
            except Exception:
                log.warning("数据库暂不可读取，数据目录继续提供文件登记", exc_info=True)
                unavailable = "PostgreSQL 暂不可读取，当前仅显示文件登记"
        model = self.embedder.model_id if self.embedder else None
        items = []
        actor = current_access()
        for asset in self.assets.values():
            if asset.research_only and actor and not actor.project_id:
                continue
            stored = active.get(asset.id)
            index_reason = None
            if asset.kind in {"event", "knowledge"}:
                if asset.research_only:
                    index_reason = "科研许可限制"
                elif not model:
                    index_reason = "向量检索未启用"
                elif stored and stored["model_id"] and stored["model_id"] != model:
                    index_reason = "嵌入模型已变更，需要重建索引"
                elif not stored or not stored["indexed_by"]:
                    index_reason = "尚无索引提交"
            items.append(
                {
                    **asset.describe(),
                    "active": stored,
                    "operations": asset.operations(self.research) if not unavailable else [],
                    "index_ready": bool(stored and stored["indexed_by"] and stored["model_id"] == model and model),
                    "index_reason": index_reason,
                    "originals": [{"path": path, "present": (self.root / path).is_file()} for path in asset.raw_paths],
                }
            )
        return {
            "items": items,
            "storage": "memory" if unavailable else "postgres",
            "unavailable": unavailable or None,
            "embedding_model": model,
            "receipts": self.receipts.status(),
            "research": self.research,
        }

    async def detail(self, dataset_id: str, *, before: datetime | None, limit: int) -> dict[str, Any]:
        self.asset(dataset_id)
        if not self.ready:
            return {"jobs": [], "versions": [], "next_before": None}
        async with self._store.acquire() as conn:
            jobs = await conn.fetch(
                """SELECT id,operation,input_version,status,requested_by,created_at,finished_at,error
                   FROM dataset_jobs WHERE dataset_id=$1 AND ($2::timestamptz IS NULL OR created_at<$2)
                   ORDER BY created_at DESC,id DESC LIMIT $3""",
                dataset_id,
                before,
                limit + 1,
            )
            versions = await conn.fetch(
                """SELECT version,source_version,created_by,rows_count,created_at
                   FROM dataset_versions WHERE dataset_id=$1 AND (NOT research_only OR $2)
                   ORDER BY created_at DESC LIMIT 25""",
                dataset_id,
                self.research,
            )
            events = await archive_replay.candidates(conn) if dataset_id == "nasa-glc" else []
        return {
            "archive_events": events,
            "jobs": [dict(row) for row in jobs[:limit]],
            "versions": [dict(row) for row in versions],
            "next_before": jobs[limit - 1]["created_at"] if len(jobs) > limit else None,
        }

    async def job(self, dataset_id: str, job_id: UUID) -> dict[str, Any] | None:
        async with self._require_pool() as conn:
            row = await conn.fetchrow(f"SELECT {_PUBLIC_JOB} FROM dataset_jobs WHERE id=$1 AND dataset_id=$2", job_id, dataset_id)
        return dict(row) if row else None

    async def enqueue(
        self, dataset_id: str, operation: str, version: str, *, requested_by: str, key: UUID, options: dict[str, Any]
    ) -> dict[str, Any]:
        asset = self.asset(dataset_id)
        if operation == "replay":
            expected = {"record_id"} if dataset_id == "nasa-glc" else {"from_at", "to_at", "region_code"}
            if set(options) != expected:
                raise DatasetError("事件回放需选择档案编号，降水回放需提供区域和时间窗")
        if operation == "clean":
            selection = CleanSelection.model_validate(options)
            selected_originals(asset, selection)
            options = {"years": sorted(set(selection.years))} if selection.years else {}
            if selection.region_code:
                options["region_code"] = selection.region_code
        async with self._require_pool() as conn, conn.transaction():
            # Serialize retries and competing actions without holding a lock while working.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 1))", f"{requested_by}:{key}")
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", dataset_id)
            previous = await conn.fetchrow(
                """SELECT j.id,j.dataset_id,j.operation,j.input_version,j.status,j.input
                   FROM dataset_jobs j WHERE (j.requested_by=$1 AND j.request_key=$2)
                   OR j.id=(SELECT job_id FROM dataset_job_requests WHERE requested_by=$1 AND request_key=$2)""",
                requested_by,
                key,
            )
            if previous:
                if (previous["dataset_id"], previous["operation"], previous["input_version"], previous["input"]["options"]) != (
                    dataset_id,
                    operation,
                    version,
                    options,
                ):
                    raise JobConflict("此请求标识已用于另一项操作")
                return {k: v for k, v in dict(previous).items() if k != "input"}
            if operation not in asset.operations(self.research):
                raise DatasetError("此数据集未开放该操作，或受科研许可限制")
            if operation == "index" and self.embedder is None:
                raise WorkbenchUnavailable("向量检索未启用。请先启用平台检索和嵌入模型。")
            existing = await conn.fetchrow(
                """SELECT id,dataset_id,operation,input_version,status,input FROM dataset_jobs
                   WHERE dataset_id=$1 AND status IN ('queued','running')""",
                dataset_id,
            )
            if existing:
                if existing["operation"] == operation and existing["input_version"] == version and existing["input"]["options"] == options:
                    added = await conn.execute(
                        """INSERT INTO dataset_job_requests(requested_by,request_key,job_id) VALUES($1,$2,$3)
                           ON CONFLICT DO NOTHING""",
                        requested_by,
                        key,
                        existing["id"],
                    )
                    if added == "INSERT 0 0":
                        raise JobConflict("此请求标识已被使用")
                    return {k: v for k, v in dict(existing).items() if k != "input"}
                raise JobConflict("该数据集已有任务在运行，请等待当前任务结束")
            if operation in {"validate", "clean"} and version != asset.version:
                raise DatasetError("文件登记版本已更新，请刷新目录")
            if operation in {"index", "replay"}:
                current = await conn.fetchval("SELECT version FROM dataset_active WHERE dataset_id=$1", dataset_id)
                if not current or current != version:
                    raise DatasetError("请先导入该数据版本")
                if (
                    dataset_id == "nasa-glc"
                    and operation == "replay"
                    and options["record_id"] not in {e["record_id"] for e in await archive_replay.candidates(conn)}
                ):
                    raise DatasetError("仅可选择已核验的西藏子集事件")
            if operation == "import" and version != asset.version:
                found = await conn.fetchval("SELECT version FROM dataset_versions WHERE dataset_id=$1 AND version=$2", dataset_id, version)
                if not found:
                    raise DatasetError("找不到登记文件或通过校验的暂存版本")
            row = await conn.fetchrow(
                """INSERT INTO dataset_jobs(id,dataset_id,operation,input_version,requested_by,request_key,input)
                   VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (requested_by,request_key) DO NOTHING
                   RETURNING id,dataset_id,operation,input_version,status""",
                uuid4(),
                dataset_id,
                operation,
                version,
                requested_by,
                key,
                {"options": options, "catalog_version": asset.version, "files": list(asset.files)},
            )
            if row is None:
                raise JobConflict("此请求标识已被使用")
            return dict(row)

    async def serve(self) -> None:
        while True:
            if not self.ready:
                await asyncio.sleep(1)
                continue
            try:
                job = await self._claim()
                if job:
                    await self._run(job)
                    continue
            except Exception:
                log.warning("数据工作台后台任务轮询失败", exc_info=True)
            await asyncio.sleep(0.8)

    async def _claim(self) -> dict[str, Any] | None:
        async with self._store.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE dataset_jobs SET status='failed', error='任务执行中断。上一个已启用版本仍保留。',
                   finished_at=now() WHERE status='running' AND lease_until<now()"""
            )
            row = await conn.fetchrow(
                """WITH next AS (
                    SELECT id FROM dataset_jobs WHERE status='queued' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED
                   )
                   UPDATE dataset_jobs j SET status='running',started_at=now(),lease_until=now()+interval '60 seconds'
                   FROM next WHERE j.id=next.id RETURNING j.*"""
            )
            return dict(row) if row else None

    async def _run(self, job: dict[str, Any]) -> None:
        steps: list[Step] = []
        updates: SimpleQueue[Step] = SimpleQueue()
        task = asyncio.create_task(self._prepare_job(job, updates.put))

        def drain() -> None:
            while True:
                try:
                    steps.append(updates.get_nowait())
                except Empty:
                    return

        try:
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                drain()
                async with self._store.acquire() as conn:
                    status = await conn.execute(
                        """UPDATE dataset_jobs SET steps=$2, lease_until=now()+interval '60 seconds'
                           WHERE id=$1 AND status='running' AND lease_until>=now()""",
                        job["id"],
                        steps,
                    )
                    if status == "UPDATE 0":
                        raise JobConflict("任务执行租约已经失效")
            prepared = task.result()
            drain()
            await self._commit(job, prepared, steps)
        except (Exception, asyncio.CancelledError) as exc:
            drain()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if isinstance(exc, asyncio.CancelledError):
                error = "服务停止，任务已中断。可以重新提交。"
            elif isinstance(exc, DatasetError):
                error = str(exc)
            else:
                log.exception("数据工作台任务失败", extra={"job_id": str(job["id"])})
                error = f"执行失败（{type(exc).__name__}），提交已回滚"
            steps.append(receipt("failure", "任务状态", perf_counter(), errors=[error]))
            async with self._store.acquire() as conn:
                await conn.execute(
                    """UPDATE dataset_jobs SET status='failed',steps=$2,error=$3,finished_at=now()
                       WHERE id=$1 AND status='running'""",
                    job["id"],
                    steps,
                    error[:800],
                )
            if isinstance(exc, asyncio.CancelledError):
                raise

    async def _prepare_job(self, job: dict[str, Any], emit: Callable[[Step], None]) -> dict[str, Any]:
        asset = self.asset(job["dataset_id"])
        if asset.research_only and not self.research:
            raise DatasetError("当前环境不开放此科研数据")
        op, version = job["operation"], job["input_version"]
        if op in {"validate", "clean"} or (op == "import" and version == job["input"]["catalog_version"]):
            if asset.version != job["input"]["catalog_version"]:
                raise DatasetError("排队期间登记版本变更，重新提交前请刷新目录")
            try:
                clean = CleanSelection.model_validate(job["input"]["options"]) if op == "clean" else None
                rows, metadata = await asyncio.to_thread(prepare, self.root, asset, op, emit, clean=clean)
            except SystemExit as exc:
                raise DatasetError(str(exc)) from exc
            revision = digest(
                {"sources": [item.get("sha256") for item in metadata["originals"]], "catalog": asset.version, "records": rows}
            )[:24]
            return {"version": revision, "new_rows": rows, "metadata": metadata, "research": asset.research_only}
        if op == "index":
            return await self._index(job, emit)
        if op == "replay":
            return await self._replay(job, emit)
        return {"version": version}

    async def preview(self, asset: Asset, selection: ToolRun, *, export: bool) -> dict[str, Any] | str:
        async with self._tool_slots:
            return await asyncio.to_thread(run_tool, self.root, asset, selection, export=export)

    async def _commit(self, job: dict[str, Any], data: dict[str, Any], steps: list[Step]) -> None:
        op, dataset, version = job["operation"], job["dataset_id"], data["version"]
        started = perf_counter()
        async with self._store.acquire() as conn, conn.transaction():
            valid = await conn.fetchval(
                "SELECT status='running' AND lease_until>now() FROM dataset_jobs WHERE id=$1 FOR UPDATE",
                job["id"],
            )
            if not valid:
                raise JobConflict("任务执行租约已经失效")
            if "new_rows" in data:
                rows = data["new_rows"]
                await self._stage_rows(conn, job, data, rows)
                steps.append(
                    receipt(
                        "stage",
                        "PostgreSQL · dataset_versions / dataset_records",
                        started,
                        outputs={"version": version, "sample": rows[:2]},
                        kept=len(rows),
                        rejected=0,
                    )
                )
            if op == "import":
                await conn.execute(
                    """INSERT INTO dataset_active(dataset_id,version,imported_by) VALUES($1,$2,$3)
                       ON CONFLICT (dataset_id) DO UPDATE SET version=excluded.version,imported_by=excluded.imported_by,
                       indexed_by=CASE WHEN dataset_active.version=excluded.version THEN dataset_active.indexed_by END,
                       model_id=CASE WHEN dataset_active.version=excluded.version THEN dataset_active.model_id END""",
                    dataset,
                    version,
                    job["id"],
                )
                total = await conn.fetchval("SELECT rows_count FROM dataset_versions WHERE dataset_id=$1 AND version=$2", dataset, version)
                data["result"] = {"storage": "PostgreSQL / PostGIS", "rows": total}
                steps.append(
                    receipt(
                        "commit",
                        "PostgreSQL · 事务提交当前版本",
                        started,
                        outputs={"version": version, "table": "dataset_records"},
                        kept=total,
                        rejected=0,
                    )
                )
            elif op == "index":
                await self._commit_index(conn, job, data)
                data["result"] = {"storage": "PostgreSQL / pgvector", "rows": len(data["vectors"]), "model_id": data["model_id"]}
                steps.append(
                    receipt(
                        "index-commit",
                        "pgvector · dataset_documents / vector(1024)",
                        started,
                        outputs=data["result"],
                        kept=len(data["vectors"]),
                        rejected=0,
                    )
                )
            result = {"version": version, **data.get("result", {})}
            await conn.execute(
                """UPDATE dataset_jobs SET status='succeeded',steps=$2,result=$3,finished_at=now()
                   WHERE id=$1""",
                job["id"],
                steps,
                result,
            )

    async def _stage_rows(self, conn: Any, job: dict[str, Any], data: dict[str, Any], rows: list[Record]) -> None:
        dataset, version = job["dataset_id"], data["version"]
        inserted = await conn.fetchval(
            """INSERT INTO dataset_versions(dataset_id,version,source_version,created_by,research_only,metadata,rows_count)
               VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING RETURNING version""",
            dataset,
            version,
            job["input_version"],
            job["id"],
            data["research"],
            data["metadata"],
            len(rows),
        )
        if inserted:
            values = []
            for row in rows:
                lon, lat = (row["coordinate"] or (None, None)) if row.get("coordinate_crs", "EPSG:4326") == "EPSG:4326" else (None, None)
                occurred = datetime.fromisoformat(row["occurred_at"]) if row.get("occurred_at") else None
                values.append((dataset, version, row["record_id"], row, row["region_code"], occurred, lon, lat))
            await conn.executemany(
                """INSERT INTO dataset_records(dataset_id,version,record_id,record,region_code,occurred_at,point)
                   VALUES($1,$2,$3,$4,$5,$6,ST_SetSRID(ST_MakePoint($7,$8),4326))""",
                values,
            )

    async def _index(self, job: dict[str, Any], emit: Callable[[Step], None]) -> dict[str, Any]:
        if self.embedder is None:
            raise WorkbenchUnavailable("向量检索未启用")
        started = perf_counter()
        dataset, version = job["dataset_id"], job["input_version"]
        async with self._store.acquire() as conn:
            docs = await conn.fetch(
                """SELECT record_id, record->>'text' AS body FROM dataset_records
                   WHERE dataset_id=$1 AND version=$2 AND coalesce(record->>'text','') <> '' ORDER BY record_id""",
                dataset,
                version,
            )
        vectors = []
        model = self.embedder.model_id
        for offset in range(0, len(docs), 32):
            block = docs[offset : offset + 32]
            embedded = await asyncio.to_thread(self.embedder.embed, [doc["body"][:2000] for doc in block])
            for doc, vector in zip(block, embedded, strict=True):
                if len(vector) != 1024 or not any(vector):
                    raise DatasetError("嵌入模型返回的向量为空或维度不等于 1024")
                vectors.append((dataset, version, doc["record_id"], model, doc["body"], vector))
        if not vectors:
            raise DatasetError("此版本没有可建索引的文本")
        emit(
            receipt(
                "embedding",
                f"{type(self.embedder).__name__}.embed · {model}",
                started,
                inputs=[dict(row) for row in docs[:2]],
                outputs={"dimensions": 1024, "count": len(vectors)},
                kept=len(vectors),
                rejected=0,
            )
        )
        return {"version": version, "vectors": vectors, "model_id": model}

    async def _commit_index(self, conn: Any, job: dict[str, Any], data: dict[str, Any]) -> None:
        await conn.executemany(
            """INSERT INTO dataset_documents(dataset_id,version,record_id,model_id,body,embedding)
               VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (dataset_id,version,record_id,model_id)
               DO UPDATE SET body=excluded.body,embedding=excluded.embedding""",
            data["vectors"],
        )
        updated = await conn.execute(
            "UPDATE dataset_active SET indexed_by=$3,model_id=$4 WHERE dataset_id=$1 AND version=$2",
            job["dataset_id"],
            data["version"],
            job["id"],
            data["model_id"],
        )
        if updated == "UPDATE 0":
            raise JobConflict("索引生成期间当前数据版本已变化")

    async def _replay(self, job: dict[str, Any], emit: Callable[[Step], None]) -> dict[str, Any]:
        if job["dataset_id"] == "nasa-glc":
            if self.replay_report is None:
                raise WorkbenchUnavailable("历史事件回放入口未装配")
            return await archive_replay.replay_event(self._store, self.root, job, emit, self.replay_report)
        if self.replay is None:
            raise WorkbenchUnavailable("历史回放入口未装配")
        dataset, version = job["dataset_id"], job["input_version"]
        options = job["input"]["options"]
        started = perf_counter()
        since, until = (datetime.fromisoformat(options[name]) for name in ("from_at", "to_at"))
        async with self._store.acquire() as conn:
            rows = await conn.fetch(
                """SELECT record FROM dataset_records WHERE dataset_id=$1 AND version=$2 AND region_code=$3
                   AND occurred_at BETWEEN $4 AND $5 ORDER BY occurred_at DESC,record_id LIMIT 800""",
                dataset,
                version,
                options["region_code"],
                since,
                until,
            )
        records = [row["record"] for row in rows]
        valid = [row for row in records if row["quality"] == "ok"]
        emit(
            receipt(
                "replay-query",
                "PostgreSQL · 区域与历史时段查询",
                started,
                inputs=options,
                outputs=records[:2],
                kept=len(valid),
                rejected=len(records) - len(valid),
            )
        )
        if not valid:
            raise DatasetError("此区域和时段没有可用于回放的有效降水记录")
        peak = max(valid, key=lambda row: (row["value"], row["occurred_at"]))
        frame = [row for row in valid if row["occurred_at"] == peak["occurred_at"]]
        emit(
            receipt(
                "replay-frame",
                "按累计降水选取峰值时刻 · 同时刻样本",
                started,
                inputs={"valid": len(valid), "aggregation": peak["aggregation"]},
                outputs={"observed_at": peak["occurred_at"], "precip_mm": peak["value"], "sample": frame[:2]},
                kept=len(frame),
            )
        )
        started = perf_counter()
        trace = await self.replay(frame, dataset, version, str(job["id"]), options["region_code"])
        emit(receipt("replay-chain", "WorkflowChain.process · 隔离预览", started, outputs=trace, kept=len(trace["stages"])))
        if not trace["ok"]:
            raise DatasetError("历史处置链执行失败，见回放步骤结果")
        return {"version": version, "result": {"trace": trace}}

    async def references(self, region: str, limit: int = 3) -> list[dict[str, Any]]:
        """Nearby, licensed references only, using the registered region proxy or station."""
        if not self.ready:
            return []
        async with self._store.acquire() as conn:
            rows = await conn.fetch(
                """WITH anchor AS (
                     SELECT r.point FROM dataset_active s JOIN dataset_records r USING(dataset_id,version)
                     WHERE s.dataset_id='stations' AND r.region_code=$1 AND r.point IS NOT NULL LIMIT 1
                   )
                   SELECT a.dataset_id,a.version,v.created_by AS batch_id,r.record_id,r.record
                   FROM anchor p CROSS JOIN dataset_records r JOIN dataset_active a USING(dataset_id,version)
                   JOIN dataset_versions v USING(dataset_id,version)
                   WHERE NOT v.research_only AND r.record ? 'source_url'
                   AND r.point IS NOT NULL AND ST_DWithin(p.point::geography,r.point::geography,30000)
                   ORDER BY ST_Distance(p.point::geography,r.point::geography), r.record_id LIMIT $2""",
                region,
                limit,
            )
        return [
            {
                "dataset_id": row["dataset_id"],
                "version": row["version"],
                "batch_id": str(row["batch_id"]),
                "record_id": row["record_id"],
                "text": row["record"].get("text", "")[:320],
                "source_url": row["record"].get("source_url"),
                "purpose": "历史地理参考，非当前观测",
            }
            for row in rows
        ]

    async def _topk(self, query: Any, *, limit: int, filter: IndexFilter, dense: bool) -> list[IndexedRow]:
        if not self.ready or self.embedder is None:
            return []
        if dense:
            distance = "d.embedding <=> $1::vector"
            sql = f"""SELECT d.dataset_id,d.version,d.record_id,d.body,r.record,1-({distance}) AS similarity
                      {_INDEX_FROM} AND ({distance})<1 AND ($7::float8 IS NULL OR 1-({distance}) >= $7)
                      ORDER BY {distance} LIMIT $8"""
        else:
            from_sql = _INDEX_FROM.replace(
                " WHERE ",
                " CROSS JOIN (SELECT plainto_tsquery('simple',$1) AS term) q WHERE ",
                1,
            )
            sql = f"""SELECT d.dataset_id,d.version,d.record_id,d.body,r.record,
                      ts_rank_cd(to_tsvector('simple',d.body),q.term) AS similarity
                      {from_sql} AND q.term @@ to_tsvector('simple',d.body) AND $7::float8 IS NULL
                      ORDER BY similarity DESC,d.dataset_id,d.record_id LIMIT $8"""
        async with self._store.acquire() as conn:
            rows = await conn.fetch(
                sql,
                query,
                self.embedder.model_id,
                filter.hazard_type,
                filter.region_code,
                filter.since,
                filter.until,
                filter.score_threshold if dense else None,
                limit,
            )
        return [
            IndexedRow(
                KnowledgeDoc(
                    doc_id=f"dataset:{row['dataset_id']}:{row['version']}:{row['record_id']}",
                    text=row["body"],
                    source=row["record"].get("source_url") or row["dataset_id"],
                ),
                float(row["similarity"]),
            )
            for row in rows
        ]

    async def dense_topk(self, vector: Sequence[float], *, limit: int, filter: IndexFilter) -> list[IndexedRow]:
        return await self._topk(vector, limit=limit, filter=filter, dense=True)

    async def lexical_topk(self, text: str, *, limit: int, filter: IndexFilter) -> list[IndexedRow]:
        return await self._topk(text, limit=limit, filter=filter, dense=False)

    async def cite(self, doc_id: str) -> dict[str, Any] | None:
        parts = doc_id.split(":", 3)
        if not self.ready or len(parts) != 4 or parts[0] != "dataset":
            return None
        _, dataset, version, record = parts
        async with self._store.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT v.created_by,r.record->>'source_url' AS source_url
                   FROM dataset_versions v JOIN dataset_records r USING(dataset_id,version)
                   WHERE v.dataset_id=$1 AND v.version=$2 AND r.record_id=$3 AND NOT v.research_only""",
                dataset,
                version,
                record,
            )
        return (
            {
                "dataset_id": dataset,
                "version": version,
                "batch_id": str(row["created_by"]),
                "doc_id": doc_id,
                "record_id": record,
                "source_url": row["source_url"],
            }
            if row
            else None
        )

    async def consume(
        self, *, trace: str, stage: str, refs: list[dict[str, Any]], agent: str | None, outcome: str, detail: dict[str, Any]
    ) -> None:
        entries = [
            (ref["dataset_id"], ref["version"], ref.get("batch_id"), trace, stage, agent, outcome, {**ref, **detail}) for ref in refs
        ]
        if not entries:
            return
        if not self.configured:
            self._memory_receipts.extend(
                dict(zip(("dataset_id", "version", "batch_id", "trace_id", "stage", "agent", "outcome", "evidence"), entry, strict=True))
                for entry in entries
            )
            return
        await self.receipts.deliver(entries, ready=self.ready)

    async def consumption(self, dataset_id: str, *, before: int | None, limit: int, trace: str | None = None) -> dict[str, Any]:
        if not self.ready:
            rows = [
                row
                for row in reversed(self._memory_receipts)
                if row["dataset_id"] == dataset_id and (trace is None or row["trace_id"] == trace)
            ][:limit]
            return {"items": rows, "next_before": None}
        async with self._store.acquire() as conn:
            rows = await conn.fetch(
                """SELECT * FROM dataset_consumption WHERE dataset_id=$1 AND ($2::bigint IS NULL OR id<$2)
                   AND ($4::text IS NULL OR trace_id=$4) ORDER BY id DESC LIMIT $3""",
                dataset_id,
                before,
                limit + 1,
                trace,
            )
        return {"items": [dict(row) for row in rows[:limit]], "next_before": rows[limit - 1]["id"] if len(rows) > limit else None}

    async def rain_window(self, window: RainWindow, *, version: str | None = None, batch: UUID | None = None, usage: bool = False) -> dict:
        async with self._require_pool() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
            rain = await read_window(conn, window, version=version, batch=batch)
            if usage and rain["state"] == "ok" and window.count == 1 and window.dataset != "precip-grid":
                # Only a unique, successful, record-level receipt can nominate a follow-up read.
                rows = await conn.fetch(
                    """SELECT DISTINCT trace_id,evidence->>'event_id' AS event_id FROM dataset_consumption
                       WHERE dataset_id=$1 AND version=$2 AND stage='perceive' AND outcome='answered'
                         AND evidence->'record_ids'=jsonb_build_array($3::text)
                         AND evidence#>>'{input,0,source}'='replay:' || $1
                         AND evidence#>'{input,0,value}'=to_jsonb($4::float8) LIMIT 2""",
                    window.dataset,
                    rain["version"],
                    rain["samples"][0]["record_id"],
                    rain["value"],
                )
                return {**rain, "refs": [dict(row) for row in rows]}
            return rain

    async def station_directory(self, *, region: str | None, limit: int) -> tuple[list[dict], list[dict]] | None:
        if not self.ready or not hasattr(self._store, "station_directory"):
            return None
        try:
            rows, refs = await self._store.station_directory(region=region, research=self.research, limit=limit)
            return rows, refs
        except Exception:
            # Retry through the normal inventory path to retain its in-memory fallback.
            return None

    async def station_references(self, *, region: str | None, limit: int) -> list[dict[str, Any]]:
        """仅供查阅已启用的代理点档案，不能混入现场站点清单或实时观测。"""
        if not self.ready:
            return []
        from aegis.persistence.geo import STATION_REFERENCES

        async with self._require_pool() as conn:
            records = await conn.fetch(
                STATION_REFERENCES + " ORDER BY r.record_id LIMIT $3",
                region,
                self.research,
                min(limit, 200),
            )
        return [dict(row) for row in records]

    async def records(
        self,
        dataset_id: str,
        version: str,
        *,
        after: str | None,
        limit: int,
        region: str | None,
        bbox: tuple[float, float, float, float] | None,
    ) -> dict[str, Any]:
        bounds = bbox or (None, None, None, None)
        async with self._require_pool() as conn:
            rows = await conn.fetch(
                """SELECT record_id,record FROM dataset_records r JOIN dataset_versions v USING(dataset_id,version)
                   WHERE r.dataset_id=$1 AND r.version=$2 AND ($3::text IS NULL OR r.record_id>$3)
                   AND ($5::text IS NULL OR r.region_code=$5) AND (NOT v.research_only OR $6)
                   AND ($7::float8 IS NULL OR ST_Intersects(r.point,ST_MakeEnvelope($7,$8,$9,$10,4326)))
                   ORDER BY record_id LIMIT $4""",
                dataset_id,
                version,
                after,
                limit + 1,
                region,
                self.research,
                *bounds,
            )
        return {"items": [row["record"] for row in rows[:limit]], "next_after": rows[limit - 1]["record_id"] if len(rows) > limit else None}

    async def save_telemetry(self, get_rounds: Callable[[int], Any], get_detail: Callable[[str], RoundDetail | None]) -> None:
        """Persist the same bounded samples shown by the live endpoints, including late write receipts."""
        saved: dict[str, str] = {}
        while True:
            if not self.ready:
                await asyncio.sleep(1)
                continue
            rounds = get_rounds(HISTORY_LIMIT)
            identities = {item.id for item in rounds.items}
            saved = {key: value for key, value in saved.items() if key in identities}
            updates = []
            marks = {}
            for item in rounds.items:
                detail = get_detail(item.id)
                if detail is None:
                    continue
                payload = detail.model_dump(mode="json")
                mark = detail.model_dump_json()
                if saved.get(item.id) != mark:
                    marks[item.id] = mark
                    updates.append((item.id, datetime.fromisoformat(item.started_at), payload))
            if updates:
                try:
                    async with self._store.acquire() as conn:
                        await conn.executemany(
                            """INSERT INTO dataset_telemetry_rounds(id,started_at,detail) VALUES($1,$2,$3)
                               ON CONFLICT (id) DO UPDATE SET detail=excluded.detail""",
                            updates,
                        )
                    saved.update(marks)
                except Exception:
                    log.warning("遥测批次快照保存失败，将重试", exc_info=True)
            await asyncio.sleep(2)

    async def save_drill(self, detail: RoundDetail) -> bool:
        """Write once. Never retry a whole drill after its warnings have already been committed."""
        if not self.ready:
            return False
        # The operational chain is buffered, but the drill batch is inserted
        # directly. Ask the same writer to catch up before returning the IDs.
        try:
            await self._store.flush(timeout_ms=750)
        except Exception:
            log.warning("演练链路仍在等待后台写入，继续单独保存批次", exc_info=True)
        try:
            async with self._store.acquire() as conn:
                await conn.execute(
                    "INSERT INTO dataset_telemetry_rounds(id,started_at,detail) VALUES($1,$2,$3)",
                    detail.id,
                    datetime.fromisoformat(detail.started_at),
                    detail.model_dump(mode="json"),
                )
            return True
        except Exception:
            log.warning("演练已执行，但原始批次未保存", exc_info=True)
            return False

    async def telemetry_history(self, limit: int, *, batch_id: str | None = None) -> list[RoundDetail]:
        if not self.ready:
            return []
        try:
            async with self._store.acquire() as conn:
                rows = await conn.fetch(
                    """SELECT detail FROM dataset_telemetry_rounds WHERE $2::text IS NULL OR id=$2
                       ORDER BY started_at DESC,id DESC LIMIT $1""",
                    limit,
                    batch_id,
                )
        except Exception:
            log.warning("遥测历史快照暂不可读", exc_info=True)
            return []
        return [RoundDetail.model_validate(row["detail"]) for row in rows]

    async def lineage_report(
        self,
        *,
        trace: str | None = None,
        event: str | None = None,
        warning: str | None = None,
        task: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        # The assistant can disambiguate a repeated execution with the exact trace/event pair.
        if sum(bool(key) for key in (trace or event, warning, task)) != 1 or not 1 <= limit <= 50:
            raise ValueError("请选择一个链路、事件、预警或任务标识，并限制在 1–50 条")
        actor = current_access()
        research = self.research and (actor is None or actor.project_id is not None)
        allowed = [key for key, asset in self.assets.items() if research or not asset.research_only]
        if not self.configured:
            receipts = [row for row in reversed(self._memory_receipts) if row["dataset_id"] in allowed]
            return assemble([], receipts, trace=trace, event=event, warning=warning, task=task, limit=limit)
        if self.ready:
            try:
                async with self._store.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
                    return await read_lineage(
                        conn, trace=trace, event=event, warning=warning, task=task, limit=limit, allowed=allowed, research=research
                    )
            except Exception:
                log.warning("证据台账暂不可读", exc_info=True)
        return {
            "state": "unavailable",
            "summary": "数据使用回执暂不可查，请稍后重试",
            "items": [],
            "links": [],
            "batches": [],
            "truncated": False,
        }

    async def lineage(self, *, trace: str | None, warning: str | None, task: str | None, limit: int) -> list[dict[str, Any]]:
        report = await self.lineage_report(trace=trace, warning=warning, task=task, limit=limit)
        return list(report["items"])
