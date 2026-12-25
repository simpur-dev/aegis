"""阶段 3 回归：数据源扩充（在线气象 + 高德地理编码）。

【离线保证】所有用例都注入 fetcher / monkeypatch，不发真实网络请求、不使用任何 key。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from aegis.agents.hazards.data_agent.tools import amap_geocode as amap
from aegis.agents.hazards.data_agent.tools import live_precipitation as lp
from aegis.agents.hazards.data_agent.tools import live_weather as lw

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
REGION = "西藏自治区林芝市波密县"


def _payload(
    hours: int = 48,
    *,
    end: datetime = NOW,
    temp: float = -10.0,
    snowfall: float = 0.5,
    depth_m: float = 0.32,
    wind: float = 1.5,
    freezing: float = 3400.0,
    units: dict | None = None,
    null_hours: int = 0,
    null_tail_hours: int = 0,
    future_hours: int = 0,
) -> dict:
    times = [end - timedelta(hours=hours - 1 - i) for i in range(hours)]
    values = {
        "temperature_2m": [temp] * hours,
        "snowfall": [snowfall] * hours,
        "snow_depth": [depth_m] * hours,
        "wind_speed_10m": [wind] * hours,
        "freezing_level_height": [freezing] * hours,
    }
    for index in range(null_hours):
        for key in values:
            values[key][index] = None
    for index in range(null_tail_hours):
        for key in values:
            values[key][hours - 1 - index] = None
    if future_hours:
        for i in range(1, future_hours + 1):
            times.append(end + timedelta(hours=i))
            for key in values:
                values[key].append(99.0)
    return {
        "hourly_units": units
        or {
            "time": "iso8601",
            "temperature_2m": "°C",
            "snowfall": "cm",
            "snow_depth": "m",
            "wind_speed_10m": "km/h",
            "freezing_level_height": "m",
        },
        "hourly": {"time": [moment.strftime("%Y-%m-%dT%H:%M") for moment in times], **values},
    }


def _fetcher(payload: dict):
    def fetcher(url: str, timeout: float) -> dict:
        return payload

    return fetcher


@pytest.fixture
def weather_enabled(monkeypatch):
    """conftest 默认关闭在线天气（保证单测不联网）；需要走取数逻辑的用例显式打开。"""
    monkeypatch.setenv("AEGIS_WEATHER_LIVE_ENABLED", "1")


# ============================================================
# 气象取数与指标
# ============================================================


def test_因子单位换算与诚实标注(weather_enabled):
    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=_fetcher(_payload()))

    assert result["available"] is True, result["reason"]
    # snow_depth 接口以 m 返回 → 换算成 cm
    assert result["factors"]["snow_depth_cm"] == pytest.approx(32.0)
    assert result["factors"]["air_temp_c"] == pytest.approx(-10.0)
    # 24h 新雪 = snowfall 累加（cm）
    assert result["factors"]["new_snow_24h_cm"] == pytest.approx(12.0)
    # 模型回算，不是实测、不是预报
    assert result["is_observation"] is False
    assert result["is_forecast"] is False
    assert result["data_kind"] == "recent_model_past"
    assert result["is_mock"] is False
    # 风速/零度层只进 weather 指标块，不进 factors
    assert result["weather"]["wind_speed_kmh"] == pytest.approx(1.5)
    assert result["weather"]["freezing_level_height_m"] == pytest.approx(3400.0)


def test_只暴露注册表已声明字段(weather_enabled):
    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=_fetcher(_payload()))

    assert set(result["factors"]) <= set(lw.FACTOR_FIELDS)


def test_单位不支持直接失败不猜(weather_enabled):
    payload = _payload(units={"time": "iso8601", "temperature_2m": "°F"})
    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=_fetcher(payload))

    assert result["available"] is False
    assert "单位不受支持" in result["reason"]


def test_缺失不补零且覆盖度如实(weather_enabled):
    payload = _payload(hours=48, null_hours=6)
    result = lw.probe_live_weather(REGION, window_hours=48, now=NOW, fetcher=_fetcher(payload))

    stats = result["weather"]["per_variable"]["snowfall"]
    assert stats["missing_hours"] == 6, "缺失小时必须如实计数"
    assert stats["complete"] is False
    assert stats["coverage_ratio"] < 1.0
    # 缺失落在窗口头部（不在最后 24h 内）→ 24h 新雪仍是完整的 24×0.5
    assert result["weather"]["new_snow_24h_complete"] is True
    assert result["weather"]["new_snow_24h_cm"] == pytest.approx(12.0)


def test_缺失落在最后24小时时新雪标不完整(weather_enabled):
    payload = _payload(hours=48, null_tail_hours=6)
    result = lw.probe_live_weather(REGION, window_hours=48, now=NOW, fetcher=_fetcher(payload))

    assert result["weather"]["new_snow_24h_complete"] is False
    assert result["weather"]["new_snow_24h_missing_hours"] == 6
    # 只累加真实存在的 18 个小时，不补零
    assert result["weather"]["new_snow_24h_cm"] == pytest.approx(9.0)


def test_未来小时被排除(weather_enabled):
    payload = _payload(hours=24, future_hours=6)
    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=_fetcher(payload))

    assert result["weather"]["forecast_hours_excluded"] > 0
    # 未来小时的 99.0 不得混进 24h 新雪
    assert result["factors"]["new_snow_24h_cm"] == pytest.approx(12.0)


def test_停更判不可用(weather_enabled):
    stale_end = NOW - timedelta(hours=48)
    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=_fetcher(_payload(end=stale_end)))

    assert result["available"] is False
    assert result["stale"] is True
    assert "滞后" in result["reason"]


def test_开关关闭时不取数(monkeypatch):
    monkeypatch.setenv("AEGIS_WEATHER_LIVE_ENABLED", "0")

    def boom(url: str, timeout: float) -> dict:
        raise AssertionError("开关关闭时不得发起请求")

    result = lw.probe_live_weather(REGION, window_hours=24, now=NOW, fetcher=boom)

    assert result["available"] is False
    assert "未启用" in result["reason"]


def test_环境探测合并气象因子(monkeypatch):
    from aegis.agents.hazards.data_agent.tools import environment_probe as ep

    def fake_probe(region: str, window_hours: int = 72, **kwargs) -> dict:
        return {
            "name": "weather_live",
            "available": True,
            "factors": {"air_temp_c": -8.5, "snow_depth_cm": 30.0},
            "weather": {"window_hours": window_hours, "new_snow_24h_cm": 4.0},
            "is_observation": False,
            "is_forecast": False,
            "data_kind": "recent_model_past",
            "is_mock": False,
        }

    monkeypatch.setattr(lw, "probe_live_weather", fake_probe)
    environment = ep.probe_current_environment(REGION, window_hours=24)

    assert environment["factors"].get("air_temp_c") == -8.5
    assert environment["weather"]["new_snow_24h_cm"] == 4.0
    assert any(source.get("name") == "weather_live" for source in environment["sources"])


def test_气象探测失败如实进不可用(monkeypatch):
    from aegis.agents.hazards.data_agent.tools import environment_probe as ep

    def boom(*args, **kwargs):
        raise RuntimeError("模拟气象服务故障")

    monkeypatch.setattr(lw, "probe_live_weather", boom)
    environment = ep.probe_current_environment(REGION, window_hours=24)

    assert any(item.get("name") == "weather_live" for item in environment["unavailable"])


# ============================================================
# 高德地理编码
# ============================================================


def test_未配置key则失败(monkeypatch):
    monkeypatch.delenv("AEGIS_AMAP_KEY", raising=False)
    with pytest.raises(amap.AmapError, match="AEGIS_AMAP_KEY"):
        amap.geocode_region("汶川县")


def test_成功解析并换算为WGS84(monkeypatch):
    monkeypatch.setenv("AEGIS_AMAP_KEY", "test-key-not-real")

    payload = {
        "status": "1",
        "count": "1",
        "geocodes": [
            {
                "formatted_address": "北京市朝阳区",
                "province": "北京市",
                "city": "北京市",
                "district": "朝阳区",
                "adcode": "110105",
                "level": "区县",
                "location": "116.480664,39.921949",  # GCJ-02
            }
        ],
    }
    point = amap.geocode_region("北京市朝阳区", fetcher=_fetcher(payload))

    assert point["adcode"] == "110105"
    assert point["converted"] is True
    # GCJ-02 原值保留，且 WGS84 结果必须与原值不同（确实做了换算）
    assert point["gcj02_longitude"] == pytest.approx(116.480664)
    assert point["longitude"] != pytest.approx(116.480664)
    assert point["source_name"] == amap.SOURCE_NAME
    assert point["point_kind"] == "administrative_center"


def test_接口失败状态不编数(monkeypatch):
    monkeypatch.setenv("AEGIS_AMAP_KEY", "test-key-not-real")
    payload = {"status": "0", "info": "INVALID_USER_KEY", "infocode": "10001"}

    with pytest.raises(amap.AmapError, match="10001"):
        amap.geocode_region("汶川县", fetcher=_fetcher(payload))


def test_未命中则失败(monkeypatch):
    monkeypatch.setenv("AEGIS_AMAP_KEY", "test-key-not-real")

    with pytest.raises(amap.AmapError, match="未命中"):
        amap.geocode_region("火星基地", fetcher=_fetcher({"status": "1", "count": "0", "geocodes": []}))


def test_gcj02往返误差很小():
    lat, lon = 30.0, 100.0
    g_lat, g_lon = amap.wgs84_to_gcj02(lat, lon)
    back_lat, back_lon = amap.gcj02_to_wgs84(g_lat, g_lon)

    assert abs(back_lat - lat) < 1e-5
    assert abs(back_lon - lon) < 1e-5


def test_范围外不做换算():
    lat, lon = 48.8566, 2.3522  # 巴黎
    assert amap.wgs84_to_gcj02(lat, lon) == (lat, lon)
    assert amap.gcj02_to_wgs84(lat, lon) == (lat, lon)


def test_默认关闭时resolve_point行为不变(monkeypatch):
    """回归护栏：高德默认关闭，未知区域仍按原口径报错。"""
    monkeypatch.delenv("AEGIS_AMAP_GEOCODE_ENABLED", raising=False)
    with pytest.raises(lp.PrecipError, match="没有可追溯的坐标点"):
        lp.resolve_point("火星基地")


def test_开启但无key时保留原错误(monkeypatch):
    monkeypatch.setenv("AEGIS_AMAP_GEOCODE_ENABLED", "1")
    monkeypatch.delenv("AEGIS_AMAP_KEY", raising=False)

    with pytest.raises(lp.PrecipError, match="高德地理编码补充来源也失败"):
        lp.resolve_point("火星基地")
