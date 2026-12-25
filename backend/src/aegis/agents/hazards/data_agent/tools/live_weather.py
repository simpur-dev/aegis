"""区域近期气象要素：在线取数 + 指标计算（Data Agent 环境探测的真实气象支路）。

【为什么需要它】
  `hazard_data_registry` 早就声明了 `air_temp_c` / `snow_depth_cm` / `new_snow_24h_cm`，
  `research_intent.data_needs` 也会点名要它们，但环境探测一直只取降雨——这三个字段
  永远是空的。本模块按与 `live_precipitation` 同一套口径把它们取回来。

【口径与红线】
1. 取的是 Open-Meteo forecast 接口的 `past_days` 近期回算/分析场：**不是气象站实测，
   也不是预报**。返回里用 `data_kind` / `is_observation` / `is_forecast` 三者分开标注。
2. 单位只接受白名单（°C / cm / m / km/h），其它单位直接报错不猜；
   `snow_depth` 以 m 返回时换算成 cm（×100），换算依据随字段一起给出。
3. 缺失就是缺失：不补 0、不插值；覆盖不完整时带 `complete=false`。
4. 坐标只认可追溯来源（`county_points.json`，DataV 行政区中心点），
   查不到就失败，不猜坐标；空间代表性限制随结果一起给出。
5. 只把**项目注册表已声明的三个字段**写进 `factors`；风速与零度层只放 `weather`
   指标块——不凭空造注册表字段。
6. 供应商条款：Open-Meteo 数据 CC BY 4.0，非商业免费、商业需订阅，需注明出处。
"""

from __future__ import annotations

import json
import logging
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aegis.agents.hazards.data_agent.tools.live_precipitation import (
    LICENSE,
    PROVIDER,
    SPATIAL_RESOLUTION,
    TEMPORAL_RESOLUTION,
    PrecipError,
    _floor_hour,
    resolve_point,
)

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.live_weather")

LIVE_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "aegis-hazard-live-weather/1.0"
MAX_PAST_DAYS = 92

#: 取哪些逐小时变量（接口名）。
WEATHER_VARIABLES = (
    "temperature_2m",
    "snowfall",
    "snow_depth",
    "wind_speed_10m",
    "freezing_level_height",
)

#: 变量 → 允许的单位 → 换算到"项目口径单位"的乘数。
#:   temperature_2m → °C；snowfall → cm；snow_depth → cm（接口默认 m）；
#:   wind_speed_10m → km/h；freezing_level_height → m。
_UNIT_RULES: dict[str, dict[str, float]] = {
    "temperature_2m": {"°C": 1.0, "℃": 1.0, "C": 1.0},
    "snowfall": {"cm": 1.0},
    "snow_depth": {"m": 100.0, "cm": 1.0},
    "wind_speed_10m": {"km/h": 1.0},
    "freezing_level_height": {"m": 1.0},
}

#: 写进 `environment.factors` 的字段——**只限项目注册表已声明的三个**。
FACTOR_FIELDS = ("air_temp_c", "snow_depth_cm", "new_snow_24h_cm")


