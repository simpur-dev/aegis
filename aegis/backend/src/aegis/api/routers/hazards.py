"""灾种闭环入口：一次完整的 取数 → 研判 → 仿真 → 预警 → 审计 编排（演练/研判请求形态）。

闭环在总线上的身份是 `plan.hazard_workflow` 这一项能力（本体 `plan.loop01`）。平台收到
请求后经网关派一条标准请求，等闭环交回报告——闭环内部对五个兄弟本体的派单**同样走总线**，
这条端点因此也是"全部智能体都接总线"的一块拼图：没有它，闭环编排就没有平台侧的请求入口。

它是**演练/研判请求形态**，不是生产预警热路径：闭环产出的预警是草稿（`alert_status=draft`），
仿真腿全程 mock 标记；生产链路仍走 `pipeline/stages.py` 的逐段派发。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import asyncio
import os

from aegis.agents.hazards.hazard_inference import resolve_request_hazards
from aegis.api.deps import get_container
from aegis.container import PlatformContainer
from aegis.domain.enums import Action, AgentType
from aegis.domain.messages import new_trace_id
from aegis.errors import AegisError

#: 闭环五条腿串行跑，LLM 档一次 11–20s，全程可能到分钟级。AgentMessage 的
#: `deadline_ms` 上限是 600_000，这里给请求方留旋钮但封在契约上限内。
_MAX_DEADLINE_MS = 600_000
_DEFAULT_DEADLINE_MS = 300_000


class HazardWorkflowRequest(BaseModel):
    """灾种闭环入参。`hazard_type` 显式必填——闭环不猜灾种。"""

    hazard_type: str = Field(min_length=2, max_length=32)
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
    #: 用户可选上传的图片 id 列表（先经 /api/v1/hazards/images 上传取得）。空=纯文本分析。
    image_ids: list[str] = Field(default_factory=list, max_length=6)
    timeout_ms: int = Field(default=_DEFAULT_DEADLINE_MS, ge=5_000, le=_MAX_DEADLINE_MS)


class HazardMultiWorkflowRequest(BaseModel):
    """多灾种闭环入参（阶段 18）。

    `hazard_types` 显式指定优先；不指定时从 `user_request` 里识别（只认五类灾种）。
    兼容字段 `hazard_type`：单灾种调用方可以继续用它。
    """

    hazard_types: list[str] = Field(default_factory=list, max_length=5)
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


def _register_review(payload: dict[str, Any]) -> None:
    """闭环返回后登记人工审核单，并把 review_id 回填进报告。

    登记放在 API 层（L4）而不是灾种模块：灾种模块是总线上的一条独立服务，
    只依赖契约面，不 import `aegis.services`。这里只做"把已有 AI 草稿登记为待审"，
    不新增任何结论。

    两张待审单（如果都生成）分开登记：
    - `final_report.response_advice`：防范建议草稿；
    - `warning_result`（research_advisory）：研究性风险提示草稿。
    """
    final_report = payload.get("final_report") or {}
    advice = final_report.get("response_advice") or {}
    try:
        from aegis.services.review import get_review_store

        store = get_review_store()
        if advice and (advice.get("advice") or []):
            item = store.create(
                event_id=str(payload.get("event_id") or ""),
                hazard_type=str(payload.get("hazard_type") or ""),
                region=str(payload.get("region") or ""),
                ai_analysis=_review_analysis(payload, final_report, advice),
                ai_advice=advice,
            )
            advice["review_id"] = item["review_id"]
            advice["review_status"] = item["status"]

        warning = payload.get("warning_result") or {}
        if (
            warning.get("warning_type") == "research_advisory"
            and not warning.get("review_id")
            and (warning.get("prevention_advice") or [])
        ):
            item = store.create(
                event_id=str(payload.get("event_id") or ""),
                hazard_type=str(payload.get("hazard_type") or ""),
                region=str(payload.get("region") or ""),
                ai_analysis={
                    "warning_type": warning.get("warning_type"),
                    "evidence_summary": warning.get("evidence_summary") or [],
                    "missing_data": warning.get("missing_data") or [],
                    "uncertainty": warning.get("uncertainty") or [],
                },
                ai_advice={
                    "advice": warning.get("prevention_advice") or [],
                    "knowledge_refs": warning.get("matched_knowledge") or [],
                },
            )
            warning["review_id"] = item["review_id"]
            warning["review_status"] = item["status"]
            warning["review_history"] = item.get("history") or []
            alert = warning.get("alert")
            if isinstance(alert, dict):
                alert["review_id"] = item["review_id"]
                alert["review_status"] = item["status"]
    except Exception:  # 审核登记失败不影响研判结果返回（只是没有待审单）
        pass


def _review_analysis(payload: dict[str, Any], final_report: dict[str, Any], advice: dict[str, Any]) -> dict[str, Any]:
    """审核单要看到的全部事实：研判结论、证据来源、不确定性、待人工确认的问题。

    阶段 19 / P6：原来只有研判快照，审核人看不到证据与待确认问题——这里补齐。
    只搬运既有事实，不新增结论。
    """
    evidence = final_report.get("evidence_summary") or {}
    research = final_report.get("research_evidence") or {}
    feedback = payload.get("feedback_result") or {}
    analysis = dict(advice.get("review_analysis") or {})
    analysis.update(
        {
            "assessment_outcome": final_report.get("assessment_outcome") or {},
            "uncertainties": list((payload.get("risk_result") or {}).get("uncertainties") or [])[:12],
            "missing_key_data": list(evidence.get("missing_key_data") or [])[:12],
            "decisive_missing": list(evidence.get("decisive_missing") or [])[:12],
            "evidence_sources": {
                "historical_case_count": evidence.get("historical_case_count"),
                "region_scope": (research.get("local") or {}).get("region_scope") if isinstance(research.get("local"), dict) else None,
                "cross_region_count": len(evidence.get("cross_region_analogs") or []),
                "academic_count": (research.get("academic") or {}).get("count") if isinstance(research.get("academic"), dict) else None,
                "unverified_count": (research.get("unverified") or {}).get("count") if isinstance(research.get("unverified"), dict) else None,
                "literature_count": len(((research.get("literature") or {}) or {}).get("records") or [])
                if isinstance(research.get("literature"), dict)
                else 0,
                "data_gaps": list(research.get("gaps") or [])[:8],
            },
            # 待人工确认的问题：反馈腿查出的可行动问题 + 未解决事项
            "open_questions": [
                {
                    "category": item.get("category"),
                    "severity": item.get("severity"),
                    "description": str(item.get("description") or "")[:200],
                }
                for item in (feedback.get("feedback_items") or [])
                if isinstance(item, dict) and item.get("severity") != "info"
            ][:10],
            "unresolved_issues": list(final_report.get("unresolved_issues") or [])[:10],
            "human_review_required": bool(payload.get("human_review_required")),
            "note": "以上为待审核的事实快照；审核意见与结论由人工给出。",
        }
    )
    return analysis


def build_router() -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/hazards/workflow", tags=["hazards"])
    async def hazards_workflow(payload: HazardWorkflowRequest, ctn: PlatformContainer = Depends(get_container)) -> dict[str, Any]:
        """运行一次灾种闭环，返回闭环报告（五腿交付物 + 任务状态 + 错误历史）。

        闭环找不到承接本体（灾种模块没装配）或某条腿超期/报错时，闭环报告里会如实
        记录（`task_status` / `error_history`）——只有"闭环本体根本不在册"才走 503。
        """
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
    async def hazards_workflow_multi(payload: HazardMultiWorkflowRequest, ctn: PlatformContainer = Depends(get_container)) -> dict[str, Any]:
        """一次请求研判多个灾种：每个灾种**独立**跑完整闭环，不合并成单一结论。

        灾种来源：显式 `hazard_types` 优先；否则从 `user_request` 识别（只认五类）。
        识别不到就 422 并说明——**不猜灾种**。某个灾种失败不影响其他灾种的结果。
        """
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
                "task_status": (
                    "completed"
                    if len(completed) == len(results)
                    else "failed"
                    if not produced
                    else "partially_completed"
                ),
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
        from aegis.services.runs import get_run_service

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

        service = get_run_service()
        service.bind(ctn, post_process=_register_review)
        runs = []
        for hazard in hazards:
            single = payload.single_payload(hazard)
            record = await service.create(single.model_dump())
            runs.append(
                {
                    "run_id": record["run_id"],
                    "hazard_type": hazard,
                    "status": record["status"],
                    "created_at": record["created_at"],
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
