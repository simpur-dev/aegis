"""灾种闭环入口：一次完整的 取数 → 研判 → 仿真 → 预警 → 审计 编排（演练/研判请求形态）。

闭环在总线上的身份是 `plan.hazard_workflow` 这一项能力（本体 `plan.loop01`）。平台收到
请求后经网关派一条标准请求，等闭环交回报告——闭环内部对五个兄弟本体的派单**同样走总线**，
这条端点因此也是"全部智能体都接总线"的一块拼图：没有它，闭环编排就没有平台侧的请求入口。

它是**演练/研判请求形态**，不是生产预警热路径：闭环产出的预警是草稿（`alert_status=draft`），
仿真腿全程 mock 标记；生产链路仍走 `pipeline/stages.py` 的逐段派发。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from aegis.agents.hazards.hazard_inference import resolve_request_hazards
from aegis.agents.hazards.study_kind import StudyKind
from aegis.api.deps import get_container
from aegis.api.routers.hazards_image import validate_image_ids
from aegis.container import PlatformContainer
from aegis.domain.enums import Action, AgentType
from aegis.domain.messages import new_trace_id
from aegis.errors import AegisError
from aegis.services.access import current_access
from aegis.services.runs.ownership import ProjectStudyError, project_study
from aegis.services.runs.submission import (
    _DEFAULT_DEADLINE_MS,
    _MAX_DEADLINE_MS,
    HazardWorkflowRequest,
    _register_review,
    resolve_duty_region,
    submit_research_run,
)
from aegis.services.runs.submission import (
    _review_analysis as _review_analysis,
)


class HazardMultiWorkflowRequest(BaseModel):
    """多灾种闭环入参（阶段 18）。

    `hazard_types` 显式指定优先；不指定时从 `user_request` 里识别（只认五类灾种）。
    兼容字段 `hazard_type`：单灾种调用方可以继续用它。
    """

    model_config = ConfigDict(extra="forbid")
    hazard_types: list[str] = Field(default_factory=list, max_length=5)
    study_kind: StudyKind = "auto"
    hazard_type: str = Field(default="", max_length=32)
    task_type: str = Field(
        default="full_analysis",
        pattern="^(full_analysis|data_only|risk_only|simulation_only|warning_only|feedback_only)$",
    )
    region: str = Field(default="", max_length=64)
    user_request: str = Field(default="", max_length=2000)
    event_id: str = Field(default="", pattern=r"^(evt_[0-9a-f]{12})?$")
    analysis_time: str = Field(default="", max_length=40)
    require_simulation: bool = False
    preset_scenario_configs: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    image_ids: list[str] = Field(default_factory=list, max_length=6)
    timeout_ms: int = Field(default=_DEFAULT_DEADLINE_MS, ge=5_000, le=_MAX_DEADLINE_MS)

    def single_payload(self, hazard_type: str) -> HazardWorkflowRequest:
        return HazardWorkflowRequest(
            hazard_type=hazard_type,
            task_type=self.task_type,
            study_kind=self.study_kind,
            region=self.region,
            user_request=self.user_request,
            event_id="",  # 事件号由各灾种闭环各自生成，避免多灾种共用一个号
            analysis_time=self.analysis_time,
            require_simulation=self.require_simulation,
            preset_scenario_configs=self.preset_scenario_configs,
            image_ids=self.image_ids,
            timeout_ms=self.timeout_ms,
        )


def _multi_concurrency() -> int:
    raw = (os.environ.get("AEGIS_MULTI_HAZARD_CONCURRENCY") or "2").strip()
    try:
        value = int(raw)
    except ValueError:
        return 2
    return max(1, min(value, 5))


def _require_legacy_workflow() -> None:
    if current_access() is not None:
        raise HTTPException(403, detail={"code": "RESEARCH_RUN_REQUIRED", "message": "已认证的项目请通过研究任务运行离线专题。"})


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/hazards/study-region", tags=["hazards"])
    def study_region(
        region_code: str = Query(pattern=r"^[0-9]{6}$"),
        ctn: PlatformContainer = Depends(get_container),
    ) -> dict[str, Any]:
        """平台区划码是站点台账内部编号，不能直接当作外部行政编码。"""
        region = resolve_duty_region(ctn.settings, region_code)
        return {"region_code": region_code, "region": region, "source": "stations.csv"}

    @router.get("/api/v1/hazards/literature/pages", tags=["hazards"])
    def literature_pages(q: str = Query(min_length=2, max_length=64), version: str = Query(pattern=r"^[0-9a-f]{64}$")) -> dict[str, Any]:
        """按报告的导入版本查找原文页码。命中页只用于核查，不构成报告引用。"""
        from aegis.agents.hazards.literature import search_pages

        try:
            return search_pages(q, version)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/api/v1/hazards/workflow", tags=["hazards"])
    async def hazards_workflow(payload: HazardWorkflowRequest, ctn: PlatformContainer = Depends(get_container)) -> dict[str, Any]:
        """运行一次灾种闭环，返回闭环报告（五腿交付物 + 任务状态 + 错误历史）。

        闭环找不到承接本体（灾种模块没装配）或某条腿超期/报错时，闭环报告里会如实
        记录（`task_status` / `error_history`）——只有"闭环本体根本不在册"才走 503。
        """
        _require_legacy_workflow()
        validate_image_ids(payload.image_ids)
        try:
            reply = await ctn.gateway.dispatch(
                AgentType.PLAN,
                Action.PLAN_HAZARD_WORKFLOW,
                payload.model_dump(exclude={"timeout_ms"}),
                trace_id=new_trace_id(),
                capability="hazard_workflow",
                deadline_ms=payload.timeout_ms,
                ttl_ms=payload.timeout_ms + 5_000,
                priority=2,
            )
        except AegisError as exc:
            raise HTTPException(status_code=503, detail={"code": exc.code.value, "message": exc.message}) from exc
        payload_out = dict(reply.payload)
        _register_review(payload_out)
        return payload_out

    @router.post("/api/v1/hazards/workflow/multi", tags=["hazards"])
    async def hazards_workflow_multi(
        payload: HazardMultiWorkflowRequest, ctn: PlatformContainer = Depends(get_container)
    ) -> dict[str, Any]:
        """一次请求研判多个灾种：每个灾种**独立**跑完整闭环，不合并成单一结论。

        灾种来源：显式 `hazard_types` 优先；否则从 `user_request` 识别（只认五类）。
        识别不到就 422 并说明——**不猜灾种**。某个灾种失败不影响其他灾种的结果。
        """
        _require_legacy_workflow()
        validate_image_ids(payload.image_ids)
        explicit = list(payload.hazard_types) or ([payload.hazard_type] if payload.hazard_type else [])
        resolved = resolve_request_hazards(explicit, payload.user_request)
        hazards = resolved["hazards"]
        if not hazards:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "HAZARD_NOT_IDENTIFIED",
                    "message": (
                        "没有确定要研判的灾种：请在 hazard_types 里指定（只支持滑坡/崩塌危岩/泥石流/冰岩雪崩/冰湖溃决），"
                        "或在研究内容里写明灾种。"
                    ),
                    "invalid_hazard_names": resolved.get("invalid") or [],
                    "out_of_scope_terms": (resolved.get("inferred") or {}).get("out_of_scope_terms") or [],
                },
            )

        semaphore = asyncio.Semaphore(_multi_concurrency())

        async def _run_one(hazard_type: str) -> dict[str, Any]:
            single = payload.single_payload(hazard_type)
            async with semaphore:
                try:
                    reply = await ctn.gateway.dispatch(
                        AgentType.PLAN,
                        Action.PLAN_HAZARD_WORKFLOW,
                        single.model_dump(exclude={"timeout_ms"}),
                        trace_id=new_trace_id(),
                        capability="hazard_workflow",
                        deadline_ms=single.timeout_ms,
                        ttl_ms=single.timeout_ms + 5_000,
                        priority=2,
                    )
                except AegisError as exc:
                    return {
                        "hazard_type": hazard_type,
                        "task_status": "failed",
                        "agent_status": {},
                        "error_message": f"闭环本体不可用或派单失败：{exc.message}",
                        "error_code": exc.code.value,
                        "final_report": {},
                    }
            out = dict(reply.payload)
            _register_review(out)
            return out

        results = await asyncio.gather(*[_run_one(hazard) for hazard in hazards])

        # "跑出了结果"与"完全失败"必须分开：证据核查查出问题会让单个灾种落到
        # needs_human_review / partially_completed / insufficient_data —— 那是**有结果待复核**，
        # 不是失败；把它们算进 failed 会把一次正常研判显示成"全盘失败"。
        # 结论先行（阶段 20）：多灾种时把每个灾种的结论抽出来放在聚合里，前端先看这一屏
        conclusions = []
        for item in results:
            document = ((item.get("final_report") or {}).get("report_document")) or {}
            section = next(
                (part for part in (document.get("sections") or []) if isinstance(part, dict) and part.get("id") == "conclusion"),
                {},
            )
            conclusions.append(
                {
                    "hazard_type": item.get("hazard_type"),
                    "task_status": item.get("task_status"),
                    "headline": section.get("headline", ""),
                    "level_code": section.get("level_code", "undetermined"),
                    "level_cn": section.get("level_cn", "无法判断"),
                    "level_rank": section.get("level_rank", 0),
                    "level_note": section.get("level_note", ""),
                    "outcome": section.get("outcome", {}),
                    "condition_signal": section.get("condition_signal", {}),
                    "key_gaps": section.get("key_gaps", []),
                    "top_requests": section.get("top_requests", []),
                    "user_provided": section.get("user_provided", {}),
                    "banner": section.get("banner", ""),
                }
            )

        produced_statuses = {"completed", "partially_completed", "needs_human_review", "insufficient_data"}
        completed = [item["hazard_type"] for item in results if item.get("task_status") == "completed"]
        produced = [item["hazard_type"] for item in results if item.get("task_status") in produced_statuses]
        failed = [item["hazard_type"] for item in results if item.get("task_status") == "failed"]
        return {
            "region": payload.region,
            "user_request": payload.user_request,
            "hazard_types": hazards,
            "hazard_resolution": resolved,
            "results": results,
            "aggregate": {
                "task_status": ("completed" if len(completed) == len(results) else "failed" if not produced else "partially_completed"),
                "conclusions": conclusions,
                "completed_hazards": completed,
                "produced_hazards": produced,
                "failed_hazards": failed,
                "human_review_required": any(bool(item.get("human_review_required")) for item in results),
                "note": "各灾种**独立研判**：本响应不把多个灾种合并成单一风险结论，逐条见 results。",
            },
        }

    # ======================================================================
    # 异步研判任务（阶段 19 / P2）：创建 → 后台执行 → 查状态/阶段结果 → 取最终报告
    # ======================================================================

    @router.post("/api/v1/hazards/runs", tags=["hazards"], status_code=202)
    async def create_hazard_run(payload: HazardMultiWorkflowRequest, ctn: PlatformContainer = Depends(get_container)) -> dict[str, Any]:
        """创建研判任务并立即返回 run_id；闭环在后台执行。

        灾种解析口径与同步多灾种端点一致：显式 `hazard_types` 优先，否则从研究内容识别
        （只认五类；识别不到 422，不猜）。多灾种时**每个灾种一个独立任务**。
        """
        if current_access():
            try:
                project_study(payload.model_dump())
            except ProjectStudyError as exc:
                raise HTTPException(422, detail={"code": "RESEARCH_OFFLINE_ONLY", "message": str(exc)}) from exc
            except PermissionError as exc:
                raise HTTPException(403, detail={"code": "RESEARCH_START_FORBIDDEN"}) from exc
        validate_image_ids(payload.image_ids)
        explicit = list(payload.hazard_types) or ([payload.hazard_type] if payload.hazard_type else [])
        resolved = resolve_request_hazards(explicit, payload.user_request)
        hazards = resolved["hazards"]
        if not hazards:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "HAZARD_NOT_IDENTIFIED",
                    "message": (
                        "没有确定要研判的灾种：请在 hazard_types 里指定（只支持滑坡/崩塌危岩/泥石流/冰岩雪崩/冰湖溃决），"
                        "或在研究内容里写明灾种。"
                    ),
                    "invalid_hazard_names": resolved.get("invalid") or [],
                    "out_of_scope_terms": (resolved.get("inferred") or {}).get("out_of_scope_terms") or [],
                },
            )

        runs = []
        for hazard in hazards:
            single = payload.single_payload(hazard)
            try:
                record = await submit_research_run(ctn, single)
            except ProjectStudyError as exc:
                raise HTTPException(409, detail={"code": "RESEARCH_INPUT_UNAVAILABLE", "message": str(exc)}) from exc
            except PermissionError as exc:
                raise HTTPException(403, detail={"code": "RESEARCH_START_FORBIDDEN"}) from exc
            runs.append(
                {
                    "run_id": record["run_id"],
                    "hazard_type": hazard,
                    "status": record["status"],
                    "created_at": record["created_at"],
                    "input_version": (record.get("request") or {}).get("input_version"),
                }
            )
        return {
            "runs": runs,
            "hazard_types": hazards,
            "hazard_resolution": resolved,
            "poll": "/api/v1/hazards/runs/{run_id}",
            "note": "任务已在后台执行；状态与各 Agent 进度请轮询 poll 指向的端点（进度是真实执行事件，不是定时动画）。",
        }

    @router.get("/api/v1/hazards/runs", tags=["hazards"])
    async def list_hazard_runs(limit: int = 20) -> dict[str, Any]:
        """最近的任务列表（页面刷新后据此找回任务）。"""
        from aegis.services.runs import get_run_service

        return {"runs": get_run_service().list(limit=max(1, min(100, int(limit))))}

    @router.get("/api/v1/hazards/runs/{run_id}", tags=["hazards"])
    async def get_hazard_run(run_id: str) -> dict[str, Any]:
        """任务状态 + 各 Agent 真实状态 + 最近进度事件。"""
        from aegis.services.runs import get_run_service

        record = get_run_service().status(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail={"code": "RUN_NOT_FOUND", "message": f"没有这个任务：{run_id}"})
        return record

    @router.get("/api/v1/hazards/runs/{run_id}/deliverables", tags=["hazards"])
    async def get_hazard_run_deliverables(run_id: str) -> dict[str, Any]:
        """各腿已完成交付物的快照（任务失败/中断时靠它保留成果）。"""
        from aegis.services.runs import get_run_service

        record = get_run_service().deliverables(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail={"code": "RUN_NOT_FOUND", "message": f"没有这个任务：{run_id}"})
        return record

    @router.get("/api/v1/hazards/runs/{run_id}/evidence", tags=["hazards"])
    async def get_research_receipt(run_id: str) -> dict[str, Any]:
        """本次运行封存的输入与产物回执，旧任务不补推来源。"""
        from aegis.services.runs import get_run_service

        receipt = await asyncio.to_thread(get_run_service().store.evidence, run_id)
        if receipt is None:
            raise HTTPException(404, detail={"code": "RUN_NOT_FOUND", "message": "研究任务不存在"})
        return receipt

    @router.get("/api/v1/hazards/runs/{run_id}/report", tags=["hazards"])
    async def get_hazard_run_report(run_id: str) -> dict[str, Any]:
        """最终报告（任务未结束时 409，不返回半成品冒充结论）。"""
        from aegis.services.runs import get_run_service

        service = get_run_service()
        record = service.status(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail={"code": "RUN_NOT_FOUND", "message": f"没有这个任务：{run_id}"})
        if record["status"] in {"pending", "running"}:
            raise HTTPException(
                status_code=409,
                detail={"code": "RUN_NOT_FINISHED", "message": "任务还没跑完；先看 /runs/{run_id} 的状态与阶段结果"},
            )
        return service.report(run_id) or {}

    # ======================================================================
    # 正式报告导出（阶段 19 / P6）：Markdown / HTML（可直接另存为 PDF）
    # ======================================================================

    @router.get("/api/v1/hazards/runs/{run_id}/export", tags=["hazards"])
    async def export_hazard_run(run_id: str, format: str = "markdown") -> dict[str, Any]:
        """把已完成任务的八段式报告导出成 Markdown / HTML。

        建议段会如实印出审核状态：未经人工审核的建议永远不会被导出成"正式建议"。
        """
        from aegis.agents.hazards.manager_agent.report_export import render_html, render_markdown
        from aegis.services.runs import get_run_service

        access = current_access()
        if access is not None and (not access.project_id or not access.can_export):
            raise HTTPException(403, detail={"code": "RESEARCH_EXPORT_FORBIDDEN"})
        service = get_run_service()
        record = service.status(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail={"code": "RUN_NOT_FOUND", "message": f"没有这个任务：{run_id}"})
        if record["status"] in {"pending", "running"}:
            raise HTTPException(status_code=409, detail={"code": "RUN_NOT_FINISHED", "message": "任务还没跑完，不能导出正式报告"})
        report = service.report(run_id) or {}
        document = ((report.get("final_report") or {}).get("report_document")) or {}
        if not document.get("sections"):
            raise HTTPException(status_code=409, detail={"code": "REPORT_DOCUMENT_MISSING", "message": "该任务没有八段式报告文档"})
        advice = ((report.get("final_report") or {}).get("response_advice")) or {}
        review = {"status": advice.get("review_status")}
        if format == "html":
            return {"format": "html", "content": render_html(document, review=review), "filename": f"{run_id}.html"}
        if format == "json":
            return {"format": "json", "content": document, "filename": f"{run_id}.json"}
        return {"format": "markdown", "content": render_markdown(document, review=review), "filename": f"{run_id}.md"}

    @router.post("/api/v1/hazards/reports/export", tags=["hazards"])
    async def export_report_document(payload: dict[str, Any]) -> dict[str, Any]:
        """同步链路的导出入口：直接对一份八段式报告文档渲染（不落库、不新增结论）。"""
        from aegis.agents.hazards.manager_agent.report_export import render_html, render_markdown

        if current_access() is not None:
            raise HTTPException(403, detail={"code": "RESEARCH_EXPORT_RUN_REQUIRED", "message": "请从当前项目的研究任务按编号导出。"})
        document = payload.get("report_document") if isinstance(payload.get("report_document"), dict) else payload
        if not isinstance(document, dict) or not document.get("sections"):
            raise HTTPException(status_code=422, detail={"code": "REPORT_DOCUMENT_REQUIRED", "message": "需要带 sections 的八段式报告文档"})
        review = payload.get("review") if isinstance(payload.get("review"), dict) else None
        return {
            "markdown": render_markdown(document, review=review),
            "html": render_html(document, review=review),
            "note": "建议段的审核状态按传入的 review.status 渲染；未传时按 ai_draft（未经人工审核）。",
        }

    return router
