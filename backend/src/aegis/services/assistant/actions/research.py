"""研究动作只操作研究任务，复用平台确认、权限与幂等控制。"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from aegis.agents.hazards.hazard_inference import infer_hazards
from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME
from aegis.agents.hazards.study_kind import STUDIES, classify_study
from aegis.domain.operator import OperatorRole
from aegis.services.access import current_access
from aegis.services.assistant.actions.research_compare import compare_runs
from aegis.services.assistant.actions.research_filters import (
    STUDY_WORDS,
    TOPIC,
    ResearchQueryParams,
    normalize_study_scope,
    query_args,
    region_names,
)
from aegis.services.assistant.base import (
    Action,
    ActionContext,
    ActionDomain,
    ActionError,
    ActionResult,
    ActionSpec,
    ImpactPreview,
    ResolvedTargets,
)
from aegis.services.runs.evidence import input_version
from aegis.services.runs.ownership import ProjectStudyError, project_study
from aegis.services.runs.service import get_run_service
from aegis.services.runs.store import RunFilters
from aegis.services.runs.submission import HazardWorkflowRequest

_START = re.compile(
    r"^(?:请)?(?:帮我|替我)?(?:发起|启动|创建|提交|运行|开展)"
    r"(?!\s*(?:中|过|了|的|失败|成功|完成|状态|进度|结果|记录))(?:一次|一个|一项)?"
)
_STATUS = {"pending": "等待执行", "running": "执行中", "completed": "已完成", "partial": "部分完成", "failed": "执行失败"}
_EXAMPLE = "请明确一个区域和一个灾种，例如「发起多智能体研究 西藏波密 泥石流」。多灾种请在研究页选择。"


def _check_access(*, write: bool) -> None:
    access = current_access()
    if access is not None and (not access.project_id or (write and not access.can_start)):
        raise ActionError("E_RESEARCH_ACCESS", "当前身份没有相应的科研项目权限。")


def match_research(text: str) -> str | None:
    if "run_" in text.lower():
        return "research.query"
    if _START.match(text) and (TOPIC.search(text) or "研究" in text):
        return "research.start"
    if TOPIC.search(text) or (("研究" in text or "科研" in text) and re.search(r"最近|最新|比较|对比|查询|查看", text)):
        return "research.query"
    return None


def research_args(action: str, text: str, *, region_code: str | None = None) -> tuple[dict, str]:
    if action == "research.query":
        return query_args(text, region_code)
    # 只有明确命令才生成提案，区域不能从历史会话里猜。
    if not _START.match(text) or match_research(text) != action or len(text) > 500:
        return {}, _EXAMPLE
    inferred = infer_hazards(text)
    if len(inferred["hazards"]) != 1 or inferred["negated_terms"]:
        return {}, _EXAMPLE
    hazard = inferred["hazards"][0]
    # 目标说明可以跟在逗号后面。它保留在研究请求里，不能拼入地名。
    scope = re.split(r"[，,；;。]\s*(?=评估|分析|研判|考虑|关注|对比|调查|模拟|研究目的)", text, maxsplit=1)[0]
    region = STUDY_WORDS.sub("", TOPIC.sub("", normalize_study_scope(_START.sub("", scope))))
    if classify_study(text) == "reconstruction":
        dates = list(re.finditer(r"(?<!\d)(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})(?!\d)日?", text))
        if len(dates) > 1:
            return {}, "事件复原请一次指定一个日期。"
        if dates:
            try:
                date(*map(int, dates[0].groups()))
            except ValueError:
                return {}, "请核对复原日期。"
            region = region.replace(dates[0].group(), "")
    for term in sorted(inferred["matched_terms"][hazard], key=len, reverse=True):
        region = re.sub(re.escape(term), "", region, flags=re.I)
    region = re.sub(r"多智能体|研究|风险研判|风险评估|风险|灾种|区域|区划|[\s：:，,。]", "", region).strip("对的")
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,32}|[0-9]{6}", region) or re.search(
        r"发布|撤销|上报|删除|通知|演练|或者|以及|不要|确认|取消|所有|全部|最近|怎么|是否|评估|分析|对比|调查|模拟", region
    ):
        return {}, _EXAMPLE
    return {"region": region, "hazard_type": hazard, "user_request": text}, ""


class ResearchStartParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str = Field(pattern=r"^(?:[\u4e00-\u9fff]{2,32}|[0-9]{6})$")
    hazard_type: Literal["landslide", "rockfall", "debris_flow", "lake_outburst", "avalanche"]
    user_request: str = Field(min_length=1, max_length=500)


def _summary(record: dict) -> dict:
    row = {
        key: record.get(key)
        for key in (
            "run_id",
            "hazard_type",
            "region",
            "status",
            "task_status",
            "created_at",
            "human_review_required",
        )
    }
    row["hazard_label"] = HAZARD_CN_NAME.get(row["hazard_type"] or "", "灾种未识别")
    if kind := record.get("study_kind"):
        row["study_kind"] = kind
        row["study_label"] = STUDIES.get(kind, "研究类型待核实")
    row["status_label"] = _STATUS.get(row["status"] or "", "状态待核实")
    row["receipt_ref"] = f"/api/v1/hazards/runs/{row['run_id']}/evidence"
    version = record.get("input_version") or (record.get("request") or {}).get("input_version")
    if version:
        row["input_version"] = version
    if record.get("study_kind") == "live" and row["task_status"] == "insufficient_data":
        row["status_label"] = "已跳过"
    if record.get("origin"):
        row["origin"] = record["origin"]
    if record.get("outcome"):
        row["outcome"] = record["outcome"]
    if record.get("status") == "partial" and isinstance(record.get("partial_summary"), str):
        row["partial_summary"] = record["partial_summary"]
    return row


class ResearchStart(Action):
    spec = ActionSpec(
        name="research.start",
        title="发起多智能体研究",
        domain=ActionDomain.WORKFLOW,
        required_role=OperatorRole.DUTY,
        params=ResearchStartParams,
        needs_confirm=True,
        writes=True,
        previewable=True,
        example="发起多智能体研究 西藏波密 泥石流",
    )

    def __init__(
        self,
        submit: Callable[[HazardWorkflowRequest], Awaitable[dict[str, Any]]],
        resolve_code: Callable[[str], str | None],
    ) -> None:
        self._submit = submit
        self._resolve_code = resolve_code

    def _region(self, params: ResearchStartParams) -> str:
        region = self._resolve_code(params.region) if params.region.isdigit() else params.region
        if not region:
            raise ActionError("E_RESEARCH_REGION", "站点表无法确认该区划，请改用明确的地名。")
        return region

    async def preview(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ImpactPreview:
        _check_access(write=True)
        assert isinstance(params, ResearchStartParams)
        try:
            kind = project_study(params.model_dump()) if current_access() else classify_study(params.user_request)
        except ProjectStudyError as exc:
            raise ActionError("E_RESEARCH_OFFLINE_ONLY", str(exc)) from exc
        if kind in STUDIES:
            return ImpactPreview(
                channels=("多智能体研究",),
                warnings=(f"{self._region(params)} · {HAZARD_CN_NAME[params.hazard_type]} · {STUDIES[kind]}",),
                irreversible=("现场实时研判已跳过。" if kind == "live" else "确认后仅核验本地资料，生成研究报告，不发送现场预警。",),
            )
        return ImpactPreview(
            channels=("多智能体研究",),
            warnings=(f"研究区域 {self._region(params)} · {HAZARD_CN_NAME[params.hazard_type]} · 不发送现场预警",),
            irreversible=("确认后创建一项后台研究任务，并按结果登记研究审核单。",),
        )

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        _check_access(write=True)
        assert isinstance(params, ResearchStartParams)
        request = HazardWorkflowRequest(
            region=self._region(params),
            hazard_type=params.hazard_type,
            user_request=params.user_request,
        )
        try:
            if current_access():
                kind = project_study(request.model_dump())
                if not ctx.input_version or ctx.input_version != await asyncio.to_thread(input_version, kind):
                    raise ActionError("E_RESEARCH_VERSION", "研究输入版本已变化或无法核验，请重新发起研究。")
                request._approved_version = ctx.input_version
            record = await self._submit(request)
        except ProjectStudyError as exc:
            raise ActionError("E_RESEARCH_VERSION", str(exc)) from exc
        except PermissionError as exc:
            raise ActionError("E_RESEARCH_ACCESS", "项目权限已变化，请重新确认。") from exc
        return ActionResult(data={"research_runs": [_summary(record)]}, summary="已提交后台研究，可查看进度及报告。")


class ResearchQuery(Action):
    spec = ActionSpec(
        name="research.query",
        title="查询研究任务与报告",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=ResearchQueryParams,
        example="查询最近的多智能体研究任务",
    )

    def __init__(self, resolve_code: Callable[[str], str | None] | None = None) -> None:
        self._resolve_code = resolve_code

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        _check_access(write=False)
        assert isinstance(params, ResearchQueryParams)
        region = params.region
        if region and region.isdigit():
            region = self._resolve_code(region) if self._resolve_code else None
            if not region:
                raise ActionError("E_RESEARCH_REGION", "站点表无法确认该区划，请改用明确的地名。")
        filters = RunFilters(
            include_outcome=not params.run_id,
            run_id=params.run_id,
            regions=region_names(region) if region else None,
            hazard_type=params.hazard_type,
            study_kind=params.study_kind,
            status=params.status,
            created_from=params.created_from,
            created_before=params.created_before,
        )
        service = get_run_service()
        if params.compare:
            if params.run_id:
                records = [
                    row
                    for rid in (params.run_id, params.other_run_id)
                    for row in service.list(limit=1, filters=replace(filters, run_id=rid))
                ]
            else:
                records = service.list(limit=2, filters=filters)
            ids = [r["run_id"] for r in records]
            if ctx.verify_research:
                comparison = await asyncio.to_thread(compare_runs, service.store, ids, verification=True)
            else:
                comparison = await asyncio.to_thread(compare_runs, service.store, ids)
            if (
                len(records) == 2
                and records[0].get("study_kind") != records[1].get("study_kind")
                and records[0].get("region") == records[1].get("region")
                and records[0].get("hazard_type") == records[1].get("hazard_type")
                and re.fullmatch(r"[\u4e00-\u9fff]{2,24}", records[0].get("region") or "")
            ):
                hazard = HAZARD_CN_NAME.get(records[0]["hazard_type"])
                if hazard:
                    comparison["suggestions"] = [
                        {
                            "label": STUDIES[r["study_kind"]],
                            "question": f"对比{r['region']}最近两次已完成的{hazard}{STUDIES[r['study_kind']]}研究任务",
                        }
                        for r in records
                        if r.get("study_kind") in ("terrain", "history")
                    ]
            return ActionResult(
                data={"research_runs": [_summary(row) for row in records], "comparison": comparison}, summary=comparison["summary"]
            )
        records = service.list(limit=params.limit, filters=filters)
        if not params.run_id:
            rows = [_summary(item) for item in records]
            labels = [
                region,
                HAZARD_CN_NAME.get(params.hazard_type or ""),
                STUDIES.get(params.study_kind or ""),
                _STATUS.get(params.status or ""),
            ]
            if params.created_from or params.created_before:
                labels.append("指定创建时段")
            scope = " · ".join(label for label in labels if label)
            summary = f"最近 {len(rows)} 项研究任务，点开可查看进度和报告。" if rows else "暂无后台研究任务。"
            if scope:
                summary = f"{scope} · {summary}" if rows else f"{scope} · 暂无符合条件的研究任务。"
            return ActionResult(data={"research_runs": rows}, summary=summary)
        record = service.status(params.run_id) if records else None
        if record is None or (params.status and record["status"] != params.status):
            return ActionResult(data={"research_runs": []}, summary="未找到指定的研究任务，请核对编号和筛选条件。")
        row = _summary(record)
        row["agents"] = [{"agent": a["agent"], "status": a.get("status")} for a in record["agents"]]
        summary = f"{row['region']} · {row['hazard_label']}研究{row['status_label']}。"
        if record["report_available"]:
            report = service.report(params.run_id) or {}
            final = report.get("final_report") or {}
            row["outcome"] = (final.get("assessment_outcome") or {}).get("label")
            if final.get("study"):
                summary += f"{row['outcome']}。{final['study']['summary']}"
            elif row["outcome"]:
                summary += f"研判结论：{row['outcome']}。"
            row["reviews"] = [
                {"label": label, "review_id": detail["review_id"], "status": detail.get("review_status")}
                for label, detail in (
                    ("防范建议", final.get("response_advice") or {}),
                    ("风险提示", report.get("warning_result") or {}),
                )
                if detail.get("review_id") and detail.get("review_status") != "unavailable"
            ]
        return ActionResult(data={"research_runs": [row]}, summary=summary)
