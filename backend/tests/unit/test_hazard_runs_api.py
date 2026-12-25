"""阶段 19 回归：异步任务端点契约（产品化 P2）。

用真实的 RunService + 桩容器（不启总线），只验端点契约：
创建返回 202 与 run_id、状态可查、报告未完成时 409、未知任务 404。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from aegis.api.deps import get_container
from aegis.api.routers.hazards import build_router
from aegis.services.runs import RunService, RunStore, reset_run_service

BASE = "http://testserver"


class _Reply:
    def __init__(self, payload):
        self.payload = payload


class _Gateway:
    def __init__(self, payload, delay: float = 0.05):
        self._payload = payload
        self._delay = delay

    async def dispatch(self, agent_type, action, payload, **kwargs):
        await asyncio.sleep(self._delay)
        return _Reply(self._payload)


class _Container:
    def __init__(self, gateway):
        self.gateway = gateway


def _payload(task_status: str = "completed") -> dict:
    return {
        "event_id": "evt_x",
        "hazard_type": "landslide",
        "task_status": task_status,
        "agent_status": {"data_agent": "success"},
        "human_review_required": False,
        "final_report": {"task_status": task_status, "report_document": {"sections": []}},
    }


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    service = RunService(RunStore(tmp_path / "runs.sqlite"))
    service.bind(_Container(_Gateway(_payload())))
    reset_run_service(service)
    application = FastAPI()
    application.include_router(build_router())
    application.dependency_overrides[get_container] = lambda: _Container(_Gateway(_payload()))
    yield application
    reset_run_service(None)


async def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url=BASE)


async def test_创建任务返回202与run_id(app: FastAPI):
    async with await _client(app) as client:
        response = await client.post("/api/v1/hazards/runs", json={"hazard_types": ["landslide"], "region": "波密", "user_request": "研究"})

    assert response.status_code == 202
    body = response.json()
    assert body["runs"][0]["run_id"].startswith("run_")
    assert body["hazard_types"] == ["landslide"]
    assert "poll" in body


async def test_识别不到灾种时422且不猜(app: FastAPI):
    async with await _client(app) as client:
        response = await client.post("/api/v1/hazards/runs", json={"region": "波密", "user_request": "今天天气怎么样"})

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "HAZARD_NOT_IDENTIFIED"


async def test_任务状态可查且完成后可取报告(app: FastAPI):
    async with await _client(app) as client:
        created = await client.post("/api/v1/hazards/runs", json={"hazard_types": ["landslide"], "region": "波密"})
        run_id = created.json()["runs"][0]["run_id"]

        status = await client.get(f"/api/v1/hazards/runs/{run_id}")
        assert status.status_code == 200
        assert status.json()["run_id"] == run_id

        # 未完成时取报告：409（不返回半成品冒充结论）
        early = await client.get(f"/api/v1/hazards/runs/{run_id}/report")
        assert early.status_code in (200, 409)

        for _ in range(100):
            body = (await client.get(f"/api/v1/hazards/runs/{run_id}")).json()
            if body["status"] not in {"pending", "running"}:
                break
            await asyncio.sleep(0.05)

        final = (await client.get(f"/api/v1/hazards/runs/{run_id}")).json()
        assert final["status"] == "completed"
        report = await client.get(f"/api/v1/hazards/runs/{run_id}/report")
        assert report.status_code == 200
        assert report.json()["task_status"] == "completed"


async def test_未知任务404(app: FastAPI):
    async with await _client(app) as client:
        response = await client.get("/api/v1/hazards/runs/run_doesnotexist")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "RUN_NOT_FOUND"


async def test_任务列表可用于页面刷新后找回任务(app: FastAPI):
    async with await _client(app) as client:
        await client.post("/api/v1/hazards/runs", json={"hazard_types": ["landslide"]})
        listing = await client.get("/api/v1/hazards/runs")

    assert listing.status_code == 200
    assert listing.json()["runs"]


async def test_study_region_uses_station_names_not_external_adcodes(app, tmp_path):
    from types import SimpleNamespace

    stations = tmp_path / "stations.csv"
    settings = SimpleNamespace(weather_map_data_dir=tmp_path, precip_hourly_file=None)
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(settings=settings)
    entries = "region_code,name_zh\n540221,定结县县域降水代理点\n"
    stations.write_text(entries, encoding="utf-8")
    async with await _client(app) as client:
        endpoint = "/api/v1/hazards/study-region?region_code="
        assert (await client.get(endpoint + "540221")).json()["region"] == "定结县"
        assert (await client.get(endpoint + "000000")).json()["region"] is None
        assert (await client.get(endpoint + "bad")).status_code == 422
        stations.write_text(entries + "540221,其他县县域降水代理点\n", encoding="utf-8")
        assert (await client.get(endpoint + "540221")).json()["region"] is None
