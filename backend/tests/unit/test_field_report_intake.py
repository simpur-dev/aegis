"""上报受理写现场信息台账：一次上报只写一条记录，核签单号与链路去向一起落账。"""

from __future__ import annotations

from typing import Any

import pytest

from aegis.domain.chain import ChainResult
from aegis.observability.tracer import Tracer
from aegis.pipeline.report_intake import ReportIntake
from aegis.services.interpret.semantic_parser import DisasterTextParser
from aegis.storage.store import PlatformStore
from aegis.workflow.engine import WorkflowEngine
from aegis.workflow.templates import REPORT_REVIEW_TEMPLATE, register_report_review_template

REGION = "540402"
RULE_REPORT = "24小时累计降雨95毫米，沟道泥位抬升1.2米，下游300人受威胁"
DECLARED_REPORT = "发生泥石流，请求红色预警"


class _ChainStub:
    """按上报解析给出的定级建议回一张链路结果，不真跑链路。"""

    async def process(
        self,
        readings: list[Any],
        *,
        region_code: str,
        preset_hits: Any = None,
        preset_verdict: Any = None,
        intake: str = "telemetry",
    ) -> ChainResult:
        return ChainResult(trace_id="trc_0123456789abcdef", event_id="evt_0123456789ab", verdict=preset_verdict)


class _FailingStore(PlatformStore):
    async def save_field_report(self, report: Any) -> None:
        raise RuntimeError("disk full")


def _intake(store: Any, workflow: WorkflowEngine | None = None) -> ReportIntake:
    return ReportIntake(
        parser=DisasterTextParser(),
        chain=_ChainStub(),  # type: ignore[arg-type]
        tracer=Tracer(),
        workflow=workflow or WorkflowEngine(),
        report_stats={"submitted": 0, "measured_by_rule": 0, "review_required": 0, "reviews_opened": 0},
        store=store,
    )


@pytest.mark.asyncio
async def test_规则定级上报写一条已受理记录() -> None:
    store = PlatformStore()
    outcome = await _intake(store).submit(note=RULE_REPORT, region_code=REGION, reporter="巡护员扎西")
    ledger = outcome["ledger"]
    assert ledger["saved"] is True and ledger["report_id"].startswith("rpt_")
    records = await store.list_field_reports()
    assert len(records) == 1
    record = records[0]
    assert record.report_id == ledger["report_id"] and record.created_at == ledger["created_at"]
    assert record.reporter == "巡护员扎西" and record.region_code == REGION and record.note == RULE_REPORT
    assert record.needs_review is False and record.review_instance_id is None
    assert record.hazard_type == outcome["parse"]["hazard_type"]
    assert record.risk_level == outcome["parse"]["risk_level"] == 1
    assert record.decided_by == "rule" and record.chain_risk_level == 1
    assert record.trace_id == "trc_0123456789abcdef" and record.event_id == "evt_0123456789ab"
    assert record.chain_ok is True


@pytest.mark.asyncio
async def test_低置信上报把核签单号一起落账() -> None:
    store = PlatformStore()
    engine = WorkflowEngine()
    assert await register_report_review_template(engine) == REPORT_REVIEW_TEMPLATE["name"]
    outcome = await _intake(store, engine).submit(
        note=DECLARED_REPORT, region_code=REGION, reporter="村民", hazard_hint="debris_flow", location=(94.36, 29.6)
    )
    review = outcome["review"]
    assert review is not None and review["instance_id"]
    record = await store.get_field_report(outcome["ledger"]["report_id"])
    assert record is not None
    assert record.needs_review is True
    assert record.review_instance_id == review["instance_id"]
    assert record.review_node_id == "review"
    assert record.review_why == list(outcome["parse"]["degradations"])
    assert record.hazard_hint == "debris_flow"
    assert (record.longitude, record.latitude) == (94.36, 29.6)
    assert record.confidence == outcome["parse"]["confidence"]


@pytest.mark.asyncio
async def test_核签流程未注册时仍入账并如实留空核签单号() -> None:
    store = PlatformStore()
    outcome = await _intake(store).submit(note=DECLARED_REPORT, region_code=REGION, reporter="村民")
    assert outcome["human_review_required"] is True and outcome["review"] is None
    record = await store.get_field_report(outcome["ledger"]["report_id"])
    assert record is not None
    assert record.needs_review is True and record.review_instance_id is None and record.review_node_id is None


@pytest.mark.asyncio
async def test_台账写入失败不拦上报但回执如实说明() -> None:
    outcome = await _intake(_FailingStore()).submit(note=RULE_REPORT, region_code=REGION, reporter="巡护员扎西")
    assert outcome["ledger"] == {"saved": False, "report_id": None, "created_at": None, "error": "现场信息台账写入失败"}
    assert outcome["parse"]["text"] == RULE_REPORT
    assert "chain" in outcome and "human_review_required" in outcome


@pytest.mark.asyncio
async def test_未装配台账时回执说明未入账() -> None:
    outcome = await _intake(None).submit(note=RULE_REPORT, region_code=REGION, reporter="巡护员扎西")
    assert outcome["ledger"] == {"saved": False, "report_id": None, "created_at": None, "error": "现场信息台账未装配"}
