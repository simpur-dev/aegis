"""真实网络验收：在线降水接口（默认跳过，避免 CI 依赖外网）。

运行方式：
    AEGIS_LIVE_PRECIP_TEST=1 pytest tests/integration/test_live_precipitation_network.py -q -s
"""

from __future__ import annotations

import os

import pytest

from aegis.agents.hazards.data_agent.tools.live_precipitation import probe_live_precipitation

pytestmark = pytest.mark.skipif(
    os.environ.get("AEGIS_LIVE_PRECIP_TEST") != "1",
    reason="设置 AEGIS_LIVE_PRECIP_TEST=1 才运行真实 Open-Meteo 请求",
)


def test_bomi_recent_rainfall_is_real(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")
    result = probe_live_precipitation("西藏自治区林芝市波密县", window_hours=72)
    assert result["available"] is True, result.get("reason")
    metrics = result["precipitation"]
    assert metrics["point"]["adcode"] == "540424"
    assert metrics["unit"] == "mm"
    assert metrics["data_kind"] == "recent_model_past"
    assert metrics["is_observation"] is False
    assert metrics["is_forecast"] is False
    assert 0.0 <= metrics["coverage_ratio"] <= 1.0
    assert metrics["sum_72h_mm"] is not None
    assert metrics["sum_24h_mm"] is not None
    assert metrics["latest_observation_time"]
    assert "open-meteo.com" in metrics["source_url"]


def test_dinggye_name_matches_correct_county(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")
    result = probe_live_precipitation("西藏自治区日喀则市定结县", window_hours=72)
    assert result["available"] is True, result.get("reason")
    assert result["precipitation"]["point"]["adcode"] == "540231"
