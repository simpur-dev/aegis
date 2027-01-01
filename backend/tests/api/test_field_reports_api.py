"""现场信息台账的 HTTP 层验证：上报入账、核签流转、补充信息与失败态。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from aegis.domain.operator import Operator, OperatorRole

REGION = "540402"
OTHER_REGION = "540424"
RULE_REPORT = "24小时累计降雨95毫米，沟道泥位抬升1.2米，下游300人受威胁"
DECLARED_REPORT = "发生泥石流，请求红色预警"
THIN_REPORT = "坡面有裂缝，暂无其它数据"
SEAT = {"X-Aegis-Operator": "duty01"}


def _settings(**overrides: Any) -> Settings:
    return Settings(
        env="test",
        bus_backend="memory",
        store_backend="memory",
        simulator_enabled=False,
        delivery_mode="mock",
        llm_api_key="",
        **overrides,
    )


@asynccontextmanager
async def _client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


class _StubOperatorLedger:
    def __init__(self) -> None:
        self.rows: dict[str, Operator] = {}
        for operator_id, role in (("duty01", OperatorRole.DUTY), ("lead01", OperatorRole.LEAD)):
            self.rows[operator_id] = Operator(operator_id=operator_id, display_name=f"{operator_id}姓名", role=role, active=True)

    async def upsert_operator(self, operator: Operator) -> Operator:
        self.rows[operator.operator_id] = operator
        return operator

    async def create_operator(self, operator: Operator) -> Operator | None:
        if operator.operator_id in self.rows:
            return None
        self.rows[operator.operator_id] = operator
        return operator

    async def get_operator(self, operator_id: str) -> Operator | None:
        return self.rows.get(operator_id)

    async def list_operators(self, *, active_only: bool = True, limit: int = 200) -> list[Operator]:
        rows = [op for op in self.rows.values() if not active_only or op.active]
        return sorted(rows, key=lambda op: op.operator_id)[:limit]


@pytest.fixture()
async def container() -> AsyncIterator[PlatformContainer]:
    from aegis.services.operators import OperatorService

    ctn = create_container(_settings(), with_simulator=False)
    ctn.operators = OperatorService(_StubOperatorLedger())
    await ctn.start()
    yield ctn
    await ctn.shutdown()


async def _submit(client: httpx.AsyncClient, *, note: str = RULE_REPORT, region: str = REGION, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"reporter": "巡护员扎西", "region_code": region, "note": note, **extra}
    response = await client.post("/api/v1/reports", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_规则上报入账并出现在现场信息清单(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client)
        report_id = body["report"]["report_id"]
        assert report_id.startswith("rpt_") and body["report"]["created_at"]

        response = await client.get("/api/v1/field-reports")
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        board = response.json()
        assert board["persistent"] is False, "内存台账必须如实说明重启即失"
        assert board["count"] == 1 and board["total"] == 1 and board["truncated"] is False
        assert board["status_counts"] == {"filed": 1, "needs_review": 0, "reviewed": 0, "review_unavailable": 0}
        item = board["items"][0]
        assert item["report_id"] == report_id
        assert item["status"] == "filed" and item["status_label"] == "已受理"
        assert item["region_code"] == REGION and item["region_name"] == "巴宜区" and item["prefecture"] == "林芝市"
        assert item["hazard_type"] == body["parse"]["hazard_type"] == "debris_flow"
        assert item["risk_level"] == body["parse"]["risk_level"] == 1
        assert item["decided_by"] == "rule"
        assert item["warning_id"] == body["chain"]["warning_id"]
        assert item["task_count"] == len(body["chain"]["task_units"])
        assert item["review"]["required"] is False and item["review"]["state"] == "not_required"
        assert item["has_location"] is False

        detail = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert detail == item


@pytest.mark.asyncio
async def test_低置信上报开核签单且签批后才算已核实(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client, note=DECLARED_REPORT, hazard_hint="debris_flow", lat=29.6, lon=94.36)
        report_id = body["report"]["report_id"]
        review = body["review"]
        assert body["human_review_required"] is True and review["instance_id"] and review["pending_node"] == "review"

        pending = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert pending["status"] == "needs_review" and pending["status_label"] == "待核实"
        assert pending["has_location"] is True and (pending["longitude"], pending["latitude"]) == (94.36, 29.6)
        assert pending["review"]["state"] == "pending" and pending["review"]["can_decide"] is True
        assert pending["review"]["pending_node"] == "review"
        assert pending["review"]["options"] == ["approve", "adjust", "reject"]
        assert pending["review"]["why"] == body["parse"]["degradations"]

        decision_url = f"/api/v1/workflow/instances/{review['instance_id']}/nodes/review/decision"
        no_seat = await client.post(decision_url, json={"choice": "approve", "by": "扎西"})
        assert no_seat.status_code == 401, "核签必须有席位，不能靠请求体自报"

        signed = await client.post(decision_url, json={"choice": "approve", "by": "扎西", "comment": "现场确认"}, headers=SEAT)
        assert signed.status_code == 200, signed.text

        done = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert done["status"] == "reviewed" and done["status_label"] == "已核实"
        assert done["review"]["state"] == "approved" and done["review"]["can_decide"] is False
        assert done["review"]["decision"]["label"] == "通过"
        assert done["review"]["decision"]["by"] == "扎西"
        assert done["review"]["decision"]["comment"] == "现场确认"
        assert done["review"]["decision"]["operator_id"] == "duty01"
        assert done["review"]["decision"]["level"] is None

        again = await client.post(decision_url, json={"choice": "reject", "by": "扎西"}, headers=SEAT)
        assert again.status_code == 400, "已签过的核签单不能再签"


@pytest.mark.asyncio
async def test_更正与驳回结论分别外显(container: PlatformContainer) -> None:
    async with _client(container) as client:
        adjusted_body = await _submit(client, note=DECLARED_REPORT)
        adjust_url = f"/api/v1/workflow/instances/{adjusted_body['review']['instance_id']}/nodes/review/decision"
        adjust_payload = {"choice": "adjust", "by": "带班", "comment": "降为橙色转监测", "level": 2}
        response = await client.post(adjust_url, json=adjust_payload, headers=SEAT)
        assert response.status_code == 200, response.text
        adjusted = (await client.get(f"/api/v1/field-reports/{adjusted_body['report']['report_id']}")).json()
        assert adjusted["status"] == "reviewed"
        assert adjusted["review"]["state"] == "adjusted" and adjusted["review"]["decision"]["label"] == "更正"
        assert adjusted["review"]["decision"]["level"] == 2

        rejected_body = await _submit(client, note=DECLARED_REPORT)
        reject_url = f"/api/v1/workflow/instances/{rejected_body['review']['instance_id']}/nodes/review/decision"
        response = await client.post(reject_url, json={"choice": "reject", "by": "带班", "comment": "重复上报"}, headers=SEAT)
        assert response.status_code == 200, response.text
        rejected = (await client.get(f"/api/v1/field-reports/{rejected_body['report']['report_id']}")).json()
        assert rejected["status"] == "reviewed"
        assert rejected["review"]["state"] == "rejected" and rejected["review"]["decision"]["label"] == "驳回"

        board = (await client.get("/api/v1/field-reports")).json()
        assert board["status_counts"]["reviewed"] == 2


@pytest.mark.asyncio
async def test_无预警的低置信上报也入账并待核实(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client, note=THIN_REPORT, reporter="村民")
        assert body["parse"]["risk_level"] is None and body["chain"]["warning_id"] is None
        detail = (await client.get(f"/api/v1/field-reports/{body['report']['report_id']}")).json()
        assert detail["status"] == "needs_review"
        assert detail["warning_id"] is None and detail["chain_risk_level"] is None
        assert detail["review"]["state"] == "pending" and detail["review"]["can_decide"] is True


@pytest.mark.asyncio
async def test_补充信息追加并按时间回显(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client)
        report_id = body["report"]["report_id"]
        first = await client.post(
            f"/api/v1/field-reports/{report_id}/supplements",
            json={"author": "  值班员卓玛  ", "note": "  已到沟口复核，泥位标线正常  "},
        )
        assert first.status_code == 201, first.text
        first_body = first.json()
        assert [(item["author"], item["note"]) for item in first_body["supplements"]] == [("值班员卓玛", "已到沟口复核，泥位标线正常")]
        second = await client.post(
            f"/api/v1/field-reports/{report_id}/supplements",
            json={"author": "巡护员扎西", "note": "新增一处坡面渗水"},
        )
        assert second.status_code == 201
        assert [item["note"] for item in second.json()["supplements"]] == ["已到沟口复核，泥位标线正常", "新增一处坡面渗水"]
        detail = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert len(detail["supplements"]) == 2
        for item in detail["supplements"]:
            assert item["supplement_id"].startswith("sup_") and item["created_at"]


@pytest.mark.asyncio
async def test_补充信息校验与不存在的上报(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client)
        report_id = body["report"]["report_id"]
        too_short = await client.post(f"/api/v1/field-reports/{report_id}/supplements", json={"author": "值班员", "note": "  "})
        assert too_short.status_code == 422
        missing = await client.post(
            "/api/v1/field-reports/rpt_0000000000000000/supplements", json={"author": "值班员", "note": "现场补充说明"}
        )
        assert missing.status_code == 404 and missing.json()["detail"]["code"] == "E_FIELD_REPORT_NOT_FOUND"
        missing_detail = await client.get("/api/v1/field-reports/rpt_0000000000000000")
        assert missing_detail.status_code == 404 and missing_detail.json()["detail"]["code"] == "E_FIELD_REPORT_NOT_FOUND"
        bad_id = await client.get("/api/v1/field-reports/a")
        assert bad_id.status_code == 422


@pytest.mark.asyncio
async def test_清单区划过滤与参数校验(container: PlatformContainer) -> None:
    async with _client(container) as client:
        first = await _submit(client, region=REGION)
        second = await _submit(client, region=OTHER_REGION)
        filtered = (await client.get("/api/v1/field-reports", params={"region_code": OTHER_REGION})).json()
        assert [item["report_id"] for item in filtered["items"]] == [second["report"]["report_id"]]
        assert filtered["items"][0]["region_name"] == "波密县"
        assert filtered["total"] == 1 and filtered["status_counts"]["filed"] == 1
        everything = (await client.get("/api/v1/field-reports", params={"limit": 1})).json()
        assert everything["count"] == 1 and everything["total"] == 2
        assert (await client.get("/api/v1/field-reports", params={"region_code": "bad"})).status_code == 422
        assert (await client.get("/api/v1/field-reports", params={"limit": 0})).status_code == 422
        assert first["report"]["report_id"] != second["report"]["report_id"]


@pytest.mark.asyncio
async def test_台账写入失败不拦上报且回执说明(container: PlatformContainer) -> None:
    async def fail(report: Any) -> None:
        raise RuntimeError("boom")

    container.store.save_field_report = fail  # type: ignore[method-assign]
    async with _client(container) as client:
        response = await client.post("/api/v1/reports", json={"reporter": "巡护员扎西", "region_code": REGION, "note": RULE_REPORT})
        assert response.status_code == 200, response.text
        body = response.json()
        assert "report_id" not in body["report"]
        assert body["report"]["ledger_error"] == "现场信息台账写入失败"
        assert body["chain"]["warning_id"], "台账失败不影响链路产物"
        board = (await client.get("/api/v1/field-reports")).json()
        assert board["items"] == []


@pytest.mark.asyncio
async def test_台账读取失败返回503而不是空清单(container: PlatformContainer) -> None:
    async def fail_list(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db down")

    async def fail_get(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db down")

    container.store.list_field_reports = fail_list  # type: ignore[method-assign]
    container.store.get_field_report = fail_get  # type: ignore[method-assign]
    async with _client(container) as client:
        listed = await client.get("/api/v1/field-reports")
        assert listed.status_code == 503 and listed.json()["detail"]["code"] == "E_FIELD_REPORTS_UNAVAILABLE"
        detail = await client.get("/api/v1/field-reports/rpt_0000000000000000")
        assert detail.status_code == 503


@pytest.mark.asyncio
async def test_核签实例被淘汰或无持久层时如实标缺失(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = await _submit(client, note=DECLARED_REPORT)
        report_id = body["report"]["report_id"]
        instance_id = body["review"]["instance_id"]
        container.workflow._instances.pop(instance_id)  # 模拟内存实例被轮转淘汰

        evicted = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert evicted["status"] == "review_unavailable" and evicted["status_label"] == "待核实 · 无核签单"
        assert evicted["review"]["state"] == "missing" and "未找到核签工单" in evicted["review"]["reason"]
        assert evicted["review"]["can_decide"] is False

        async def fail_batch(ids: Any) -> dict[str, Any]:
            raise RuntimeError("db down")

        container.store.load_workflow_instances = fail_batch  # type: ignore[method-assign]
        unreadable = (await client.get(f"/api/v1/field-reports/{report_id}")).json()
        assert unreadable["review"]["state"] == "unavailable" and "暂不可读" in unreadable["review"]["reason"]
        assert unreadable["status"] == "review_unavailable"
