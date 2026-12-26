"""真实空间识别验收（默认跳过）。

运行方式：
    AEGIS_ZONES_NETWORK_TEST=1 pytest tests/integration/test_zones_network.py -q -s
"""

from __future__ import annotations

import os

import pytest

from aegis.agents.hazards.data_agent.tools.danger_zones import identify_danger_zones
from aegis.agents.hazards.data_agent.tools.real_data_source import load_real_events

pytestmark = pytest.mark.skipif(
    os.environ.get("AEGIS_ZONES_NETWORK_TEST") != "1",
    reason="设置 AEGIS_ZONES_NETWORK_TEST=1 才运行真实 DEM + 历史事件的区域识别",
)

REGION = "西藏自治区林芝市波密县"


@pytest.fixture(autouse=True)
def _enable_terrain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_TERRAIN_ENABLED", "1")


def _events(hazard: str) -> list[dict]:
    return load_real_events(hazard, {"region": "波密"})["events"]


def test_bomi_five_hazards_are_distinct_and_traceable() -> None:
    debris = identify_danger_zones("debris_flow", REGION, _events("debris_flow"), None, None, radius=8)
    landslide = identify_danger_zones("landslide", REGION, _events("landslide"), None, None, radius=8)
    rockfall = identify_danger_zones("rockfall", REGION, _events("rockfall"), None, None, radius=8)
    avalanche = identify_danger_zones("avalanche", REGION, _events("avalanche"), None, None, radius=8)
    lake = identify_danger_zones("lake_outburst", REGION, _events("lake_outburst"), None, None, radius=8)

    assert debris["available"] is True
    assert {"dem_channel_gradient", "dem_basin_outlet"} <= {z["identification_method"] for z in debris["zones"]}
    assert "historical" in {z["category"] for z in debris["zones"]}
    historical = [z for z in debris["zones"] if z["category"] == "historical"]
    assert historical and all(z["historical_event_ids"] for z in historical)
    assert any(s["name"] == "NASA SRTM" for z in debris["zones"] for s in z["evidence_sources"])

    assert landslide["available"] is True
    assert "slope_curvature_screening" in {z["identification_method"] for z in landslide["zones"]}

    assert rockfall["available"] is True
    assert "steep_slope_component" in {z["identification_method"] for z in rockfall["zones"]}
    assert not any(z["identification_method"].startswith("dem_channel") for z in rockfall["zones"])

    assert avalanche["available"] is True
    assert "high_altitude_steep_slope" in {z["identification_method"] for z in avalanche["zones"]}
    assert all(z["spatial_evidence"].get("subtype") == "undetermined" for z in avalanche["zones"])

    # 波密没有历史溃决点、也没有冰湖矢量：必须返回不可用，不能造湖
    assert lake["available"] is False
    assert lake["zones"] == []
    assert any(u["feature"] == "lake_polygon" for u in lake["unavailable"])

    for result in (debris, landslide, rockfall, avalanche):
        for zone in result["zones"]:
            assert zone["geometry"]["crs"] == "EPSG:4326"
            assert zone["is_mock"] is False
            assert zone["exposure_evidence"]["available"] is False
