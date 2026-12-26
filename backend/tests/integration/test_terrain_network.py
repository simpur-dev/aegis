"""真实 SRTM DEM 端到端验收（默认跳过）。

运行方式：
    AEGIS_TERRAIN_NETWORK_TEST=1 pytest tests/integration/test_terrain_network.py -q -s
"""

from __future__ import annotations

import os

import pytest

from aegis.agents.hazards.data_agent.tools.terrain_features import build_terrain

pytestmark = pytest.mark.skipif(
    os.environ.get("AEGIS_TERRAIN_NETWORK_TEST") != "1",
    reason="设置 AEGIS_TERRAIN_NETWORK_TEST=1 才运行真实 SRTM 下载/处理",
)


@pytest.fixture(autouse=True)
def _enable_terrain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_TERRAIN_ENABLED", "1")


def test_bomi_debris_flow_terrain_is_real() -> None:
    result = build_terrain("西藏自治区林芝市波密县", "debris_flow", {"triggers": ["rainfall"]}, radius=6)
    assert result["available"] is True, result.get("reason")
    assert result["is_mock"] is False
    assert result["dem"]["tile"] == "N29E095"
    assert "elevation-tiles-prod" in result["source_url"]
    elevation = result["elevation_statistics"]["elevation_m"]
    assert 1000 < elevation["min"] < elevation["max"] < 9000
    assert result["terrain_features"]["slope"]["mean_deg"] > 0
    hydro = result["hydrological_features"]
    assert hydro["available"] is True
    assert hydro["basin"]["area_km2"] > 0
    assert hydro["channel"]["main_length_km"] > 0
    assert hydro["channel"]["gradient"]["m_per_km"] > 0


def test_second_hazard_reuses_cached_tile() -> None:
    first = build_terrain("西藏自治区林芝市波密县", "debris_flow", radius=4)
    second = build_terrain("西藏自治区林芝市波密县", "rockfall", radius=4)
    assert first["available"] and second["available"]
    assert second["dem"]["cache_hit"] is True
    assert second["dem"]["tile"] == first["dem"]["tile"]
    assert "cliff" in second["terrain_features"]
    assert not second["hydrological_features"]
