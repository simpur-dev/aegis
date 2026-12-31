"""异步研判任务服务（阶段 19 / P2）。

【流程】
  创建任务（生成 run_id）→ 后台执行闭环 → 真实进度事件落库 → 完成/失败后结果可查。

【真实进度，不是动画】
  Manager 在**真正开始/结束某条腿**时上报事件（`manager_agent/progress.py`），
  本服务只是把这些事件落库并更新各 Agent 状态。前端轮询看到的就是这些事实——
  没有任何定时器写的"假装在跑"。

【失败时保留已完成结果】
  每条腿跑完就把交付物写进 `partial`；任务失败/中断时这些交付物仍在，
  `GET /runs/{id}/deliverables` 能取回。

【红线】
  · 不重算、不改写任何交付物；只存与透传；
  · 进程重启后仍处于 pending/running 的任务如实标为"中断失败"，不假装还在跑。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from aegis.agents.hazards.manager_agent.progress import register_progress_sink, unregister_progress_sink
from aegis.domain.enums import Action, AgentType
from aegis.domain.messages import new_trace_id
from aegis.services.access import current_access
from aegis.services.runs.evidence import build_receipt, input_version
from aegis.services.runs.ownership import ProjectStudyError, project_study
from aegis.services.runs.store import COMPLETED, FAILED, PARTIAL, RUNNING, RunFilters, RunStore

log = logging.getLogger("aegis.services.runs")

#: 交付物状态 → 任务里那条腿的状态（等待/正在执行/已完成/部分完成/执行失败）
_AGENT_SUCCESS = {"success", "uncertain", "draft", "no_issues", "issues_found", "needs_review", "insufficient_evidence", "provided"}
_AGENT_PARTIAL = {"partial"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def agent_state_from_deliverable(status: str) -> str:
    if status in _AGENT_SUCCESS:
        return "completed"
    if status in _AGENT_PARTIAL:
        return "partial"
    return "failed"


def run_state_from_task_status(task_status: str) -> str:
    """Manager 的任务终态 → 任务状态。"""
    if task_status == "completed":
        return COMPLETED
    if task_status in {"partially_completed", "insufficient_data"}:
        return PARTIAL
    if task_status == "needs_human_review":
        # 跑完了，只是需要人工复核——不算失败，也不算"部分完成"
        return COMPLETED
    return FAILED


def event_id_for(run_id: str) -> str:
    """run_id → 闭环事件号（闭环入参对 event_id 有格式约束：`evt_<12位hex>`）。"""
    digest = "".join(ch for ch in run_id if ch in "0123456789abcdef") or "0" * 12
    return f"evt_{digest[:12]:0<12}"


@dataclass
class _RunContext:
    run_id: str
    event_id: str
    pinned_version: str = ""
    states: dict[str, dict] = field(default_factory=dict)


class RunService:
    """任务服务：创建、后台执行、查询。"""

    def __init__(self, store: RunStore | None = None) -> None:
        self._store = store or RunStore()
        self._container: Any | None = None
        self._post_process: Any | None = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._next_reap = 0.0
        self._contexts: dict[str, _RunContext] = {}
        self._started = False
        self._semaphore: asyncio.Semaphore | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        """并发上限（`AEGIS_RUN_CONCURRENCY`，默认 2）：任务再多也只同时跑这么多个。"""
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max_concurrency())
        return self._semaphore

    # ------------------------------------------------------------------ 装配
    def bind(self, container: Any, post_process: Any | None = None) -> None:
        """绑定平台容器（派单要用它的网关）与结果后处理（如登记人工审核单）。"""
        self._container = container
        self._post_process = post_process
        if not self._started:
            self._next_reap = time.monotonic() + 30
            interrupted = self._store.mark_interrupted()
            if interrupted:
                log.warning("[Runs] 进程重启：%d 个未完成任务已标记为中断", interrupted)
            self._started = True

    @property
    def store(self) -> RunStore:
        return self._store

    # ------------------------------------------------------------------ 创建
    async def create(self, request: dict, *, approved_version: str = "") -> dict:
        """创建任务并立即在后台执行；返回任务记录（含 run_id）。"""
        if self._container is None:
            raise RuntimeError("任务服务尚未绑定平台容器")
        import uuid

        access = current_access()
        if access is not None:
            request = {**request, "study_kind": project_study(request)}
        pinned = await asyncio.to_thread(input_version, request.get("study_kind"))
        if access is not None and not pinned:
            raise ProjectStudyError("离线研究索引或原件未完成校验，无法启动项目研究。")
        if approved_version and pinned != approved_version:
            raise ProjectStudyError("离线研究资料版本已更改，请重新发起研究。")
        if access is not None and not await access.valid():
            raise PermissionError("当前项目权限已变化，请重新确认。")
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        event_id = event_id_for(run_id)
        payload = {**request, "event_id": event_id}
        record = self._store.create(
            request={**payload, "input_version": pinned},
            hazard_type=str(request.get("hazard_type") or ""),
            region=str(request.get("region") or ""),
            user_request=str(request.get("user_request") or ""),
            run_id=run_id,
        )
        context = _RunContext(run_id=run_id, event_id=event_id, pinned_version=pinned)
        self._contexts[run_id] = context
        self._tasks[run_id] = asyncio.create_task(self._execute(context, payload))
        return record

    # ------------------------------------------------------------------ 执行
    async def _execute(self, context: _RunContext, payload: dict) -> None:
        async def renew() -> None:
            while True:
                await asyncio.sleep(20)
                try:
                    if not await asyncio.to_thread(self._store.heartbeat, context.run_id):
                        return
                except Exception:
                    log.warning("研究任务续约失败，将重试", exc_info=True)

        heartbeat = asyncio.create_task(renew())
        try:
            async with self._get_semaphore():
                if await asyncio.to_thread(self._store.heartbeat, context.run_id):
                    await self._run(context, payload)
        except asyncio.CancelledError:
            self._store.set_status(context.run_id, FAILED, error="执行进程中断，任务已取消")
            raise
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            self._contexts.pop(context.run_id, None)
            self._tasks.pop(context.run_id, None)

    def _reap_if_due(self) -> None:
        now = time.monotonic()
        if now >= self._next_reap:
            self._next_reap = now + 30
            self._store.mark_interrupted()

    async def _run(self, context: _RunContext, payload: dict) -> None:
        run_id = context.run_id
        self._store.set_status(run_id, RUNNING)
        register_progress_sink(context.event_id, self._make_sink(context))
        try:
            timeout_ms = int(payload.get("timeout_ms") or 300_000)
            if self._container is None:
                raise RuntimeError("研究服务尚未绑定平台容器")
            # The job can have spent minutes waiting for a concurrency slot.
            access = current_access()
            if access is not None:
                if not context.pinned_version or context.pinned_version != await asyncio.to_thread(
                    input_version, payload.get("study_kind")
                ):
                    raise ProjectStudyError("排队期间资料版本已更改，未执行研究。")
                if not access.can_start or not await access.valid():
                    raise PermissionError("排队期间项目权限已变化，未执行研究。")
            reply = await self._container.gateway.dispatch(
                AgentType.PLAN,
                Action.PLAN_HAZARD_WORKFLOW,
                {key: value for key, value in payload.items() if key != "timeout_ms"},
                trace_id=new_trace_id(),
                capability="hazard_workflow",
                deadline_ms=timeout_ms,
                ttl_ms=timeout_ms + 5_000,
                priority=2,
            )
            result = dict(reply.payload)
            result["run_id"] = run_id
            if self._post_process is not None:
                try:
                    self._post_process(result)
                except Exception as exc:  # 后处理失败不影响任务结果
                    log.warning("[Runs] 结果后处理失败：%s", exc)
            task_status = str(result.get("task_status") or "")
            receipt = await asyncio.to_thread(build_receipt, run_id, result, context.pinned_version)
            self._store.set_result(
                run_id,
                result,
                receipt=receipt,
                task_status=task_status,
                human_review_required=bool(result.get("human_review_required")),
            )
            self._store.set_status(run_id, run_state_from_task_status(task_status), task_status=task_status)
        except Exception as exc:
            log.warning("[Runs] 任务 %s 失败：%s", run_id, exc)
            self._store.set_status(run_id, FAILED, error=f"{type(exc).__name__}: {exc}"[:500])
        finally:
            unregister_progress_sink(context.event_id)

    def _make_sink(self, context: _RunContext):
        store = self._store

        def sink(event: dict) -> None:
            kind = str(event.get("type") or "")
            trimmed = {key: value for key, value in event.items() if key not in {"deliverable", "payload"}}
            store.append_event(context.run_id, trimmed)
            states = context.states

            if kind == "plan":
                for agent in event.get("execution_plan") or []:
                    states.setdefault(agent, {"status": "waiting", "attempts": 0})
            elif kind == "agent_start":
                agent = str(event.get("agent") or "")
                state = states.setdefault(agent, {"status": "waiting", "attempts": 0})
                state["status"] = "running"
                state["attempts"] = int(state.get("attempts") or 0) + 1
                state["started_at"] = _now()
            elif kind == "agent_done":
                agent = str(event.get("agent") or "")
                state = states.setdefault(agent, {"status": "waiting", "attempts": 0})
                state["status"] = agent_state_from_deliverable(str(event.get("status") or ""))
                state["finished_at"] = _now()
                state["deliverable_status"] = str(event.get("status") or "")
                deliverable = event.get("deliverable")
                if isinstance(deliverable, dict):
                    # 每条腿跑完就落库：后面失败/中断时这些成果仍在
                    store.set_partial(context.run_id, agent, deliverable)
            elif kind == "agent_checked":
                agent = str(event.get("agent") or "")
                if str(event.get("verdict")) == "failed" and agent in states:
                    states[agent]["status"] = "failed"
                    states[agent]["error_type"] = str(event.get("error_type") or "")
                    states[agent]["error"] = str(event.get("message") or "")[:200]
            elif kind == "retry_decision":
                agent = str(event.get("agent") or "")
                if agent in states:
                    states[agent]["retry_action"] = str(event.get("action") or "")
            elif kind == "rework":
                for agent in event.get("rerun_plan") or []:
                    if agent in states:
                        states[agent]["status"] = "waiting"
                        states[agent]["attempts"] = 0

            store.set_agent_states(context.run_id, states)

        return sink

    # ------------------------------------------------------------------ 查询
    def status(self, run_id: str) -> dict | None:
        self._reap_if_due()
        record = self._store.get(run_id)
        if record is None:
            return None
        return {
            "run_id": record["run_id"],
            "receipt_ref": f"/api/v1/hazards/runs/{run_id}/evidence",
            "origin": record.get("origin"),
            "study_kind": (record.get("request") or {}).get("study_kind"),
            "input_version": (record.get("request") or {}).get("input_version"),
            "status": record["status"],
            "task_status": record["task_status"],
            "hazard_type": record["hazard_type"],
            "region": record["region"],
            "user_request": record["user_request"],
            "error": record["error"],
            "human_review_required": record["human_review_required"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "finished_at": record["finished_at"],
            "agents": [{"agent": agent, **state} for agent, state in sorted((record.get("agent_states") or {}).items())],
            "events": self._store.events(run_id, limit=100),
            "report_available": bool(record.get("result")),
        }

    def deliverables(self, run_id: str) -> dict | None:
        record = self._store.get(run_id)
        if record is None:
            return None
        return {
            "run_id": run_id,
            "status": record["status"],
            "origin": record.get("origin"),
            "partial": record.get("partial") or {},
            "note": "partial 是各腿跑完时的交付物快照；任务失败/中断时靠它保留已完成的结果。",
        }

    def report(self, run_id: str) -> dict | None:
        record = self._store.get(run_id)
        if record is None:
            return None
        # RunStore 每次反序列化独立快照。只在返回时投影人审状态，保留原始 AI 输出。
        result = record.get("result") or {}
        if record.get("origin"):
            result["origin"] = record["origin"]
        final = result.get("final_report") or {}
        document = final.get("report_document")
        if record.get("origin") == "acceptance" and isinstance(document, dict):
            # 在展示和导出时注明来源，不修改原始报告快照。
            document["disclaimer"] = "验收归档，仅供科研复核，不作为现场处置依据。" + (document.get("disclaimer") or "")
        for kind, draft in (("advice", final.get("response_advice")), ("warning", result.get("warning_result"))):
            if not isinstance(draft, dict) or not draft.get("review_id"):
                continue
            from aegis.services.review import get_review_store

            try:
                item = get_review_store().get(draft["review_id"])
            except Exception:
                log.exception("[Runs] 无法读取任务 %s 的审核状态", run_id)
                item = None
            if not item or item.get("run_id") != run_id or item.get("kind") != kind:
                item = None
            status = item["status"] if item else "unavailable"
            draft["review_status"] = status
            if kind == "warning":
                draft["review_history"] = item["history"] if item else []
                if isinstance(draft.get("alert"), dict):
                    draft["alert"]["review_status"] = status
                continue
            accepted = item if status in {"reviewed", "published"} else None
            if accepted:
                draft["advice"] = accepted["advice"]
            for section in (final.get("report_document") or {}).get("sections") or []:
                if section.get("id") != "advice":
                    continue
                section["review_status"] = status
                if accepted:
                    # 保留类别及引用。数据缺口是单独的研究提示，不属于人审通过的建议。
                    original = section.get("items") or []
                    gaps = [row for row in original if row.get("kind_source") == "derived_from_gaps"]
                    source = [row for row in original if row.get("kind_source") != "derived_from_gaps"]
                    section["items"] = [
                        {
                            **(source[i] if i < len(source) else {"kind": "人工建议"}),
                            **row,
                            "review_status": status,
                            "is_formal": status == "published",
                        }
                        for i, row in enumerate(accepted["advice"])
                    ]
                    section["note"] = "建议内容来自对应人工审核单。"
                    if gaps:
                        section["notices"] = [*(section.get("notices") or []), *(f"待补数据（未经审核）：{row['text']}" for row in gaps)]
        return result

    def list(self, limit: int = 20, *, filters: RunFilters | None = None) -> list[dict]:
        self._reap_if_due()
        return self._store.summaries(limit, filters=filters)


_service: RunService | None = None


def get_run_service() -> RunService:
    """进程内单例（测试可用 `reset_run_service` 换掉）。"""
    global _service
    if _service is None:
        _service = RunService()
    return _service


def reset_run_service(service: RunService | None = None) -> None:
    global _service
    _service = service


def max_concurrency() -> int:
    raw = (os.environ.get("AEGIS_RUN_CONCURRENCY") or "2").strip()
    try:
        return max(1, min(5, int(raw)))
    except ValueError:
        return 2


__all__ = [
    "RunService",
    "agent_state_from_deliverable",
    "event_id_for",
    "get_run_service",
    "max_concurrency",
    "reset_run_service",
    "run_state_from_task_status",
]