class WeatherError(Exception):
    """取数/解析失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def build_url(latitude: float, longitude: float, past_days: int) -> str:
    query = urllib.parse.urlencode(
        {
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "hourly": ",".join(WEATHER_VARIABLES),
            "past_days": max(1, min(int(past_days), MAX_PAST_DAYS)),
            "forecast_days": 1,
            "timezone": "UTC",
        }
    )
    return f"{_env('AEGIS_WEATHER_LIVE_URL', LIVE_URL)}?{query}"


def fetch_payload(url: str, timeout: float) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raise WeatherError(f"Open-Meteo HTTP {exc.code}：{exc.reason}") from exc
    except TimeoutError as exc:
        raise WeatherError(f"Open-Meteo 请求超时（>{timeout:.0f}s）") from exc
    except urllib.error.URLError as exc:
        raise WeatherError(f"Open-Meteo 网络错误：{exc.reason}") from exc
    except OSError as exc:
        raise WeatherError(f"Open-Meteo 请求失败：{type(exc).__name__}") from exc
    if status != 200:
        raise WeatherError(f"Open-Meteo HTTP {status}")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise WeatherError("Open-Meteo 返回不是合法 JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("hourly"), dict):
        raise WeatherError("Open-Meteo 响应缺少 hourly 数据")
    return payload


def _parse_time(raw: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def parse_weather_hourly(payload: dict) -> tuple[dict[str, dict[datetime, float | None]], dict]:
    """解析逐小时序列；单位按白名单换算，非法值计数但不猜。"""
    hourly = payload.get("hourly") or {}
    units = payload.get("hourly_units") or {}
    times = hourly.get("time")
    if not isinstance(times, list):
        raise WeatherError("Open-Meteo 响应缺少 time 序列")

    series: dict[str, dict[datetime, float | None]] = {}
    meta: dict[str, dict] = {}
    for variable in WEATHER_VARIABLES:
        values = hourly.get(variable)
        if values is None:
            continue
        if not isinstance(values, list) or len(values) != len(times):
            raise WeatherError(f"Open-Meteo 响应中 {variable} 与 time 长度不一致")
        unit = str(units.get(variable) or "")
        rules = _UNIT_RULES.get(variable, {})
        if unit not in rules:
            raise WeatherError(f"{variable} 单位不受支持：{unit or '(空)'}（允许：{'/'.join(sorted(rules))}）")
        multiplier = rules[unit]

        parsed: dict[datetime, float | None] = {}
        invalid = 0
        for raw_time, raw_value in zip(times, values, strict=True):
            moment = _parse_time(str(raw_time))
            if moment is None:
                invalid += 1
                continue
            if raw_value is None:
                parsed[moment] = None
                continue
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                invalid += 1
                continue
            if not math.isfinite(value):
                invalid += 1
                continue
            parsed[moment] = value * multiplier
        series[variable] = parsed
        meta[variable] = {
            "unit_in_response": unit,
            "unit": {"temperature_2m": "°C", "snowfall": "cm", "snow_depth": "cm", "wind_speed_10m": "km/h", "freezing_level_height": "m"}[
                variable
            ],
            "multiplier": multiplier,
            "invalid_value_count": invalid,
        }
    if not series:
        raise WeatherError("Open-Meteo 响应中没有可解析的气象变量")
    return series, meta


def _var_stats(values: dict[datetime, float | None], expected: list[datetime], end: datetime) -> dict:
    """单个变量在窗口内的统计：缺失不补 0。"""
    observed = {moment: value for moment, value in values.items() if _floor_hour(moment) <= end}
    valid = {moment: observed[moment] for moment in expected if observed.get(moment) is not None}
    latest = max((moment for moment, value in observed.items() if value is not None), default=None)
    numeric = [value for value in valid.values() if value is not None]
    return {
        "coverage_ratio": round(len(valid) / len(expected), 3) if expected else 0.0,
        "complete": len(valid) == len(expected),
        "missing_hours": len(expected) - len(valid),
        "latest_time": latest.isoformat() if latest else None,
        "latest_value": observed.get(latest) if latest else None,
        "latest_lag_hours": round((end - latest).total_seconds() / 3600, 1) if latest else None,
        "min": round(min(numeric), 3) if numeric else None,
        "max": round(max(numeric), 3) if numeric else None,
    }


def summarize_weather(series: dict[str, dict[datetime, float | None]], now: datetime, window_hours: int) -> dict:
    """按 [now-(N-1)h, now] 的整点窗口计算指标；缺失不补 0；未来小时剔除。"""
    end = _floor_hour(now)
    hours = max(1, int(window_hours))
    expected = [end - timedelta(hours=hours - 1 - i) for i in range(hours)]
    last_24h = expected[-24:] if hours >= 24 else expected

    per_variable = {name: _var_stats(values, expected, end) for name, values in series.items()}

    # 24 小时新雪：只累加窗口内真实存在的值，覆盖不全时如实标 complete=false。
    snowfall = series.get("snowfall") or {}
    snow_24h_values = [snowfall.get(moment) for moment in last_24h]
    snow_24h_valid = [value for value in snow_24h_values if value is not None]
    new_snow_24h = round(math.fsum(snow_24h_valid), 3) if snow_24h_valid else None

    future_hours = sum(1 for values in series.values() for moment in values if _floor_hour(moment) > end)

    return {
        "window_hours": hours,
        "window_end": end.isoformat(),
        "per_variable": per_variable,
        "new_snow_24h_cm": new_snow_24h,
        "new_snow_24h_complete": len(snow_24h_valid) == len(last_24h),
        "new_snow_24h_missing_hours": len(last_24h) - len(snow_24h_valid),
        "forecast_hours_excluded": future_hours,
    }


def probe_live_weather(
    region: str,
    window_hours: int = 72,
    *,
    now: datetime | None = None,
    fetcher=fetch_payload,
    points_path: Path | None = None,
) -> dict:
    """取指定区域近期气象要素，返回可溯源结果或明确的失败原因。"""
    if _env("AEGIS_WEATHER_LIVE_ENABLED", "1").lower() in ("0", "false", "off", "no"):
        return {"name": "weather_live", "available": False, "reason": "未启用在线气象取数（AEGIS_WEATHER_LIVE_ENABLED=0）"}

    hours = max(1, int(window_hours or 72))
    try:
        point = resolve_point(region, points_path)
    except PrecipError as exc:
        return {"name": "weather_live", "available": False, "reason": str(exc)}

    past_days = min(MAX_PAST_DAYS, max(4, math.ceil(hours / 24) + 2))
    url = build_url(point["latitude"], point["longitude"], past_days)
    timeout = _env_float("AEGIS_WEATHER_LIVE_TIMEOUT", 8.0)
    fetched_at = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        payload = fetcher(url, timeout)
        series, meta = parse_weather_hourly(payload)
    except WeatherError as exc:
        log.warning("[LiveWeather] %s 取数失败: %s", region, exc)
        return {
            "name": "weather_live",
            "available": False,
            "reason": str(exc),
            "source": "open-meteo.forecast.recent_past",
            "source_url": url,
            "point": point,
            "fetched_at": fetched_at.isoformat(),
        }
    except Exception as exc:  # 防御：任何未预期异常都转成"不可用 + 原因"，不编数
        log.warning("[LiveWeather] %s 未预期异常: %s", region, exc)
        return {
            "name": "weather_live",
            "available": False,
            "reason": f"取数异常：{type(exc).__name__}",
            "source": "open-meteo.forecast.recent_past",
            "source_url": url,
            "point": point,
            "fetched_at": fetched_at.isoformat(),
        }

    metrics = summarize_weather(series, fetched_at, hours)
    max_lag = _env_float("AEGIS_WEATHER_LIVE_MAX_LAG_HOURS", 6.0)
    lags = [stats["latest_lag_hours"] for stats in metrics["per_variable"].values() if stats.get("latest_lag_hours") is not None]
    newest_lag = min(lags) if lags else None
    stale = newest_lag is None or newest_lag > max_lag

    per_variable = metrics["per_variable"]
    temperature = (per_variable.get("temperature_2m") or {}).get("latest_value")
    snow_depth = (per_variable.get("snow_depth") or {}).get("latest_value")
    wind = (per_variable.get("wind_speed_10m") or {}).get("latest_value")
    freezing = (per_variable.get("freezing_level_height") or {}).get("latest_value")

    # 只把注册表已声明的字段写进 factors；其余只进 weather 指标块。
    factors: dict[str, object] = {}
    if temperature is not None:
        factors["air_temp_c"] = round(float(temperature), 2)
    if snow_depth is not None:
        factors["snow_depth_cm"] = round(float(snow_depth), 1)
    if metrics["new_snow_24h_cm"] is not None:
        factors["new_snow_24h_cm"] = round(float(metrics["new_snow_24h_cm"]), 1)

    missing_variables = [name for name in WEATHER_VARIABLES if name not in per_variable]

    weather_block = {
        **metrics,
        "air_temp_c": round(float(temperature), 2) if temperature is not None else None,
        "snow_depth_cm": round(float(snow_depth), 1) if snow_depth is not None else None,
        "wind_speed_kmh": round(float(wind), 2) if wind is not None else None,
        "freezing_level_height_m": round(float(freezing), 1) if freezing is not None else None,
        "missing_variables": missing_variables,
        "unit_note": "snow_depth 接口以 m 返回时已换算为 cm（×100）；wind 保留 km/h；温度 °C。",
    }

    result = {
        "name": "weather_live",
        "available": bool(factors) and not stale,
        "reason": (
            f"源最新观测滞后 {newest_lag}h > {max_lag}h"
            if stale and newest_lag is not None
            else ("响应中没有已发生的气象值" if stale else "")
        ),
        "factors": factors,
        "weather": weather_block,
        "source": "open-meteo.forecast.recent_past",
        "source_url": url,
        "provider": PROVIDER,
        "license": LICENSE,
        "fetched_at": fetched_at.isoformat(),
        "point": point,
        "data_kind": "recent_model_past",
        "is_observation": False,
        "is_forecast": False,
        "is_mock": False,
        "temporal_resolution": TEMPORAL_RESOLUTION,
        "spatial_resolution": SPATIAL_RESOLUTION,
        "stale": stale,
        "stale_threshold_hours": max_lag,
        "variables_meta": meta,
    }
    return result


__all__ = [
    "FACTOR_FIELDS",
    "WEATHER_VARIABLES",
    "WeatherError",
    "build_url",
    "fetch_payload",
    "parse_weather_hourly",
    "probe_live_weather",
    "summarize_weather",
]
