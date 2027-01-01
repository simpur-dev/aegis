"""现场信息台账的读面：把人工上报记录、初判去向与核签工单拼成一张可核实的清单。

核签状态不落第二份台账：每次读取按 `review_instance_id` 现查工作流实例——
运行中的实例从引擎内存取，已结束/重启后的实例从持久层批量取。
内存模式重启后实例不在了，就如实说"找不到核签单"，不凭记录上的 `needs_review` 猜一个"已核实"。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from aegis.domain.chain import ChainResult
from aegis.domain.field_report import (
    MAX_FIELD_REPORT_SUPPLEMENTS,
    FieldReport,
    FieldReportSupplement,
    new_supplement_id,
)
from aegis.domain.messages import now_iso
from aegis.services.interpret.semantic_parser import ParsedDisaster
from aegis.services.overview_regions import County, RegionDirectory, region_directory
from aegis.storage.store import StoreProtocol
from aegis.workflow.templates import REPORT_REVIEW_TEMPLATE

log = logging.getLogger("aegis.services.field_reports")

#: 清单与计数只看最近这么多条；超过时 `truncated` 为真，由界面如实提示。
BOARD_WINDOW = 500

STATUS_LABELS: dict[str, str] = {
    "filed": "已受理",
    "needs_review": "待核实",
    "reviewed": "已核实",
    "review_unavailable": "待核实 · 无核签单",
}
_DECISION_LABELS: dict[str, str] = {"approve": "通过", "adjust": "更正", "reject": "驳回"}
ReviewState = Literal["not_required", "pending", "approved", "adjusted", "rejected", "missing", "unavailable"]
_REVIEW_NODE_ID = str(REPORT_REVIEW_TEMPLATE["nodes"][0]["node_id"])
_REVIEW_TEMPLATE_CONFIG: Mapping[str, Any] = REPORT_REVIEW_TEMPLATE["nodes"][0]["config"]


class FieldReportNotFound(LookupError):
    """台账中没有这条现场信息。"""


class FieldReportSupplementLimit(ValueError):
    """单条上报的补充条数已达上限。"""


class WorkflowDetailPort(Protocol):
    def instance_detail(self, instance_id: str) -> dict[str, Any] | None: ...


class FieldReportSupplementView(BaseModel):
    supplement_id: str
    author: str
    note: str
    created_at: str


class ReviewDecisionView(BaseModel):
    choice: str
    label: str
    by: str = "unknown"
    comment: str = ""
    level: int | None = None
    operator_id: str | None = None


class ReviewView(BaseModel):
    required: bool
    state: ReviewState
    instance_id: str | None = None
    node_id: str | None = None
    pending_node: str | None = None
    instance_status: str | None = None
    options: list[str] = Field(default_factory=list)
    prompt: str | None = None
    why: list[str] = Field(default_factory=list)
    decision: ReviewDecisionView | None = None
    reason: str | None = None
    can_decide: bool = False


class FieldReportView(BaseModel):
    report_id: str
    reporter: str
    region_code: str
    region_name: str | None = None
    prefecture: str | None = None
    code_conflict: bool = False
    note: str
    hazard_hint: str | None = None
    longitude: float | None = None
    latitude: float | None = None
    has_location: bool = False
    created_at: str
    trace_id: str = ""
    event_id: str = ""
    warning_id: str | None = None
    hazard_type: str
    risk_level: int | None = None
    confidence: float
    decided_by: str
    needs_review: bool
    chain_hazard_type: str | None = None
    chain_risk_level: int | None = None
    chain_ok: bool = True
    task_count: int = 0
    status: Literal["filed", "needs_review", "reviewed", "review_unavailable"]
    status_label: str
    review: ReviewView
    supplements: list[FieldReportSupplementView] = Field(default_factory=list)


class FieldReportBoard(BaseModel):
    items: list[FieldReportView]
    count: int
    total: int
    window: int = BOARD_WINDOW
    truncated: bool = False
    status_counts: dict[str, int]
    persistent: bool
    as_of: str


@dataclass(frozen=True, slots=True)
class _LoadedInstance:
    detail: dict[str, Any] | None = None
    live: bool = False
    error: bool = False


def build_field_report(
    *,
    report_id: str,
    created_at: str,
    reporter: str,
    region_code: str,
    hazard_hint: str | None,
    note: str,
    location: tuple[float, float] | None,
    parsed: ParsedDisaster,
    chain: ChainResult,
    review: dict[str, Any] | None,
) -> FieldReport:
    """把一次上报受理的产物收成一条台账记录（只记事实，不掺推断）。"""
    verdict = chain.verdict
    warning = chain.warning
    longitude, latitude = (None, None) if location is None else (float(location[0]), float(location[1]))
    instance_id = review.get("instance_id") if review else None
    node_id = review.get("pending_node") if review else None
    return FieldReport(
        report_id=report_id,
        reporter=reporter,
        region_code=region_code,
        note=note,
        hazard_hint=hazard_hint,
        longitude=longitude,
        latitude=latitude,
        created_at=created_at,
        trace_id=chain.trace_id,
        event_id=chain.event_id,
        warning_id=warning.warning_id if warning is not None else None,
        hazard_type=parsed.hazard_type.value,
        risk_level=None if parsed.risk_level is None else int(parsed.risk_level),
        confidence=max(0.0, min(1.0, round(float(parsed.confidence), 4))),
        decided_by=parsed.decided_by,
        needs_review=bool(parsed.needs_review),
        review_why=list(parsed.degradations)[:32],
        chain_hazard_type=verdict.hazard_type.value if verdict is not None else None,
        chain_risk_level=int(verdict.risk_level) if verdict is not None else None,
        chain_ok=bool(chain.ok),
        task_count=len(chain.task_units),
        review_instance_id=str(instance_id) if instance_id else None,
        review_node_id=str(node_id) if node_id else None,
    )


def _as_detail(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        dumped = dump(mode="json")
        if isinstance(dumped, Mapping):
            return dict(dumped)
    raise TypeError(f"无法解析的核签实例对象: {type(value).__name__}")


def _node_entries(detail: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    nodes = detail.get("nodes")
    entries: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(nodes, Mapping):
        for key, node in nodes.items():
            if isinstance(node, Mapping):
                entries.append((str(node.get("node_id") or key), node))
    elif isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, Mapping) and node.get("node_id"):
                entries.append((str(node["node_id"]), node))
    return entries


def _decision_of(node: Mapping[str, Any]) -> dict[str, Any] | None:
    output = node.get("output")
    if not isinstance(output, Mapping):
        return None
    decision = output.get("decision")
    if isinstance(decision, Mapping) and decision.get("choice"):
        return dict(decision)
    choice = output.get("choice")
    if choice:
        return {"choice": choice}
    return None


def _config_from_detail(detail: Mapping[str, Any], node_id: str) -> Mapping[str, Any]:
    graph = detail.get("graph")
    if isinstance(graph, Mapping):
        graph_nodes = graph.get("nodes")
        if isinstance(graph_nodes, list):
            for node in graph_nodes:
                if isinstance(node, Mapping) and str(node.get("node_id") or "") == node_id:
                    config = node.get("config")
                    if isinstance(config, Mapping):
                        return config
    return _REVIEW_TEMPLATE_CONFIG


def _options_of(config: Mapping[str, Any]) -> list[str]:
    raw = config.get("options") or _REVIEW_TEMPLATE_CONFIG["options"]
    return [str(item) for item in raw] if isinstance(raw, (list, tuple)) else list(_REVIEW_TEMPLATE_CONFIG["options"])


def _state_for_choice(choice: str) -> ReviewState:
    if choice == "adjust":
        return "adjusted"
    if choice == "reject":
        return "rejected"
    return "approved"


def _build_review(record: FieldReport, loaded: _LoadedInstance | None) -> ReviewView:
    why = list(record.review_why)
    if not record.needs_review:
        return ReviewView(required=False, state="not_required")
    if not record.review_instance_id:
        return ReviewView(
            required=True,
            state="missing",
            why=why,
            reason="该上报需要人工核签，但受理时未开出核签单（核签流程可能未注册）。",
        )
    instance_id = record.review_instance_id
    if loaded is None or loaded.error:
        return ReviewView(
            required=True,
            state="unavailable",
            instance_id=instance_id,
            why=why,
            reason="核签工单状态暂不可读，请稍后重试。",
        )
    detail = loaded.detail
    if detail is None:
        return ReviewView(
            required=True,
            state="missing",
            instance_id=instance_id,
            why=why,
            reason="未找到核签工单记录（可能已随实例轮转淘汰或未写入持久层）。",
        )
    payload = detail.get("payload")
    if isinstance(payload, Mapping):
        payload_why = payload.get("why_review")
        if isinstance(payload_why, list) and payload_why:
            why = [str(item) for item in payload_why]
    instance_status = str(detail.get("status") or "") or None
    entries = _node_entries(detail)
    chosen: tuple[str, Mapping[str, Any]] | None = None
    if record.review_node_id:
        chosen = next(((node_id, node) for node_id, node in entries if node_id == record.review_node_id), None)
    if chosen is None:
        chosen = next(((node_id, node) for node_id, node in entries if node.get("type") == "human_review"), None)
    if chosen is None:
        chosen = next(((node_id, node) for node_id, node in entries if _decision_of(node) is not None), None)
    if chosen is None:
        chosen = next(((node_id, node) for node_id, node in entries if node.get("state") == "awaiting_human"), None)
    if chosen is None:
        missing_reason = (
            "核签工单未正常完成，未产生核签结论。" if instance_status in ("failed", "aborted") else "核签工单中未找到核签节点。"
        )
        return ReviewView(
            required=True,
            state="unavailable",
            instance_id=instance_id,
            instance_status=instance_status,
            why=why,
            reason=missing_reason,
            options=list(_REVIEW_TEMPLATE_CONFIG["options"]),
            prompt=str(_REVIEW_TEMPLATE_CONFIG["prompt"]),
        )
    node_id, node = chosen
    config = _config_from_detail(detail, node_id)
    options = _options_of(config)
    prompt = str(config.get("prompt") or _REVIEW_TEMPLATE_CONFIG["prompt"])
    node_state = str(node.get("state") or "")
    decision = _decision_of(node)
    if decision is None:
        results = detail.get("results")
        if isinstance(results, Mapping):
            result = results.get(node_id)
            if isinstance(result, Mapping):
                decision = _decision_of({"output": result})
    base: dict[str, Any] = {
        "required": True,
        "instance_id": instance_id,
        "node_id": node_id,
        "instance_status": instance_status,
        "options": options,
        "prompt": prompt,
        "why": why,
    }
    if decision is not None:
        choice = str(decision.get("choice") or "").lower()
        level = decision.get("level")
        try:
            level_int = None if level is None else int(level)
        except (TypeError, ValueError):
            level_int = None
        return ReviewView(
            **base,
            state=_state_for_choice(choice),
            decision=ReviewDecisionView(
                choice=choice,
                label=_DECISION_LABELS.get(choice, choice or "已核签"),
                by=str(decision.get("by") or "unknown"),
                comment=str(decision.get("comment") or ""),
                level=level_int,
                operator_id=None if decision.get("operator_id") is None else str(decision.get("operator_id")),
            ),
        )
    if instance_status in ("failed", "aborted") or node_state in ("failed", "cancelled", "timeout"):
        return ReviewView(
            **base,
            state="unavailable",
            reason=f"核签工单未正常完成（实例 {instance_status or node_state}），未产生核签结论。",
        )
    awaiting = node_state == "awaiting_human"
    can_decide = bool(awaiting and loaded is not None and loaded.live)
    reason: str | None = None
    if not awaiting:
        reason = "核签节点尚未进入等待状态。"
    elif not can_decide:
        reason = "核签工单当前不在运行引擎中（可能已随实例轮转淘汰），无法在此签批。"
    return ReviewView(
        **base,
        state="pending",
        pending_node=node_id if awaiting else None,
        can_decide=can_decide,
        reason=reason,
        decision=None,
    )


def _status_for(record: FieldReport, review: ReviewView) -> Literal["filed", "needs_review", "reviewed", "review_unavailable"]:
    if not record.needs_review:
        return "filed"
    if review.state in ("approved", "adjusted", "rejected"):
        return "reviewed"
    if review.state == "pending":
        return "needs_review"
    return "review_unavailable"


class FieldReportService:
    def __init__(
        self,
        *,
        store: StoreProtocol,
        workflow: WorkflowDetailPort,
        persistent: bool = False,
        directory_loader: Callable[[], RegionDirectory] = region_directory,
    ) -> None:
        self.store = store
        self.workflow = workflow
        self.persistent = persistent
        self.directory_loader = directory_loader

    async def board(self, *, limit: int = 50, region_code: str | None = None) -> FieldReportBoard:
        if limit <= 0:
            raise ValueError("limit 必须为正")
        fetched = await self.store.list_field_reports(limit=BOARD_WINDOW + 1, region_code=region_code)
        truncated = len(fetched) > BOARD_WINDOW
        records = fetched[:BOARD_WINDOW]
        instance_ids = [record.review_instance_id for record in records if record.needs_review and record.review_instance_id]
        loaded = await self._load_instances(instance_ids)
        supplement_ids = [record.report_id for record in records]
        supplement_map = await self.store.field_report_supplement_map(supplement_ids)
        directory = self._directory()
        views = [
            self._view(record, loaded.get(record.review_instance_id or ""), supplement_map.get(record.report_id, []), directory)
            for record in records
        ]
        counts = dict.fromkeys(STATUS_LABELS, 0)
        for view in views:
            counts[view.status] = counts.get(view.status, 0) + 1
        items = views[:limit]
        return FieldReportBoard(
            items=items,
            count=len(items),
            total=len(views),
            window=BOARD_WINDOW,
            truncated=truncated,
            status_counts=counts,
            persistent=self.persistent,
            as_of=now_iso(datetime.now(UTC)),
        )

    async def get_view(self, report_id: str) -> FieldReportView | None:
        record = await self.store.get_field_report(report_id)
        if record is None:
            return None
        loaded = await self._load_instances([record.review_instance_id] if record.needs_review and record.review_instance_id else [])
        supplements = await self.store.list_field_report_supplements(report_id)
        return self._view(record, loaded.get(record.review_instance_id or ""), supplements, self._directory())

    async def add_supplement(self, *, report_id: str, author: str, note: str) -> FieldReportView:
        record = await self.store.get_field_report(report_id)
        if record is None:
            raise FieldReportNotFound(report_id)
        existing = await self.store.list_field_report_supplements(report_id)
        if len(existing) >= MAX_FIELD_REPORT_SUPPLEMENTS:
            raise FieldReportSupplementLimit(report_id)
        supplement = FieldReportSupplement(
            supplement_id=new_supplement_id(),
            report_id=report_id,
            author=author,
            note=note,
            created_at=now_iso(),
        )
        try:
            await self.store.add_field_report_supplement(supplement)
        except LookupError as exc:
            raise FieldReportNotFound(report_id) from exc
        except ValueError as exc:
            raise FieldReportSupplementLimit(report_id) from exc
        view = await self.get_view(report_id)
        if view is None:
            raise FieldReportNotFound(report_id)
        return view

    def _directory(self) -> RegionDirectory | None:
        try:
            return self.directory_loader()
        except (OSError, ValueError, TypeError, KeyError):
            log.warning("区划目录不可用，现场信息清单按区划代码显示", exc_info=True)
            return None

    async def _load_instances(self, instance_ids: Sequence[str]) -> dict[str, _LoadedInstance]:
        result: dict[str, _LoadedInstance] = {}
        pending: list[str] = []
        for instance_id in dict.fromkeys(str(item) for item in instance_ids if item):
            try:
                live_detail = self.workflow.instance_detail(instance_id)
            except Exception:
                log.warning("核签实例读取失败", extra={"instance_id": instance_id}, exc_info=True)
                result[instance_id] = _LoadedInstance(error=True)
                continue
            if live_detail is not None:
                result[instance_id] = _LoadedInstance(detail=live_detail, live=True)
            else:
                pending.append(instance_id)
        if not pending:
            return result
        batch_loader = getattr(self.store, "load_workflow_instances", None)
        if callable(batch_loader):
            try:
                loaded = await batch_loader(pending)
            except Exception as exc:
                log.warning("核签实例批量读取失败", extra={"count": len(pending), "error": f"{type(exc).__name__}: {exc}"})
                for instance_id in pending:
                    result[instance_id] = _LoadedInstance(error=True)
                return result
            for instance_id in pending:
                result[instance_id] = self._persisted_instance(
                    instance_id, loaded.get(instance_id) if isinstance(loaded, Mapping) else None
                )
            return result
        loader = getattr(self.store, "load_workflow_instance", None)
        if callable(loader):
            for instance_id in pending:
                try:
                    model = await loader(instance_id)
                except Exception as exc:
                    log.warning(
                        "核签实例读取失败",
                        extra={"instance_id": instance_id, "error": f"{type(exc).__name__}: {exc}"},
                    )
                    result[instance_id] = _LoadedInstance(error=True)
                    continue
                result[instance_id] = self._persisted_instance(instance_id, model)
            return result
        for instance_id in pending:
            result[instance_id] = _LoadedInstance()
        return result

    @staticmethod
    def _persisted_instance(instance_id: str, model: object) -> _LoadedInstance:
        if model is None:
            return _LoadedInstance()
        try:
            detail = _as_detail(model)
        except TypeError:
            log.warning("核签实例格式无法解析", extra={"instance_id": instance_id}, exc_info=True)
            return _LoadedInstance(error=True)
        return _LoadedInstance(detail=detail, live=False)

    @staticmethod
    def _view(
        record: FieldReport,
        loaded: _LoadedInstance | None,
        supplements: Sequence[FieldReportSupplement],
        directory: RegionDirectory | None,
    ) -> FieldReportView:
        county: County | None = None
        if directory is not None:
            county = next((item for item in directory.counties if item.code == record.region_code), None)
        review = _build_review(record, loaded)
        status = _status_for(record, review)
        return FieldReportView(
            report_id=record.report_id,
            reporter=record.reporter,
            region_code=record.region_code,
            region_name=county.name if county is not None else None,
            prefecture=county.prefecture if county is not None else None,
            code_conflict=bool(county.code_conflict) if county is not None else False,
            note=record.note,
            hazard_hint=record.hazard_hint,
            longitude=record.longitude,
            latitude=record.latitude,
            has_location=record.longitude is not None and record.latitude is not None,
            created_at=record.created_at,
            trace_id=record.trace_id,
            event_id=record.event_id,
            warning_id=record.warning_id,
            hazard_type=record.hazard_type,
            risk_level=record.risk_level,
            confidence=record.confidence,
            decided_by=record.decided_by,
            needs_review=record.needs_review,
            chain_hazard_type=record.chain_hazard_type,
            chain_risk_level=record.chain_risk_level,
            chain_ok=record.chain_ok,
            task_count=record.task_count,
            status=status,
            status_label=STATUS_LABELS[status],
            review=review,
            supplements=[
                FieldReportSupplementView(
                    supplement_id=item.supplement_id,
                    author=item.author,
                    note=item.note,
                    created_at=item.created_at,
                )
                for item in supplements
            ],
        )


__all__ = [
    "BOARD_WINDOW",
    "STATUS_LABELS",
    "FieldReportBoard",
    "FieldReportNotFound",
    "FieldReportService",
    "FieldReportSupplementLimit",
    "FieldReportSupplementView",
    "FieldReportView",
    "ReviewDecisionView",
    "ReviewView",
    "build_field_report",
]
