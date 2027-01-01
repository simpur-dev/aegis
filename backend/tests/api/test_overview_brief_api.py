"""区域风险简报接口：真实目录/地形/文献 + 运行态历史画像，缺项如实标注。"""

from collections.abc import AsyncIterator

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from aegis.domain.provenance import DataProvenance
from aegis.domain.site import SiteAttribute, SiteProfile


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[PlatformContainer]:
    ctn = create_container(settings, with_simulator=False)
    await ctn.start()
    try:
        yield ctn
    finally:
        await ctn.shutdown()


@pytest.fixture
async def client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http_client:
        yield http_client


def _history_profile() -> SiteProfile:
    return SiteProfile(
        region_code="540402",
        name="林芝市巴宜区 历史灾害画像（数据集聚合）",
        hazard_types=["debris_flow", "rockfall"],
        attributes=[
            SiteAttribute(key="history_rockfall_events_10y", value=12.0, unit="起", source="sciencedb-road-census"),
            SiteAttribute(key="history_debris_flow_events_10y", value=2.0, unit="起", source="sciencedb-road-census"),
            SiteAttribute(key="history_total_events_10y", value=14.0, unit="起", source="sciencedb-road-census"),
            SiteAttribute(key="history_dominant_hazard", value="崩塌", source="sciencedb-road-census"),
            SiteAttribute(key="history_peak_month", value="7月", source="sciencedb-road-census"),
            SiteAttribute(key="history_peak_year", value="2021年", source="sciencedb-road-census"),
        ],
        provenance=DataProvenance(
            data_kind="derived",
            sources=["sciencedb-road-census"],
            disclaimer="公路沿线台账统计（非全县面覆盖）；先验供研判参考，不得据此抬等级",
        ),
    )


async def test_brief_combines_history_terrain_precip_and_literature(client: httpx.AsyncClient, container: PlatformContainer) -> None:
    await container.store.upsert_site_profile(_history_profile())
    response = await client.get("/api/v1/overview/regions/540402/brief")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, max-age=300"
    body = response.json()
    assert body["region_code"] == "540402" and body["name"] == "巴宜区" and body["prefecture"] == "林芝市"
    assert body["history"]["status"] == "ready"
    history = body["history"]["data"]
    assert history["total_events"] == 14
    assert history["events"] == [
        {"hazard": "rockfall", "label": "崩塌", "count": 12},
        {"hazard": "debris_flow", "label": "泥石流", "count": 2},
    ]
    assert history["dominant_hazard"] == "崩塌" and history["peak_month"] == "7月" and history["peak_year"] == "2021年"
    assert "年份和月份统计包含灾种未明确的已发生记录" in history["note"]
    assert body["terrain"]["status"] == "ready"
    terrain = body["terrain"]["data"]
    assert terrain["radius_km"] == 8
    assert terrain["elevation_m"]["min"] <= terrain["elevation_m"]["max"]
    assert terrain["slope_deg"]["mean_deg"] <= terrain["slope_deg"]["p90_deg"]
    assert len(terrain["tiles"]) >= 1
    assert body["precip"]["status"] == "ready"
    assert body["precip"]["data"]["years"] == ["2020", "2021", "2022"]
    assert body["precip"]["data"]["complete_months"] == 36
    assert body["precip"]["data"]["station_id"] == "PR-540121-01"
    literature = body["literature"]["data"]
    assert body["literature"]["status"] == "ready" and 0 < len(literature) <= 4
    assert {item["scope"] for item in literature} == {"reference_only"}
    assert any(item["topic"] == "崩塌调查要素" for item in literature)
    assert body["gaps"] == []
    assert [source["name"] for source in body["sources"]] == ["区划目录", "历史降水", "历史灾害画像", "驻地周边地形", "方法参考"]


async def test_brief_reports_missing_profile_and_uncovered_archive_as_gaps(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/overview/regions/540424/brief")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "波密县"
    assert body["history"]["status"] == "empty" and "暂无历史灾害画像" in body["history"]["reason"]
    assert body["precip"]["status"] == "empty" and "未覆盖" in body["precip"]["reason"]
    assert body["terrain"]["status"] == "ready"
    assert body["literature"]["status"] == "ready"
    assert any("历史灾害画像" in gap for gap in body["gaps"])
    assert any("历史降水" in gap for gap in body["gaps"])
    assert "历史灾害画像" not in [source["name"] for source in body["sources"]]


async def test_brief_rejects_unknown_and_malformed_region(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/overview/regions/999999/brief")).status_code == 404
    assert (await client.get("/api/v1/overview/regions/54/brief")).status_code == 422
    assert (await client.get("/api/v1/overview/regions/5401Z1/brief")).status_code == 404


async def test_profile_store_failure_keeps_other_sections(
    client: httpx.AsyncClient, container: PlatformContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("store down")

    monkeypatch.setattr(container.store, "get_site_profile", broken)
    response = await client.get("/api/v1/overview/regions/540402/brief")
    assert response.status_code == 200
    body = response.json()
    assert body["history"]["status"] == "unavailable" and "暂不可读" in body["history"]["reason"]
    assert body["terrain"]["status"] == "ready" and body["precip"]["status"] == "ready"
    assert any("历史灾害画像暂不可读" in gap for gap in body["gaps"])
