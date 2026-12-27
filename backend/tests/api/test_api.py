"""HTTP API 测试：端点契约、边界输入、错误码、并发请求与 SSE 事件流。

使用 ASGITransport 直连应用（不起真实端口、不依赖外部服务），
并显式注入已启动的容器，避免 lifespan 重复启动导致的重复订阅。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.connectors.simulator import HazardScenarioSimulator
from aegis.container import PlatformContainer, create_container
from aegis.domain.assess import AssessEvidence
from aegis.domain.chain import ChainResult
from aegis.domain.enums import HazardType
from aegis.domain.messages import TelemetryReading, new_event_id, now_iso, utc_now
from aegis.domain.provenance import DataProvenance
from aegis.domain.site import SiteAttribute, SiteProfile
from aegis.pipeline.board import ChainBoard
from conftest import REGION, api_surface

BASE = "http://testserver"


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[PlatformContainer]:
    ctn = create_container(settings, with_simulator=True)  # 带模拟场站，供 /drill 端点使用（夹具的配置里模拟器是关的）
    await ctn.start()
    yield ctn
    await ctn.shutdown()


@pytest.fixture
async def client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as http_client:
        yield http_client


def surge_readings():
    return HazardScenarioSimulator(scenario="surge", seed=21).collect_at(utc_now())


class _InlineSource:
    """最小 DataSource：把固定读数当作一轮采集结果。"""

    name = "api_smoke"

    def __init__(self, readings: list) -> None:
        self._readings = readings

    async def collect(self) -> list:
        return self._readings


class TestOpsEndpoints:
    async def test_healthz_public(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["contract"] == "agent_message.v1"

    async def test_rain_tool_runs_and_exports_with_memory_backend(self, client: httpx.AsyncClient) -> None:
        root = "/api/v1/datasets"
        catalog = (await client.get(root)).raise_for_status().json()
        assert catalog["storage"] == "memory"
        daily = next(item for item in catalog["items"] if item["id"] == "precip-daily")
        request = {
            "tool": "rain-summary",
            "version": daily["version"],
            "region_code": "540121",
            "date_from": "2020-01-01",
            "date_to": "2020-01-03",
        }
        path = root + "/precip-daily/tools"
        preview = (await client.post(path, json=request)).raise_for_status().json()
        assert preview["counts"]["kept"] == 3
        assert preview["produced"] == 1
        summary = preview["output_preview"][0]
        assert summary["station_id"] == "PR-540121-01"
        assert summary["aggregation"] == "24h" and summary["valid"] == 3
        download = (await client.post(path, params={"download": True}, json=request)).raise_for_status()
        assert download.headers["content-type"] == "application/x-ndjson"
        assert [json.loads(row) for row in download.text.splitlines()] == [summary]
        assert preview["counts"]["date"] > 0
        assert preview["counts"]["region"] > 0
        calls = {(fn["library"], fn["name"]) for step in preview["steps"] for fn in step["functions"]}
        assert {("csv", "DictReader"), ("datetime", "date.fromisoformat"), ("statistics", "fmean")} <= calls
        assert ("json", "dumps") not in calls
        assert preview["samples"][0]["status"] == "kept"
        assert (await client.post(path, json={**request, "source": "../unregistered.csv"})).status_code == 422
        assert (await client.post(path, json={**request, "tool": "event-filter"})).status_code == 422
        assert (await client.post(path, json={**request, "deduplicate": False})).status_code == 422
        assert (await client.post(path, json={**request, "version": "0" * 20})).status_code == 422

    async def test_model_cards_endpoint_reports_real_config_without_fabricated_scores(
        self, client: httpx.AsyncClient, container: PlatformContainer
    ) -> None:
        """§5 模型卡片出口：真实路由/prompt 版本 + 未训练未评测如实 None，不冒充达标。"""
        response = await client.get("/api/v1/agents/model-cards")
        assert response.status_code == 200
        body = response.json()
        assert body["measured_columns"] == []
        cards = {c["agent"]: c for c in body["cards"]}
        assert cards["assess"]["model"] == "qwen-plus"
        assert cards["assess"]["prompt_version"] == "1.3.1"  # 灾种枚举进正文时换的号  # 已迁入版本化真源
        assert cards["execute"]["prompt_version"] == "1.0.0"  # 三分支文案已迁入
        assert cards["perceive"]["prompt_version"] is None  # 未迁入的仍如实留白
        for card in body["cards"]:
            assert card["trained_dataset"] is None and card["eval_score"] is None and card["measured"] is False

    async def test_simulation_run_is_deterministic_and_shape_correct(self, client: httpx.AsyncClient) -> None:
        body = {"rain_base_mm": 60, "rain_spread_mm": 20, "scenarios": 6, "rounds": 4, "playbook": "转移", "seed": 42}
        first = await client.post("/api/v1/simulation/run", json=body)
        second = await client.post("/api/v1/simulation/run", json=body)
        assert first.status_code == 200 and second.status_code == 200
        a, b = first.json(), second.json()
        assert a == b, "同参同种子必须逐字节可复现（§3.6 数字冻结自遥测、确定性）"
        assert a["mode"] == "demo_sandbox"
        assert {"probability_matrix", "timeline", "playbook_comparison", "roles"} <= set(a)
        assert {row["playbook"] for row in a["playbook_comparison"]} == {"转移", "封路", "不行动"}
        # §4.4：出口必须说清"这一份是谁选的、选了几次"，否则前端只能显示四个字符串当多角色。
        assert a["roles"]["policy"] == "rule" and a["roles"]["asked"] == a["roles"]["calls"] == 16
        assert [row["key"] for row in a["roles"]["roles"]] == ["commander", "rescue", "residents", "monitor"]
        for row in a["timeline"]:
            assert set(row["actions"]) == {"commander", "rescue", "residents", "monitor"}
            assert row["applied_playbook"] == "转移" and row["mitigation"] == 0.6

    async def test_simulation_cost_cap_downscales_scenarios(self, client: httpx.AsyncClient) -> None:
        body = {"scenarios": 64, "rounds": 24, "token_budget": 100, "playbook": "转移", "seed": 7}
        data = (await client.post("/api/v1/simulation/run", json=body)).json()
        assert data["cost"]["downscaled"] is True
        assert 1 <= data["cost"]["effective_scenarios"] < 64

    async def test_simulation_rejects_unknown_playbook(self, client: httpx.AsyncClient) -> None:
        assert (await client.post("/api/v1/simulation/run", json={"playbook": "躺平"})).status_code == 422

    async def test_data_api_open_when_service_token_unset(self, client: httpx.AsyncClient) -> None:
        # 默认 service_token="" → 数据 API 不校验（向后兼容内部装配/演练/前端调用）。
        assert (await client.get("/api/v1/telemetry")).status_code == 200

    async def test_data_api_requires_service_token_when_configured(self) -> None:
        cfg = Settings(
            env="test", bus_backend="memory", store_backend="memory", simulator_enabled=False, delivery_mode="mock", service_token="s3cr3t"
        )
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(cfg, container=ctn)), base_url=BASE) as c:
                assert (await c.get("/api/v1/telemetry")).status_code == 401
                assert (await c.get("/api/v1/telemetry", headers={"X-Aegis-Token": "wrong"})).status_code == 401
                assert (await c.get("/api/v1/telemetry", headers={"X-Aegis-Token": "s3cr3t"})).status_code == 200
        finally:
            await ctn.shutdown()

    @pytest.mark.parametrize(
        ("path", "expect"),
        [
            ("/api/v1/cases/recall?q=泥石流", 401),
            ("/api/v1/retrieval/search?q=泥石流", 401),
            ("/api/v1/memory/shared", 401),
        ],
    )
    async def test_智能体真在用的读端点也在这个鉴权面里(self, path: str, expect: int) -> None:
        """§4.8.1：`RestAssessContext` 逐条请求的就是这几个路径。

        漏一个的表现是"配了令牌"与"真的在拦"脱钩——客户端认真带 Bearer、服务端认真不校验，
        而同一份数据经 MCP 工具面取时反倒被拦（`api/app.py` 的 MCP 闸与数据面共用同一个 `deps.presented_token`）。
        两个面同一口径，才是这一节原本要的东西。
        """
        cfg = Settings(
            env="test", bus_backend="memory", store_backend="memory", simulator_enabled=False, delivery_mode="mock", service_token="s3cr3t"
        )
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(cfg, container=ctn)), base_url=BASE) as c:
                assert (await c.get(path)).status_code == expect, "没带凭据必须被拒"
                assert (await c.get(path, headers={"X-Aegis-Token": "wrong"})).status_code == expect
                for header in ({"X-Aegis-Token": "s3cr3t"}, {"authorization": "Bearer s3cr3t"}):
                    # 带对凭据后不要求 200：这台没开检索，放行后是 503（腿没装配），那是一行事实不是鉴权失败
                    assert (await c.get(path, headers=header)).status_code != expect, f"{header} 应当通过鉴权"
        finally:
            await ctn.shutdown()

    async def test_readyz_reports_state(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/readyz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ready"
        assert body["bus"] == "memory"
        assert "store" in body
        # 夹具只起了容器、没起智能体：探针必须同时给出"总线就绪"与"没人接单"两件事。
        assert body["agents_online"] == 0
        assert body["agents_degraded"] is True
        assert body["agent_runtime"] == "mock（未请求启动）"

    async def test_readyz_零在线后登记智能体即恢复(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        """`agents_degraded` 是当前事实而不是启动快照：外部智能体登记后必须立刻转绿。"""
        from aegis.agents.mock import start_mock_agents

        assert (await client.get("/readyz")).json()["agents_degraded"] is True
        agents = await start_mock_agents(container.transport, heartbeat_interval=0.05)
        await asyncio.sleep(0.1)
        await container.transport.idle()
        try:
            body = (await client.get("/readyz")).json()
            # 一项能力一个替身（与生产拓扑同构）：5 类共 12 个本体
            assert body["agents_online"] == 12
            assert body["agents_degraded"] is False
        finally:
            for agent in agents:
                await agent.stop()

    async def test_readyz带着链路进程内资源那一块(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        """D7 收口后只剩一条编排路径：盘面漏收与实例被上界挤掉，是它仅有的两个进程内泄漏面。

        两个数都只在有对照时读得懂，所以一并给出容量上界；跑完一次链路再取一次，
        是为了让"开—收成对"这件事在探针上留下证据，而不是只活在那条单测里。
        """
        before = (await client.get("/readyz")).json()["chain"]
        assert before["open_boards"] == 0, "一次链路都没跑过就不是 0：说明启动过程里有人开了盘没收回"
        assert before["held"] == 0 and before["evicted"] == 0
        assert before["capacity"] >= 8, "容量下限由引擎守住（留太少会把还在被人看的实例也挤掉）"
        # 内存后端没有恢复源：三个恢复计数必须显式为 0，恢复失败也要能在这里看见"没有失败"。
        assert (before["recovered_definitions"], before["recovered_instances"], before["interrupted_instances"]) == (0, 0, 0)
        assert before["recovery_error"] is None

        await container.chain.process([], region_code=REGION)
        after = (await client.get("/readyz")).json()["chain"]
        assert after["open_boards"] == 0, "正常跑完一条链路后盘面必须归零"
        assert after["evicted"] == 0

    async def test_盘面漏收时探针当场看得见(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        """判定力来自一次真漏收：把 `finally` 里的收盘改掉，这一格就不再归零（变异 N3 走的就是这条路）。"""
        stations = container.chain.stations
        trace = "trc_" + "a" * 16
        stations.open(ChainBoard(result=ChainResult(trace_id=trace, event_id=new_event_id()), trace=trace, region=REGION, readings=[]))
        try:
            body = (await client.get("/readyz")).json()["chain"]
            assert body["open_boards"] == 1, body
            assert body["traces"] == [trace], "漏收的那张盘要能被点名，否则运维只能看到个数字"
        finally:
            stations.close(trace)
        assert (await client.get("/readyz")).json()["chain"]["open_boards"] == 0

    async def test_readyz_503_when_bus_down(self, settings: Settings) -> None:
        ctn = create_container(settings, with_simulator=False)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(settings, container=ctn)), base_url=BASE)
        async with client:
            response = await client.get("/readyz")
        assert response.status_code == 503

    async def test_prometheus_metrics(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.ingest.add_source(_InlineSource(surge_readings()))
        await container.ingest.ingest_once()
        response = await client.get("/metrics")
        assert response.status_code == 200
        assert "aegis_gateway_events_total" in response.text
        assert "aegis_latency_ms" in response.text


class TestTelemetryEndpoints:
    async def test_empty_query(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/telemetry")
        assert response.status_code == 200
        assert response.json() == {"count": 0, "items": []}

    async def test_query_after_ingest(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        readings = surge_readings()
        await container.store.telemetry.add(readings)
        response = await client.get("/api/v1/telemetry", params={"region_code": "540121", "limit": 50})
        body = response.json()
        assert response.status_code == 200
        assert body["count"] == len([r for r in readings if r.region_code == "540121"])
        assert {item["region_code"] for item in body["items"]} == {"540121"}

    async def test_limit_bounds_rejected(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/telemetry", params={"limit": 0})).status_code == 422
        assert (await client.get("/api/v1/telemetry", params={"limit": 6000})).status_code == 422


class TestDrillEndpoint:
    async def test_surge_drill_produces_warning(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "surge"
        response = await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})
        assert response.status_code == 200
        body = response.json()
        assert body["ingest"]["readings"] > 0
        assert body["regions"] >= 1
        assert any(chain["acted"] for chain in body["chains"]), body["chains"]

    async def test_normal_drill_does_not_alert(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "normal"
        field_readings = [row.model_copy(update={"source": "mqtt"}) for row in surge_readings()]
        await container.store.telemetry.add(field_readings)
        response = await client.post("/api/v1/drill/run", json={"scenario": "normal", "ticks": 1})
        assert response.status_code == 200
        assert container.store.telemetry.query(limit=100) == field_readings
        response = await client.get("/api/v1/warnings")
        assert response.json()["count"] == 0

    async def test_invalid_scenario_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/drill/run", json={"scenario": "typhoon"})
        assert response.status_code == 422

    async def test_invalid_region_code_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/drill/run", json={"scenario": "surge", "region_code": "abc"})
        assert response.status_code == 422

    async def test_ticks_bounds(self, client: httpx.AsyncClient) -> None:
        assert (await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 0})).status_code == 422
        assert (await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 51})).status_code == 422


class TestWarningAndTaskEndpoints:
    async def test_warning_listing_and_detail(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "surge"
        await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})

        listing = (await client.get("/api/v1/warnings", params={"limit": 20})).json()
        assert listing["count"] >= 1
        warning_id = listing["items"][0]["warning_id"]

        detail = await client.get(f"/api/v1/warnings/{warning_id}")
        assert detail.status_code == 200
        assert detail.json()["warning_id"] == warning_id
        assert detail.json()["channels"]
        first = (await client.get("/api/v1/warnings?limit=1&include_regions=true")).raise_for_status().json()
        assert first["regions"] == sorted({code for row in listing["items"] for code in row["region_codes"]})

    async def test_warning_filter_by_region(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        """过滤要有正反两判：旧写法只有一句 `all(...)`，端点返回空列表时照样绿。"""
        container.simulator.scenario = "surge"
        await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})
        listing = (await client.get("/api/v1/warnings", params={"region_code": "540121"})).json()
        assert listing["items"], "surge 演练之后 540121 一条预警都没有：这条过滤没在过滤任何东西"
        assert all("540121" in item["region_codes"] for item in listing["items"])
        other = (await client.get("/api/v1/warnings", params={"region_code": "000000"})).json()
        assert other["items"] == [], f"换了区号还返回同一批：region_code 根本没参与筛选 {[i['region_codes'] for i in other['items']]}"

    async def test_task_detail_and_404(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "surge"
        await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})
        chains = (await client.get("/api/v1/events")).json()["items"]
        unit_ids = [uid for chain in chains for uid in chain["task_units"]]
        assert unit_ids
        assert (await client.get(f"/api/v1/tasks/{unit_ids[0]}")).status_code == 200
        assert (await client.get("/api/v1/tasks/stu_" + "0" * 16)).status_code == 404

        warning = (await client.get("/api/v1/warnings")).json()["items"][0]
        for index in range(205):
            await container.store.chains.add(ChainResult(trace_id=f"after-{index}", event_id=f"after-{index}"))
        listing = (await client.get("/api/v1/warnings", params={"page": 1, "q": warning["warning_id"]})).raise_for_status().json()
        assert listing["total"] == 1 and listing["items"][0]["warning_id"] == warning["warning_id"]
        detail = (await client.get(f"/api/v1/warnings/{warning['warning_id']}/tasks")).raise_for_status().json()
        assert detail["items"]
        assert {item["event_id"] for item in detail["items"]} == {warning["event_id"]}

    async def test_warning_404(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/warnings/wrn_doesnotexist")).status_code == 404


class TestAgentEndpoints:
    async def test_agents_empty_by_default(self, client: httpx.AsyncClient) -> None:
        body = (await client.get("/api/v1/agents")).json()
        assert body["online"] == 0
        assert body["items"] == []

    async def test_agents_visible_after_register(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        from aegis.agents.mock import start_mock_agents

        agents = await start_mock_agents(container.transport, heartbeat_interval=0.05)
        await asyncio.sleep(0.1)
        await container.transport.idle()
        try:
            body = (await client.get("/api/v1/agents")).json()
            # 一项能力一个替身（与生产拓扑同构）：5 类共 12 个本体
            assert body["online"] == 12
            assert {"perceive.mock01", "assess.mock01", "plan.mock01"} <= {a["agent_id"] for a in body["items"]}
        finally:
            for agent in agents:
                await agent.stop()

    async def test_collaboration_rate(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        from aegis.agents.mock import start_mock_agents

        agents = await start_mock_agents(container.transport, heartbeat_interval=0.05)
        await asyncio.sleep(0.1)
        try:
            container.simulator.scenario = "surge"
            await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})
            body = (await client.get("/api/v1/collaboration")).json()
            # 旧写法 `success_rate in (1.0, None) or >= 0.9` 让"一笔事务都没有"（None）直接达标。
            assert body["transactions"], "跑了 surge 却没留下任何协同事务：成功率那句没有底子"
            assert body["success_rate"] is not None and body["success_rate"] >= 0.9, body["success_rate"]
            first = body["transactions"][0]
            assert {"trace_id", "outcome", "latency_ms"} <= set(first), f"事务形状不对，报表侧读不到东西：{sorted(first)}"
        finally:
            for agent in agents:
                await agent.stop()

    async def test_latency_report_structure(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "surge"
        await client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1})
        body = (await client.get("/api/v1/metrics/latency")).json()
        assert "sla_thresholds" in body and "metrics" in body and "collaboration" in body
        assert body["violations"] == {}


class TestStreamEndpointContract:
    async def test_stream_route_is_registered(self, client: httpx.AsyncClient) -> None:
        """流式行为由 tests/api/test_sse_live.py 用真实服务器验证；
        此处只固定路由存在性与响应类型，避免 ASGITransport 缓冲导致的假失败。"""
        response = await client.get("/openapi.json")
        assert response.status_code == 200
        assert "/api/v1/events/stream" in response.json()["paths"]


class TestConcurrentRequests:
    async def test_parallel_reads_are_isolated(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        readings = surge_readings()
        await container.store.telemetry.add(readings)
        responses = await asyncio.gather(*(client.get("/api/v1/telemetry", params={"limit": 10}) for _ in range(30)))
        assert all(r.status_code == 200 for r in responses)
        counts = {len(r.json()["items"]) for r in responses}
        assert len(counts) == 1, "并发读取返回了不一致的结果"

    async def test_parallel_drills_serialise_safely(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        container.simulator.scenario = "surge"
        responses = await asyncio.gather(*(client.post("/api/v1/drill/run", json={"scenario": "surge", "ticks": 1}) for _ in range(6)))
        assert all(r.status_code == 200 for r in responses)
        listing = (await client.get("/api/v1/warnings", params={"limit": 500})).json()
        assert len({item["warning_id"] for item in listing["items"]}) == listing["count"]


class TestChainAuditEndpoint:
    """`GET /api/v1/audit/chain/{trace_id}`：台账直读面的三档回答（200/404-空/503）与鉴权。"""

    async def test_内存形态回503并说清为什么(self, client: httpx.AsyncClient) -> None:
        """内存后端那份台账随进程走，回一份空清单会被读成"这条 trace 没发生过"。"""
        response = await client.get(f"/api/v1/audit/chain/trc_{'0' * 16}")
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "E_AUDIT_UNAVAILABLE"

    async def test_trace形状不对当场422(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/audit/chain/trc_短")).status_code == 422

    async def test_审计面也在数据API同一个鉴权面上(self) -> None:
        cfg = Settings(
            env="test", bus_backend="memory", store_backend="memory", simulator_enabled=False, delivery_mode="mock", service_token="s3cr3t"
        )
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(cfg, container=ctn)), base_url=BASE) as c:
                url = f"/api/v1/audit/chain/trc_{'0' * 16}"
                assert (await c.get(url)).status_code == 401, "审计行里有模型/Prompt 版本与结论，裸放着就是把 D10 的凭证泄露面开大"
                assert (await c.get(url, headers={"X-Aegis-Token": "s3cr3t"})).status_code == 503
        finally:
            await ctn.shutdown()


def _token_settings() -> Settings:
    return Settings(
        env="test",
        bus_backend="memory",
        store_backend="memory",
        simulator_enabled=False,
        delivery_mode="mock",
        service_token="s3cr3t",
    )


def _api_paths(app: Any) -> list[str]:
    """从装配好的对外契约面取业务 API 路径：这条门禁的覆盖面因此跟着路由表长，不靠人记得挂闸。"""
    return sorted(api_surface(app))


#: 永不结束的响应（事件流）：ASGITransport 要把响应体读完才返回，这类路径只能验"不带凭据必 401"
#: （那是中间件在进应用之前就答的），验不了"带对凭据后不是 401"——那半截由其余路由逐条覆盖。
STREAMING_PATHS = frozenset({"/api/v1/events/stream"})


async def _status(client: httpx.AsyncClient, path: str, headers: dict[str, str]) -> int:
    """取一次状态码，并给"某条路由把请求挂住"留一个会说话的红。"""

    async def probe() -> int:
        return (await client.get(path, headers=headers)).status_code

    try:
        return await asyncio.wait_for(probe(), timeout=10.0)
    except TimeoutError as exc:
        raise AssertionError(f"{path} 读了 10 秒还没结束：非流式路由不该这样，流式路由要登记进 STREAMING_PATHS") from exc


class TestTokenGateCoversWholeApiSurface:
    """§4.8.1：鉴权面只认"这是不是业务 API"，不认"这条路由有没有人记得挂依赖"。

    上一版是在 11 条路由上手工挂 `dependencies=`，于是 `/api/v1/warnings`、`/api/v1/rules/*`、
    `/api/v1/reports`、`/api/v1/simulation/run` 与整条 workflow/assistant 路由在配了令牌的部署里
    其实谁都能读写——文档那句"配了令牌就在拦"只对手工挂过的那几条成立。判据改从路由表取路径
    逐条指认之后，新增端点默认被覆盖，漏挂这件事结构上不可能再发生。
    """

    async def test_每一条api路由不带凭据都是401(self) -> None:
        cfg = _token_settings()
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            app = create_app(cfg, container=ctn)
            paths = _api_paths(app)
            assert len(paths) >= 25, f"路由表里只数到 {len(paths)} 条业务路由：路由形状变了，这条门禁要跟着改（不是把断言删掉）"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
                for path in paths:
                    assert await _status(c, path, {}) == 401, f"{path} 裸奔：配了令牌却谁都不拦"
        finally:
            await ctn.shutdown()

    async def test_带对凭据后不是鉴权失败(self) -> None:
        """正向对照：只验"不带都 401"会放过一个永远返回 401 的闸——那也照样"绿"。"""
        cfg = _token_settings()
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            app = create_app(cfg, container=ctn)
            paths = _api_paths(app)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
                for path in paths:
                    if path in STREAMING_PATHS:
                        continue
                    for header in ({"X-Aegis-Token": "s3cr3t"}, {"authorization": "Bearer s3cr3t"}):
                        status = await _status(c, path, header)
                        assert status != 401, f"{path} 带着正确凭据仍被拒（{header}）：鉴权面把合法客户端也挡了"
                covered = len([path for path in paths if path not in STREAMING_PATHS])
                assert covered >= len(paths) - 2, f"只逐条验了 {covered}/{len(paths)} 条，跳过的比例大到盖住了真缺口"
        finally:
            await ctn.shutdown()

    async def test_运维探针与指标抓取仍然免鉴权(self) -> None:
        """`/healthz`、`/readyz`、`/metrics` 不在 `/api/` 下：容器探针和 Prometheus 不该带业务凭据。"""
        cfg = _token_settings()
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            app = create_app(cfg, container=ctn)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
                assert (await c.get("/healthz")).status_code == 200
                assert (await c.get("/readyz")).status_code == 200
                assert (await c.get("/metrics")).status_code == 200
        finally:
            await ctn.shutdown()

    async def test_未配令牌时业务面照常开放(self) -> None:
        """默认形态不变：`service_token=""` 时这条闸不存在（装配/演练/本机前端都不受影响）。"""
        cfg = Settings(env="test", bus_backend="memory", store_backend="memory", simulator_enabled=False, delivery_mode="mock")
        ctn = create_container(cfg, with_simulator=False)
        await ctn.start()
        try:
            app = create_app(cfg, container=ctn)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
                assert (await c.get("/api/v1/warnings")).status_code == 200
                assert (await c.get("/api/v1/workflow/definitions")).status_code == 200
        finally:
            await ctn.shutdown()


def _profile() -> SiteProfile:
    return SiteProfile(
        region_code=REGION,
        name="测试区",
        hazard_types=[HazardType.DEBRIS_FLOW],
        attributes=[
            SiteAttribute(key="slope_angle_deg", value=42.0, unit="deg", source="demo_survey"),
            SiteAttribute(key="aspect", value="N", source="demo_survey"),
        ],
        provenance=DataProvenance(data_kind="demo", sources=["site_profile:demo"], is_mock=True),
    )


class TestAssessDataApi:
    """研判数据面：遥测时间窗、证据包读面、区域画像读面。"""

    async def test_遥测时间窗过滤与逆序窗拒绝(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        now = utc_now()
        await container.store.telemetry.add(
            [
                TelemetryReading(
                    station_id="RG-T1",
                    metric="rain_10min",
                    value=1.0,
                    unit="mm",
                    region_code=REGION,
                    observed_at=now_iso(now - timedelta(hours=2)),
                ),
                TelemetryReading(
                    station_id="RG-T1", metric="rain_10min", value=2.0, unit="mm", region_code=REGION, observed_at=now_iso(now)
                ),
            ]
        )
        since = now_iso(now - timedelta(hours=1))
        body = (await client.get("/api/v1/telemetry", params={"region_code": REGION, "since": since})).json()
        assert body["count"] == 1, "窗口外的旧读数不该出现"
        assert body["items"][0]["value"] == 2.0

        inverted = await client.get("/api/v1/telemetry", params={"since": now_iso(now), "until": since})
        assert inverted.status_code == 422
        assert inverted.json()["detail"]["code"] == "E_BAD_WINDOW"
        naive = await client.get("/api/v1/telemetry", params={"since": "2026-01-01T00:00:00"})
        assert naive.status_code == 422, "裸时间会被按本地时区猜一遍，必须拒绝"

    async def test_证据读面与推送腿同一构造口径(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        now = utc_now()
        await container.store.telemetry.add(
            [
                TelemetryReading(
                    station_id="RG-E1", metric="rain_10min", value=1.2, unit="mm", region_code=REGION, observed_at=now_iso(now)
                ),
                TelemetryReading(
                    station_id="GNS-E1",
                    metric="displacement_mm",
                    value=0.0,
                    unit="mm",
                    region_code=REGION,
                    observed_at=now_iso(now - timedelta(hours=1)),
                ),
                TelemetryReading(
                    station_id="GNS-E1", metric="displacement_mm", value=2.0, unit="mm", region_code=REGION, observed_at=now_iso(now)
                ),
            ]
        )
        await container.store.upsert_site_profile(_profile())

        response = await client.get("/api/v1/assess/evidence", params={"region_code": REGION, "window_minutes": 90})
        assert response.status_code == 200
        evidence = AssessEvidence.model_validate(response.json())
        assert evidence.region_code == REGION and evidence.window == "90m"
        factors = {item.factor: item for item in evidence.observations}
        assert factors["rainfall_mm_h"].max_value == pytest.approx(7.2), "10 分钟雨量要按 ×6 折成小时雨强"
        assert factors["displacement_mm_day"].max_value == pytest.approx(48.0), "2mm/1h → 48mm/day"
        assert factors["slope_angle_deg"].quality == "site", "静态孕灾属性以 site 口径透传"
        assert factors["aspect"].class_value == "N"
        assert evidence.provenance.data_kind == "mock" and evidence.provenance.is_mock is True

    async def test_站点画像读面_列表与单条与404(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        await container.store.upsert_site_profile(_profile())
        listed = (await client.get("/api/v1/site-profiles", params={"region_code": REGION})).json()
        assert listed["count"] == 1 and listed["items"][0]["region_code"] == REGION

        single = await client.get(f"/api/v1/site-profiles/{REGION}")
        assert single.status_code == 200
        assert {attr["key"] for attr in single.json()["attributes"]} == {"slope_angle_deg", "aspect"}

        missing = await client.get("/api/v1/site-profiles/999999")
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "E_SITE_PROFILE_NOT_FOUND"


class TestHazardWorkflowEndpoint:
    """灾种闭环入口：闭环本体在册时交回报告；不在册时 503 如实拒绝。"""

    async def test_workflow_returns_loop_report(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        from aegis.agents.mock import start_mock_agents

        agents = await start_mock_agents(container.transport, latency_ms=2.0, heartbeat_interval=0.05)
        try:
            await container.transport.idle()
            response = await client.post(
                "/api/v1/hazards/workflow",
                json={"hazard_type": "debris_flow", "region": "540121", "event_id": "evt_" + "a" * 12},
            )
        finally:
            for agent in agents:
                await agent.stop()
        assert response.status_code == 200, response.text
        body = response.json()
        # mock 替身交回的是闭环报告的形状，不是异常
        assert body["hazard_type"] == "debris_flow"
        assert body["task_status"] in {"completed", "partially_completed", "insufficient_data", "failed", "need_clarification"}
        assert isinstance(body["agent_status"], dict) and body["agent_status"]
        assert isinstance(body["final_report"], dict)

    async def test_workflow_rejects_missing_hazard_type(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow", json={"region": "540121"})
        assert response.status_code == 422

    async def test_workflow_rejects_bad_event_id(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow", json={"hazard_type": "debris_flow", "event_id": "not-an-event"})
        assert response.status_code == 422

    async def test_workflow_timeout_clamped_to_contract_ceiling(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow", json={"hazard_type": "debris_flow", "timeout_ms": 10_000_000})
        assert response.status_code == 422


class TestHazardMultiWorkflowEndpoint:
    """多灾种入口（阶段 18）：逐灾种独立闭环，不合并成单一结论。"""

    async def _post(self, client: httpx.AsyncClient, container: PlatformContainer, payload: dict):
        from aegis.agents.mock import start_mock_agents

        agents = await start_mock_agents(container.transport, latency_ms=2.0, heartbeat_interval=0.05)
        try:
            await container.transport.idle()
            return await client.post("/api/v1/hazards/workflow/multi", json=payload)
        finally:
            for agent in agents:
                await agent.stop()

    async def test_显式指定多个灾种时逐条独立返回(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        response = await self._post(client, container, {"hazard_types": ["landslide", "debris_flow"], "region": "西藏林芝市波密县"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["hazard_types"] == ["landslide", "debris_flow"]
        assert len(body["results"]) == 2
        assert {item["hazard_type"] for item in body["results"]} == {"landslide", "debris_flow"}
        assert "不把多个灾种合并成单一风险结论" in body["aggregate"]["note"]

    async def test_未指定灾种时从研究内容识别(self, client: httpx.AsyncClient, container: PlatformContainer) -> None:
        response = await self._post(
            client,
            container,
            {"user_request": "同时研究滑坡和泥石流风险，分析主要危险因素和可能的触发条件", "region": "西藏林芝市波密县"},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body["hazard_types"]) == {"landslide", "debris_flow"}
        assert body["hazard_resolution"]["method"] == "inferred"

    async def test_识别不到灾种时明确拒绝而不是猜(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow/multi", json={"user_request": "看看这个地区怎么样"})

        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["code"] == "HAZARD_NOT_IDENTIFIED"

    async def test_范围外灾种如实列出(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow/multi", json={"user_request": "分析地震和洪水风险"})

        assert response.status_code == 422
        detail = response.json()["detail"]
        assert "地震" in detail["out_of_scope_terms"]

    async def test_显式给了无效灾种名时列在invalid里(self, client: httpx.AsyncClient) -> None:
        response = await client.post("/api/v1/hazards/workflow/multi", json={"hazard_types": ["地震"]})

        assert response.status_code == 422
        assert "地震" in response.json()["detail"]["invalid_hazard_names"]

    async def test_workflow_without_loop_agent_is_503(self, settings: Settings) -> None:
        """灾种模块不在册（runtime=off 没有智能体）时，端点必须如实 503，而不是编一份空报告。"""
        ctn = create_container(settings.model_copy(update={"agent_runtime": "off"}), with_simulator=False)
        await ctn.start()
        try:
            app = create_app(ctn.settings, container=ctn)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
                response = await client.post("/api/v1/hazards/workflow", json={"hazard_type": "debris_flow"})
            assert response.status_code == 503, response.text
            assert response.json()["detail"]["code"] == "E_NO_CAPABLE_AGENT"
        finally:
            await ctn.shutdown()
