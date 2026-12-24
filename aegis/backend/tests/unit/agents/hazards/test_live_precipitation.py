"""在线逐小时降水取数与指标计算测试（不发真实网络请求）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aegis.agents.hazards.data_agent.tools import live_precipitation as lp
from aegis.agents.hazards.data_agent.tools.environment_probe import probe_current_environment

NOW = datetime(2026, 12, 13, 2, 0, tzinfo=UTC)


def _series(hours: int = 96, value: float = 0.0, end: datetime = NOW) -> list[tuple[datetime, float | None]]:
    return [(end - timedelta(hours=hours - 1 - i), value) for i in range(hours)]


def _payload(series: list[tuple[datetime, float | None]], *, variable: str = "rain", unit: str = "mm") -> dict:
    return {
        "hourly_units": {"time": "iso8601", variable: unit},
        "hourly": {
            "time": [moment.strftime("%Y-%m-%dT%H:%M") for moment, _ in series],
            variable: [value for _, value in series],
        },
    }


class TestResolvePoint:
    def test_resolves_full_admin_name(self) -> None:
        point = lp.resolve_point("西藏自治区林芝市波密县")
        assert point["adcode"] == "540424"
        assert point["matched_name"] == "波密县"
        assert abs(point["latitude"] - 29.858771) < 1e-6
        assert abs(point["longitude"] - 95.768151) < 1e-6
        assert point["point_kind"] == "administrative_center"
        assert "面平均" in point["representativeness"]

    def test_resolves_alias(self) -> None:
        point = lp.resolve_point("定结")
        assert point["adcode"] == "540231"

    def test_county_name_beats_prefecture_alias(self) -> None:
        point = lp.resolve_point("西藏自治区日喀则市定结县")
        assert point["adcode"] == "540231"
        assert point["matched_name"] == "定结县"
        assert point["source_url"].endswith("540200_full.json")

        point = lp.resolve_point("西藏自治区林芝市波密县")
        assert point["adcode"] == "540424"

    def test_unknown_region_raises(self) -> None:
        with pytest.raises(lp.PrecipError, match="没有可追溯的坐标点"):
            lp.resolve_point("火星基地")


class TestParseHourly:
    def test_prefers_rain_and_converts_cm(self) -> None:
        series = _series(3, 1.0)
        payload = _payload(series, variable="rain", unit="cm")
        parsed, meta = lp.parse_hourly(payload)
        assert meta["variable"] == "rain"
        assert meta["unit"] == "mm"
        assert [value for _, value in parsed] == [10.0, 10.0, 10.0]

    def test_null_and_invalid_are_counted_not_zero_filled(self) -> None:
        payload = {
            "hourly_units": {"rain": "mm"},
            "hourly": {
                "time": ["2026-12-13T00:00", "2026-12-13T01:00", "2026-12-13T02:00", "bad-time"],
                "rain": [0.0, None, "NaN", 1.0],
            },
        }
        parsed, meta = lp.parse_hourly(payload)
        assert meta["invalid_value_count"] == 2
        assert dict(parsed)[datetime(2026, 12, 13, 1, 0, tzinfo=UTC)] is None
        assert len(parsed) == 2

    def test_unknown_unit_raises(self) -> None:
        with pytest.raises(lp.PrecipError, match="单位不受支持"):
            lp.parse_hourly({"hourly_units": {"rain": "furlong"}, "hourly": {"time": ["2026-12-13T00:00"], "rain": [1.0]}})


class TestSummarize:
    def test_sums_and_max(self) -> None:
        series = _series(96, 0.0)
        series[-1] = (NOW, 5.0)
        for i in range(1, 24):
            series[-1 - i] = (series[-1 - i][0], 1.0)
        metrics = lp.summarize(series, NOW, 72)
        assert metrics["sum_24h_mm"] == 28.0
        assert metrics["sum_window_mm"] == 28.0
        assert metrics["max_hourly_mm"] == 5.0
        assert metrics["max_hourly_time"] == NOW.isoformat()
        assert metrics["complete_24h"] is True
        assert metrics["coverage_ratio"] == 1.0

    def test_missing_hours_are_not_filled(self) -> None:
        series = _series(96, 1.0)
        drop = {NOW - timedelta(hours=4), NOW - timedelta(hours=3)}
        series = [(moment, value) for moment, value in series if moment not in drop]
        series = [(moment, None if moment == NOW - timedelta(hours=10) else value) for moment, value in series]
        metrics = lp.summarize(series, NOW, 72)
        assert metrics["missing_hours"] == 3
        assert metrics["missing_no_record_hours"] == 2
        assert metrics["missing_null_hours"] == 1
        assert metrics["coverage_ratio"] == round(69 / 72, 3)
        assert metrics["complete"] is False
        assert metrics["sum_window_mm"] == 69.0
        reasons = {p["reason"] for p in metrics["missing_periods"]}
        assert reasons == {"no_record", "null_value"}
        assert any(p["hours"] == 2 for p in metrics["missing_periods"])

    def test_no_rain_is_zero_but_missing_is_none(self) -> None:
        series = [(moment, None) for moment, _ in _series(24, 0.0)]
        metrics = lp.summarize(series, NOW, 24)
        assert metrics["sum_24h_mm"] is None
        assert metrics["rain_hours"] == 0
        assert metrics["complete_24h"] is False

        dry = _series(24, 0.0)
        dry_metrics = lp.summarize(dry, NOW, 24)
        assert dry_metrics["sum_24h_mm"] == 0.0
        assert dry_metrics["dry_hours"] == 24
        assert dry_metrics["complete_24h"] is True

    def test_continuous_rain_run(self) -> None:
        series = _series(48, 0.0)
        start = NOW - timedelta(hours=3)
        for i in range(4):
            series[-(1 + i)] = (NOW - timedelta(hours=i), 0.5)
        metrics = lp.summarize(series, NOW, 24)
        run = metrics["continuous_rain"]
        assert run is not None
        assert run["hours"] == 4
        assert run["start"] == start.isoformat()
        assert run["sum_mm"] == 2.0

    def test_future_hours_are_excluded(self) -> None:
        series = _series(96, 0.0) + [(NOW + timedelta(hours=1), 9.0), (NOW + timedelta(hours=2), 9.0)]
        metrics = lp.summarize(series, NOW, 24)
        assert metrics["forecast_hours_excluded"] == 2
        assert metrics["sum_24h_mm"] == 0.0
        assert metrics["max_hourly_mm"] == 0.0


class TestProbe:
    def test_disabled_returns_reason(self, monkeypatch) -> None:
        monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "0")
        result = lp.probe_live_precipitation("波密", 72, now=NOW)
        assert result["available"] is False
        assert "未启用" in result["reason"]

    def test_success_carries_provenance_and_metrics(self, monkeypatch) -> None:
        monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")
        series = _series(96, 0.0)
        series[-1] = (NOW, 4.0)
        payload = _payload(series)
        result = lp.probe_live_precipitation(
            "波密", 72, now=NOW, fetcher=lambda url, timeout: payload
        )
        assert result["available"] is True
        assert result["value"] == 4.0
        assert result["is_mock"] is False
        assert result["is_observation"] is False
        assert result["is_forecast"] is False
        assert result["data_kind"] == "recent_model_past"
        metrics = result["precipitation"]
        assert metrics["sum_24h_mm"] == 4.0
        assert metrics["sum_72h_mm"] == 4.0
        assert metrics["provider"] == "Open-Meteo"
        assert "open-meteo.com" in metrics["source_url"]
        assert metrics["point"]["adcode"] == "540424"
        assert metrics["spatial_resolution"]

    def test_stale_source_is_not_available(self, monkeypatch) -> None:
        monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")
        payload = _payload(_series(96, 0.0, end=NOW - timedelta(hours=30)))
        result = lp.probe_live_precipitation(
            "波密", 72, now=NOW, fetcher=lambda url, timeout: payload
        )
        assert result["available"] is False
        assert result["precipitation"]["stale"] is True
        assert "滞后" in result["reason"]

    def test_fetch_failure_is_reported(self, monkeypatch) -> None:
        monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")

        def boom(url: str, timeout: float) -> dict:
            raise lp.PrecipError("Open-Meteo 请求超时（>8s）")

        result = lp.probe_live_precipitation("波密", 72, now=NOW, fetcher=boom)
        assert result["available"] is False
        assert "超时" in result["reason"]
        assert result["source_url"].startswith("https://api.open-meteo.com")

    def test_unknown_region_never_queries(self, monkeypatch) -> None:
        monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "1")
        called = []
        result = lp.probe_live_precipitation(
            "火星基地", 72, now=NOW, fetcher=lambda url, timeout: called.append(url) or {}
        )
        assert result["available"] is False
        assert called == []

    def test_environment_probe_uses_live_result(self, monkeypatch) -> None:
        monkeypatch.setattr(
            lp,
            "probe_live_precipitation",
            lambda region, window_hours=72, **kwargs: {
                "name": "precip_hourly_live",
                "available": True,
                "factor": "rainfall_mm_h",
                "value": 2.5,
                "source": "open-meteo.forecast.recent_past",
                "precipitation": {"sum_24h_mm": 3.0, "sum_72h_mm": 9.0, "coverage_ratio": 1.0},
            },
        )
        result = probe_current_environment("波密", window_hours=72)
        assert result["factors"]["rainfall_mm_h"] == 2.5
        assert result["precipitation"]["sum_24h_mm"] == 3.0
        assert not any(u["name"] == "precip_hourly_live" for u in result["unavailable"])
