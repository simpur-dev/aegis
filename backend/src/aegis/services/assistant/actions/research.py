"""研究动作只操作研究任务，复用平台确认、权限与幂等控制。"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from aegis.agents.hazards.hazard_inference import infer_hazards
from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME
from aegis.domain.operator import OperatorRole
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
from aegis.services.runs.service import get_run_service
from aegis.services.runs.submission import HazardWorkflowRequest

_START = re.compile(r"^(?:请)?(?:帮我|替我)?(?:发起|启动|创建|提交|运行|开展)(?:一次|一个|一项)?")
_RUN_ID = re.compile(r"(?<![a-zA-Z0-9_])run_[a-f0-9]{16}(?![a-zA-Z0-9_])", re.I)
_TOPIC = re.compile(r"(?:多智能体|智能体)?(?:研究|研判)(?:任务|报告|进度|结果)|多智能体(?:研究|研判)|智能体研究|灾种闭环")
_STATUS = {"pending": "等待执行", "running": "执行中", "completed": "已完成", "partial": "部分完成", "failed": "执行失败"}
_EXAMPLE = "请明确一个区域和一个灾种，例如「发起多智能体研究 西藏波密 泥石流」。多灾种请在研究页选择。"


def match_research(text: str) -> str | None:
    if "run_" in text.lower():
        return "research.query"
    if _START.match(text) and (_TOPIC.search(text) or "研究" in text):
        return "research.start"
    if _TOPIC.search(text):
        return "research.query"
    return None


def research_args(action: str, text: str) -> tuple[dict, str]:
    if action == "research.query":
        ids = _RUN_ID.findall(text)
        if "run_" in text.lower() and (len(ids) != 1 or text.lower().count("run_") != 1):
            return {}, "请提供一个完整的研究任务编号（run_ 后接 16 位字符）。"
        return ({"run_id": ids[0].lower()} if ids else {}), ""
    # 只有明确命令才生成提案，区域不能从历史会话里猜。
    if not _START.match(text) or match_research(text) != action or len(text) > 500:
        return {}, _EXAMPLE
    inferred = infer_hazards(text)
    if len(inferred["hazards"]) != 1 or inferred["negated_terms"]:
        return {}, _EXAMPLE
    hazard = inferred["hazards"][0]
    # 目标说明可以跟在逗号后面。它保留在研究请求里，不能拼入地名。
    scope = re.split(r"[，,；;。]\s*(?=评估|分析|研判|考虑|关注|对比|调查|模拟|研究目的)", text, maxsplit=1)[0]
    region = _TOPIC.sub("", _START.sub("", scope))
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


class ResearchQueryParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = Field(default=None, pattern=r"^run_[a-f0-9]{16}$")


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
    row["status_label"] = _STATUS.get(row["status"] or "", "状态待核实")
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
        assert isinstance(params, ResearchStartParams)
        return ImpactPreview(
            channels=("多智能体研究",),
            warnings=(f"研究区域 {self._region(params)} · {HAZARD_CN_NAME[params.hazard_type]} · 不发送现场预警",),
            irreversible=("确认后创建一项后台研究任务，并按结果登记研究审核单。",),
        )

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, ResearchStartParams)
        record = await self._submit(
            HazardWorkflowRequest(
                region=self._region(params),
                hazard_type=params.hazard_type,
                user_request=params.user_request,
            )
        )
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

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, ResearchQueryParams)
        service = get_run_service()
        if not params.run_id:
            rows = [_summary(item) for item in service.list(limit=5)]
            summary = f"最近 {len(rows)} 项研究任务，点开可查看进度和报告。" if rows else "暂无后台研究任务。"
            return ActionResult(data={"research_runs": rows}, summary=summary)
        record = service.status(params.run_id)
        if record is None:
            return ActionResult(data={"research_runs": []}, summary="未找到指定的研究任务，请核对编号。")
        row = _summary(record)
        row["agents"] = [{"agent": a["agent"], "status": a.get("status")} for a in record["agents"]]
        summary = f"{row['region']} · {row['hazard_label']}研究{row['status_label']}。"
        if record["report_available"]:
            report = service.report(params.run_id) or {}
            final = report.get("final_report") or {}
            row["outcome"] = (final.get("assessment_outcome") or {}).get("label")
            if row["outcome"]:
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
