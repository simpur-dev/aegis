"""现场信息台账的单元验证：内存存储、行映射、核签状态推导与补充信息。"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from aegis.domain.chain import ChainResult
from aegis.domain.enums import HazardType, RiskLevel
from aegis.domain.field_report import FieldReport, FieldReportSupplement, new_report_id, new_supplement_id
from aegis.domain.messages import WarningRecord
from aegis.domain.verdict import RiskVerdict
from aegis.persistence import rows
from aegis.persistence.errors import MappingError
from aegis.services import field_reports as field_reports_service
from aegis.services.field_reports import (
    FieldReportNotFound,
    FieldReportService,
    FieldReportSupplementLimit,
    build_field_report,
)
from aegis.services.interpret.semantic_parser import ParsedDisaster
from aegis.services.overview_regions import County, RegionDirectory
from aegis.storage.field_reports import FieldReportStore
from aegis.storage.store import PlatformStore

REGION = "540402"
IID = "wfi_0123456789ab"


def _report(**overrides: Any) -> FieldReport:
    base: dict[str, Any] = {
        "report_id": "rpt_" + "a" * 16,
        "reporter": "巡护员扎西",
        "region_code": REGION,
        "note": "沟道泥位抬升，下游有村庄",
        "hazard_hint": None,
        "longitude": None,
        "latitude": None,
        "created_at": "2026-11-21T08:00:00.000Z",
        "trace_id": "trc_0123456789abcdef",
        "event_id": "evt_0123456789ab",
        "warning_id": None,
        "hazard_type": "debris_flow",
        "risk_level": 2,
        "confidence": 0.62,
        "decided_by": "rule_declared",
        "needs_review": False,
        "review_why": [],
        "chain_hazard_type": "debris_flow",
        "chain_risk_level": 2,
        "chain_ok": True,
        "task_count": 0,
        "review_instance_id": None,
        "review_node_id": None,
    }
    base.update(overrides)
    return FieldReport(**base)


def _supplement(report_id: str, *, sid: str = "sup_0123456789ab", created_at: str = "2026-11-21T08:05:00.000Z") -> FieldReportSupplement:
    return FieldReportSupplement(
        supplement_id=sid,
        report_id=report_id,
        author="值班员卓玛",
        note="现场新增一处裂缝，宽度约 3 厘米",
        created_at=created_at,
    )


def _directory() -> RegionDirectory:
    county = County(code=REGION, name="巴宜区", prefecture="林芝市", latitude=29.6, longitude=94.36)
    return RegionDirectory(counties=[county], source="test", as_of=date(2026, 1, 1), archive_available=False)


def _live_detail(
    *,
    instance_id: str = IID,
    node_state: str = "awaiting_human",
    instance_status: str = "waiting",
    decision: dict[str, Any] | None = None,
    options: list[str] | None = None,
    prompt: str = "请核签这条上报",
    node_id: str = "review",
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    if decision is not None:
        output = {"decision": decision, "choice": decision.get("choice")}
    node = {"node_id": node_id, "type": "human_review", "state": node_state, "output": output}
    other = {"node_id": "ok", "type": "notify", "state": "succeeded" if decision else "skipped", "output": {}}
    detail: dict[str, Any] = {
        "instance_id": instance_id,
        "status": instance_status,
        "payload": {"why_review": ["等级来自申报值，不是阈值命中"]},
        "results": {node_id: output} if decision is not None else {},
        "nodes": [node, other],
        "graph": {"nodes": [{"node_id": node_id, "config": {"prompt": prompt, "options": options or ["approve", "adjust", "reject"]}}]},
    }
    return detail


class _WorkflowStub:
    def __init__(self, details: dict[str, dict[str, Any]] | None = None, *, fail: bool = False) -> None:
        self.details = details or {}
        self.fail = fail

    def instance_detail(self, instance_id: str) -> dict[str, Any] | None:
        if self.fail:
            raise RuntimeError("engine down")
        return self.details.get(instance_id)


class _PersistedStore(PlatformStore):
    """带持久读取口的替身：运行引擎里找不到的实例，改从"库"里批量取。"""

    def __init__(self, instances: dict[str, Any] | None = None, *, fail: bool = False) -> None:
        super().__init__()
        self.instances = instances or {}
        self.fail = fail
        self.batch_calls = 0

    async def load_workflow_instances(self, instance_ids: list[str] | tuple[str, ...]) -> dict[str, Any]:
        self.batch_calls += 1
        if self.fail:
            raise RuntimeError("db down")
        return {key: self.instances[key] for key in instance_ids if key in self.instances}


class _PersistedModel:
    def __init__(self, detail: dict[str, Any]) -> None:
        self._detail = detail

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        return dict(self._detail)


# ---------- 内存存储 ----------


def test_上报按时间倒序且可按区划过滤() -> None:
    store = FieldReportStore()
    older = _report(report_id="rpt_" + "0" * 16, created_at="2026-11-21T08:00:00.000Z")
    newer = _report(report_id="rpt_" + "1" * 16, created_at="2026-11-21T09:00:00.000Z")
    other_region = _report(report_id="rpt_" + "2" * 16, created_at="2026-11-21T10:00:00.000Z", region_code="540424")
    for item in (older, other_region, newer):
        store.upsert(item)
    assert [row.report_id for row in store.list_reports()] == [other_region.report_id, newer.report_id, older.report_id]
    assert [row.report_id for row in store.list_reports(region_code=REGION)] == [newer.report_id, older.report_id]
    assert store.list_reports(limit=1) == [other_region]
    with pytest.raises(ValueError):
        store.list_reports(limit=0)


def test_同_id覆盖不重复占位() -> None:
    store = FieldReportStore()
    report = _report()
    store.upsert(report)
    store.upsert(report.model_copy(update={"note": "更正后的原文"}))
    assert store.size == 1
    assert store.get(report.report_id).note == "更正后的原文"


def test_超出容量淘汰最旧并清掉它的补充() -> None:
    store = FieldReportStore(max_reports=2)
    first = _report(report_id="rpt_" + "0" * 16, created_at="2026-11-21T08:00:00.000Z")
    second = _report(report_id="rpt_" + "1" * 16, created_at="2026-11-21T09:00:00.000Z")
    third = _report(report_id="rpt_" + "2" * 16, created_at="2026-11-21T10:00:00.000Z")
    store.upsert(first)
    store.add_supplement(_supplement(first.report_id))
    store.upsert(second)
    store.upsert(third)
    assert store.get(first.report_id) is None
    assert store.list_supplements(first.report_id) == []
    assert store.size == 2


def test_补充按时间正序且重复写入幂等() -> None:
    store = FieldReportStore()
    report = _report()
    store.upsert(report)
    later = _supplement(report.report_id, sid="sup_" + "b" * 12, created_at="2026-11-21T08:10:00.000Z")
    earlier = _supplement(report.report_id, sid="sup_" + "a" * 12, created_at="2026-11-21T08:05:00.000Z")
    store.add_supplement(later)
    store.add_supplement(earlier)
    store.add_supplement(later)
    assert [row.supplement_id for row in store.list_supplements(report.report_id)] == [earlier.supplement_id, later.supplement_id]
    assert store.supplement_map([report.report_id, "rpt_" + "f" * 16]) == {report.report_id: store.list_supplements(report.report_id)}


def test_补充要求上报存在且不超上限() -> None:
    store = FieldReportStore(max_supplements=1)
    with pytest.raises(LookupError):
        store.add_supplement(_supplement("rpt_" + "a" * 16))
    store.upsert(_report())
    store.add_supplement(_supplement("rpt_" + "a" * 16, sid="sup_" + "1" * 12))
    with pytest.raises(ValueError):
        store.add_supplement(_supplement("rpt_" + "a" * 16, sid="sup_" + "2" * 12))


def test_平台存储委托现场信息方法() -> None:
    store = PlatformStore()

    async def run() -> None:
        report = _report()
        await store.save_field_report(report)
        assert await store.get_field_report(report.report_id) == report
        assert await store.list_field_reports() == [report]
        supplement = _supplement(report.report_id)
        await store.add_field_report_supplement(supplement)
        assert await store.list_field_report_supplements(report.report_id) == [supplement]
        assert await store.field_report_supplement_map([report.report_id]) == {report.report_id: [supplement]}
        assert store.snapshot()["field_report_count"] == 1

    import asyncio

    asyncio.run(run())


# ---------- 行映射 ----------


def test_现场信息行映射往返() -> None:
    report = _report(
        longitude=94.36,
        latitude=29.6,
        hazard_hint="debris_flow",
        warning_id="wrn_" + "a" * 16,
        needs_review=True,
        review_why=["等级来自申报值"],
        chain_hazard_type="debris_flow",
        chain_risk_level=1,
        task_count=3,
        review_instance_id=IID,
        review_node_id="review",
    )
    params = rows.field_report_params(report)
    assert len(rows.FIELD_REPORT_COLUMNS) == len(params)
    restored = rows.field_report_from_row(dict(zip(rows.FIELD_REPORT_COLUMNS, params, strict=True)))
    assert restored == report
    assert params[rows.FIELD_REPORT_COLUMNS.index("created_at")].isoformat().startswith("2026-11-21T08:00:00")

    supplement = _supplement(report.report_id)
    sup_params = rows.field_report_supplement_params(supplement)
    assert len(rows.FIELD_REPORT_SUPPLEMENT_COLUMNS) == len(sup_params)
    assert rows.field_report_supplement_from_row(dict(zip(rows.FIELD_REPORT_SUPPLEMENT_COLUMNS, sup_params, strict=True))) == supplement


def test_现场信息模型拒绝越界取值() -> None:
    with pytest.raises(ValidationError):
        _report(report_id="bad-id")
    with pytest.raises(ValidationError):
        _report(confidence=1.5)
    with pytest.raises(ValidationError):
        _report(risk_level=9)


def test_行映射拒绝空正文与非法时间() -> None:
    report = _report()
    with pytest.raises(MappingError):
        rows.field_report_params(report.model_copy(update={"report_id": "rpt_" + "a" * 61}))
    raw = dict(zip(rows.FIELD_REPORT_COLUMNS, rows.field_report_params(_report()), strict=True))
    raw["confidence"] = 2.0
    with pytest.raises(MappingError):
        rows.field_report_from_row(raw)


# ---------- 受理记录 ----------


def test_受理记录从解析与链路产物收成事实() -> None:
    parsed = ParsedDisaster(
        text="发生泥石流，请求红色预警",
        hazard_type=HazardType.DEBRIS_FLOW,
        region_code=REGION,
        risk_level=RiskLevel.RED,
        confidence=0.41,
        decided_by="rule_declared",
        degradations=("等级来自申报值，不是阈值命中",),
        needs_review=True,
    )
    warning = WarningRecord(
        event_id="evt_0123456789ab",
        trace_id="trc_0123456789abcdef",
        hazard_type="debris_flow",
        region_codes=[REGION],
        risk_level=RiskLevel.RED,
        title_zh="泥石流红色预警",
        body_zh="请立即转移",
    )
    verdict = RiskVerdict(
        hazard_type=HazardType.DEBRIS_FLOW,
        region_code=REGION,
        risk_level=RiskLevel.RED,
        confidence=0.41,
        rationale="申报",
    )
    chain = ChainResult(trace_id="trc_0123456789abcdef", event_id="evt_0123456789ab", verdict=verdict, warning=warning)
    review = {"instance_id": IID, "pending_node": "review", "status": "waiting"}
    record = build_field_report(
        report_id=new_report_id(),
        created_at="2026-11-21T08:00:00.000Z",
        reporter="村民",
        region_code=REGION,
        hazard_hint="debris_flow",
        note=parsed.text,
        location=(94.36, 29.6),
        parsed=parsed,
        chain=chain,
        review=review,
    )
    assert record.warning_id == warning.warning_id
    assert record.risk_level == 1 and record.chain_risk_level == 1
    assert record.hazard_type == "debris_flow" and record.chain_hazard_type == "debris_flow"
    assert record.needs_review is True
    assert record.review_why == ["等级来自申报值，不是阈值命中"]
    assert record.review_instance_id == IID and record.review_node_id == "review"
    assert record.longitude == 94.36 and record.latitude == 29.6
    assert record.confidence == 0.41
    assert record.task_count == 0


# ---------- 核签状态 ----------


def _service(
    store: PlatformStore | None = None,
    workflow: Any = None,
    *,
    persistent: bool = False,
) -> FieldReportService:
    return FieldReportService(
        store=store or PlatformStore(),
        workflow=workflow or _WorkflowStub(),
        persistent=persistent,
        directory_loader=_directory,
    )


@pytest.mark.asyncio
async def test_不需要核签的上报是已受理() -> None:
    store = PlatformStore()
    await store.save_field_report(_report())
    board = await _service(store, persistent=True).board()
    assert board.persistent is True
    assert board.status_counts == {"filed": 1, "needs_review": 0, "reviewed": 0, "review_unavailable": 0}
    view = board.items[0]
    assert view.status == "filed" and view.status_label == "已受理"
    assert view.review.required is False and view.review.state == "not_required"
    assert view.region_name == "巴宜区" and view.prefecture == "林芝市"
    assert view.has_location is False


@pytest.mark.asyncio
async def test_待核实工单从运行引擎取到选项与待签节点() -> None:
    store = PlatformStore()
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review", review_why=["等级来自申报值"])
    await store.save_field_report(report)
    workflow = _WorkflowStub({IID: _live_detail(options=["approve", "adjust"], prompt="确认或更正等级")})
    view = await _service(store, workflow).get_view(report.report_id)
    assert view is not None
    assert view.status == "needs_review" and view.status_label == "待核实"
    review = view.review
    assert review.state == "pending" and review.can_decide is True
    assert review.pending_node == "review" and review.node_id == "review"
    assert review.options == ["approve", "adjust"]
    assert review.prompt == "确认或更正等级"
    assert review.why == ["等级来自申报值，不是阈值命中"]
    assert review.decision is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "state", "label"),
    [("approve", "approved", "通过"), ("adjust", "adjusted", "更正"), ("reject", "rejected", "驳回")],
)
async def test_核签结论按实例节点产出外显(choice: str, state: str, label: str) -> None:
    store = PlatformStore()
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review")
    await store.save_field_report(report)
    decision: dict[str, Any] = {"choice": choice, "by": "扎西", "comment": "已复核", "operator_id": "duty01"}
    if choice == "adjust":
        decision["level"] = 3
    workflow = _WorkflowStub({IID: _live_detail(node_state="succeeded", instance_status="succeeded", decision=decision)})
    view = await _service(store, workflow).get_view(report.report_id)
    assert view is not None
    assert view.status == "reviewed" and view.status_label == "已核实"
    assert view.review.state == state and view.review.can_decide is False
    assert view.review.decision is not None
    assert view.review.decision.label == label and view.review.decision.by == "扎西"
    assert view.review.decision.operator_id == "duty01"
    assert view.review.decision.level == (3 if choice == "adjust" else None)


@pytest.mark.asyncio
async def test_未开出核签单如实标为无核签单() -> None:
    store = PlatformStore()
    report = _report(needs_review=True, review_instance_id=None, review_why=["缺少可核验读数"])
    await store.save_field_report(report)
    view = await _service(store).get_view(report.report_id)
    assert view is not None
    assert view.status == "review_unavailable" and view.status_label == "待核实 · 无核签单"
    assert view.review.state == "missing" and view.review.why == ["缺少可核验读数"]
    assert view.review.reason and "未开出核签单" in view.review.reason


@pytest.mark.asyncio
async def test_内存里找不到且无持久层时标为工单缺失() -> None:
    store = PlatformStore()
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review")
    await store.save_field_report(report)
    view = await _service(store, _WorkflowStub()).get_view(report.report_id)
    assert view is not None
    assert view.status == "review_unavailable"
    assert view.review.state == "missing" and "未找到核签工单" in (view.review.reason or "")


@pytest.mark.asyncio
async def test_已结束实例从持久层批量读回结论() -> None:
    persisted = _live_detail(
        node_state="succeeded",
        instance_status="succeeded",
        decision={"choice": "adjust", "by": "带班领导", "comment": "降级转监测", "level": 3, "operator_id": "lead01"},
    )
    persisted.pop("graph")
    store = _PersistedStore({IID: _PersistedModel(persisted)})
    first = _report(report_id="rpt_" + "a" * 16, needs_review=True, review_instance_id=IID, review_node_id="review")
    second = _report(
        report_id="rpt_" + "b" * 16,
        created_at="2026-11-21T08:01:00.000Z",
        needs_review=True,
        review_instance_id="wfi_000000000001",
        review_node_id="review",
    )
    await store.save_field_report(first)
    await store.save_field_report(second)
    board = await _service(store, _WorkflowStub(), persistent=True).board()
    assert store.batch_calls == 1, "清单里的多条核签单应一次批量读回"
    assert board.status_counts["reviewed"] == 1
    assert board.status_counts["review_unavailable"] == 1
    by_id = {item.report_id: item for item in board.items}
    done = by_id[first.report_id]
    assert done.status == "reviewed" and done.review.decision is not None
    assert done.review.decision.label == "更正" and done.review.decision.level == 3
    assert done.review.options == ["approve", "adjust", "reject"], "持久化详情无图时回退核签模板选项"
    missing = by_id[second.report_id]
    assert missing.review.state == "missing"


@pytest.mark.asyncio
async def test_持久层读取失败标为暂不可读而不是不存在() -> None:
    store = _PersistedStore(fail=True)
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review")
    await store.save_field_report(report)
    view = await _service(store, _WorkflowStub()).get_view(report.report_id)
    assert view is not None
    assert view.status == "review_unavailable"
    assert view.review.state == "unavailable" and "暂不可读" in (view.review.reason or "")


@pytest.mark.asyncio
async def test_重启后待签工单不在运行引擎时不允许签批() -> None:
    persisted = _live_detail(node_state="awaiting_human", instance_status="waiting")
    persisted.pop("graph")
    store = _PersistedStore({IID: _PersistedModel(persisted)})
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review")
    await store.save_field_report(report)
    view = await _service(store, _WorkflowStub()).get_view(report.report_id)
    assert view is not None
    assert view.status == "needs_review"
    assert view.review.state == "pending" and view.review.can_decide is False
    assert "不在运行引擎" in (view.review.reason or "")


@pytest.mark.asyncio
async def test_被中止的工单不冒充核签结论() -> None:
    store = PlatformStore()
    report = _report(needs_review=True, review_instance_id=IID, review_node_id="review")
    await store.save_field_report(report)
    workflow = _WorkflowStub({IID: _live_detail(node_state="cancelled", instance_status="aborted")})
    view = await _service(store, workflow).get_view(report.report_id)
    assert view is not None
    assert view.status == "review_unavailable"
    assert view.review.state == "unavailable" and "未正常完成" in (view.review.reason or "")


# ---------- 清单、窗口与补充 ----------


@pytest.mark.asyncio
async def test_清单窗口截断时计数只覆盖窗口内并如实标记(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(field_reports_service, "BOARD_WINDOW", 3)
    store = PlatformStore()
    for index in range(4):
        await store.save_field_report(_report(report_id=f"rpt_{index:016x}", created_at=f"2026-11-21T08:0{index}:00.000Z"))
    board = await _service(store).board(limit=2)
    assert board.truncated is True
    assert board.window == 3 and board.total == 3 and board.count == 2
    assert sum(board.status_counts.values()) == 3
    assert [item.created_at for item in board.items] == ["2026-11-21T08:03:00.000Z", "2026-11-21T08:02:00.000Z"]


@pytest.mark.asyncio
async def test_清单按区划过滤() -> None:
    store = PlatformStore()
    await store.save_field_report(_report(report_id="rpt_" + "a" * 16))
    await store.save_field_report(_report(report_id="rpt_" + "b" * 16, region_code="540424"))
    board = await _service(store).board(region_code="540424")
    assert [item.report_id for item in board.items] == ["rpt_" + "b" * 16]
    assert board.items[0].region_name is None, "区划目录未覆盖的县区不臆造名称"


@pytest.mark.asyncio
async def test_补充信息追加后回显完整清单并拒绝不存在的上报() -> None:
    store = PlatformStore()
    report = _report()
    await store.save_field_report(report)
    service = _service(store)
    updated = await service.add_supplement(report_id=report.report_id, author="值班员卓玛", note="现场新增一条裂缝")
    assert len(updated.supplements) == 1
    assert updated.supplements[0].author == "值班员卓玛"
    second = await service.add_supplement(report_id=report.report_id, author="巡护员扎西", note="裂缝已延伸至坡脚")
    assert {item.note for item in second.supplements} == {"现场新增一条裂缝", "裂缝已延伸至坡脚"}
    with pytest.raises(FieldReportNotFound):
        await service.add_supplement(report_id="rpt_" + "f" * 16, author="巡护员扎西", note="不存在")


@pytest.mark.asyncio
async def test_补充条数达上限时明确拒绝() -> None:
    store = PlatformStore()
    store.field_reports = FieldReportStore(max_supplements=1)
    report = _report()
    await store.save_field_report(report)
    await store.add_field_report_supplement(_supplement(report.report_id))
    service = _service(store)
    with pytest.raises(FieldReportSupplementLimit):
        await service.add_supplement(report_id=report.report_id, author="巡护员扎西", note="第二条补充")


def test_编号前缀与长度稳定() -> None:
    assert new_report_id().startswith("rpt_") and len(new_report_id()) == 20
    assert new_supplement_id().startswith("sup_") and len(new_supplement_id()) == 16
