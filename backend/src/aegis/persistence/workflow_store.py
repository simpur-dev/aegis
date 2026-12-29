"""`WorkflowPersistencePort` 的 PostgreSQL 实现：定义写穿 + 实例检查点投递。

放在持久层而不是工作流层：协议由 `aegis.workflow.persistence` 定义，实现只在这里
组装 `rows` 映射与 `PostgresStore` 的有界写缓冲，引擎对 asyncpg 一无所知。
定义与执行检查点使用现有写缓冲。可编辑草稿的保存应答则等数据库确认，并检查上一版号。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aegis.persistence import rows
from aegis.persistence.postgres import KIND_WORKFLOW_DEF, KIND_WORKFLOW_INSTANCE
from aegis.workflow.documents import WorkflowDraft
from aegis.workflow.errors import WorkflowAppError, WorkflowErrorCode

if TYPE_CHECKING:
    from aegis.persistence.postgres import PostgresStore
    from aegis.workflow.model import WorkflowDef
    from aegis.workflow.persistence import InstanceCheckpoint


class PostgresWorkflowPersistence:
    def __init__(self, store: PostgresStore) -> None:
        self._store = store

    async def load_draft(self, lineage_id: str) -> WorkflowDraft | None:
        try:
            async with self._store.acquire() as conn:
                value = await conn.fetchval("SELECT draft FROM workflow_drafts WHERE lineage_id = $1", lineage_id)
        except Exception as exc:
            raise WorkflowAppError(WorkflowErrorCode.INTERNAL, "暂时无法读取草稿，请稍后重试", status=503) from exc
        return WorkflowDraft.model_validate(value) if value is not None else None

    async def save_draft(self, draft: WorkflowDraft) -> None:
        # 初次保存不能撞掉已有记录。更新也不能在原记录缺失时静默另建。
        sql = (
            "INSERT INTO workflow_drafts(lineage_id, revision, draft) VALUES ($1, $2, $3) "
            "ON CONFLICT (lineage_id) DO NOTHING RETURNING revision"
            if draft.revision == 1
            else "UPDATE workflow_drafts SET revision = $2, draft = $3 WHERE lineage_id = $1 AND revision = $2 - 1 RETURNING revision"
        )
        try:
            async with self._store.acquire() as conn:
                written = await conn.fetchval(sql, draft.lineage_id, draft.revision, draft.model_dump(mode="json"))
                if written is not None:
                    return
                revision = await conn.fetchval("SELECT revision FROM workflow_drafts WHERE lineage_id = $1", draft.lineage_id)
        except Exception as exc:
            raise WorkflowAppError(WorkflowErrorCode.INTERNAL, "草稿未确认写入，请保留当前页面并重试", status=503) from exc
        raise WorkflowAppError(
            WorkflowErrorCode.REVISION_CONFLICT,
            "服务器上的草稿已变化，请重新核对版本",
            details={"server_revision": revision or 0},
        )

    def save_definition(self, definition: WorkflowDef) -> None:
        self._store.enqueue_mapped(KIND_WORKFLOW_DEF, [definition], rows.workflow_def_params)

    def save_instance(self, checkpoint: InstanceCheckpoint) -> None:
        self._store.enqueue_mapped(KIND_WORKFLOW_INSTANCE, [checkpoint], rows.workflow_checkpoint_params)

    async def load_definitions(self, *, limit: int) -> list[WorkflowDef]:
        return await self._store.load_workflow_definitions(limit=limit)

    async def load_open_instances(self, *, limit: int) -> list[InstanceCheckpoint]:
        return await self._store.load_open_workflow_instances(limit=limit)


def build_workflow_persistence(durability: Any | None) -> PostgresWorkflowPersistence | None:
    """按存储装配事实决定是否启用写穿；内存后端返回 None，引擎保持纯内存语义。"""
    if durability is None:
        return None
    return PostgresWorkflowPersistence(durability)


__all__ = ["PostgresWorkflowPersistence", "build_workflow_persistence"]
