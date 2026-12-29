"""研究页与助手共用的任务提交、区划解析及审核登记。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from aegis.agents.hazards.study_kind import StudyKind, classify_study
from aegis.services.runs.service import get_run_service

if TYPE_CHECKING:
    from aegis.config import Settings
    from aegis.container import PlatformContainer

log = logging.getLogger(__name__)

#: 闭环五条腿串行跑，LLM 档一次 11–20s，全程可能到分钟级。AgentMessage 的
#: `deadline_ms` 上限是 600_000，这里给请求方留旋钮但封在契约上限内。
_MAX_DEADLINE_MS = 600_000
_DEFAULT_DEADLINE_MS = 300_000


class HazardWorkflowRequest(BaseModel):
    """灾种闭环入参。`hazard_type` 显式必填——闭环不猜灾种。"""

    model_config = ConfigDict(extra="forbid")
    # Assigned by the assistant from the server-side approval, never a client field.
    _approved_version: str = PrivateAttr(default="")
    hazard_type: str = Field(min_length=2, max_length=32)
    study_kind: StudyKind = "auto"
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


def resolve_duty_region(settings: Settings, region_code: str) -> str | None:
    """平台编号仅按站点台账解析，禁止用外部行政编码反查同号区域。"""
    import csv

    from aegis.services.map_weather import _hourly_paths

    stations, _ = _hourly_paths(settings)
    suffix = "县域降水代理点"
    try:
        with stations.open(encoding="utf-8-sig", newline="") as handle:
            names = {
                row["name_zh"].strip().removesuffix(suffix).strip()
                for row in csv.DictReader(handle)
                if row.get("region_code") == region_code and (row.get("name_zh") or "").strip().endswith(suffix)
            }
    except (OSError, UnicodeError, csv.Error):
        names = set()
    region = next(iter(names)) if len(names) == 1 else None
    return region or None


async def submit_research_run(container: PlatformContainer, request: HazardWorkflowRequest) -> dict[str, Any]:
    service = get_run_service()
    service.bind(container, post_process=_register_review)
    payload = request.model_dump()
    if request.study_kind == "auto" and request.task_type == "full_analysis" and not request.require_simulation:
        payload["study_kind"] = classify_study(request.user_request)
    return await service.create(payload, approved_version=request._approved_version)


def _register_review(payload: dict[str, Any]) -> None:
    """闭环返回后登记人工审核单，并把 review_id 回填进报告。

    登记由任务服务统一负责。灾种模块是总线上的一条独立服务，
    只依赖契约面，不 import `aegis.services`。这里只做"把已有 AI 草稿登记为待审"，
    不新增任何结论。

    两张待审单（如果都生成）分开登记：
    - `final_report.response_advice`：防范建议草稿；
    - `warning_result`（research_advisory）：研究性风险提示草稿。
    """
    final_report = payload.get("final_report") or {}
    if final_report.get("study"):
        return
    advice = final_report.get("response_advice") or {}
    try:
        from aegis.services.review import get_review_store

        store = get_review_store()
        if advice and not advice.get("review_id") and advice.get("advice"):
            item = store.create(
                event_id=str(payload.get("event_id") or ""),
                hazard_type=str(payload.get("hazard_type") or ""),
                region=str(payload.get("region") or ""),
                ai_analysis=_review_analysis(payload, final_report, advice),
                ai_advice=advice,
                run_id=str(payload.get("run_id") or ""),
            )
            advice["review_id"] = item["review_id"]
            advice["review_status"] = item["status"]

        warning = payload.get("warning_result") or {}
        if warning.get("warning_type") == "research_advisory" and not warning.get("review_id") and (warning.get("prevention_advice") or []):
            item = store.create(
                event_id=str(payload.get("event_id") or ""),
                hazard_type=str(payload.get("hazard_type") or ""),
                region=str(payload.get("region") or ""),
                run_id=str(payload.get("run_id") or ""),
                kind="warning",
                ai_analysis={
                    **_review_analysis(payload, final_report, advice),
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
    except Exception:  # 仍保留已完成的研判，页面需提示未登记的草稿。
        log.exception("研究审核单登记失败")
        payload["review_error"] = "审核登记未完成，请核对审核队列。未登记的草稿不能发布。"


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
                "unverified_count": (research.get("unverified") or {}).get("count")
                if isinstance(research.get("unverified"), dict)
                else None,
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
