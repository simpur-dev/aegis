"""区域近期逐小时降水：在线取数 + 指标计算（Data Agent 环境探测的真实降雨支路）。

为什么需要它：本地 `openmeteo_hourly.csv` 是**手工跑脚本抓的历史快照**，会停更；
它不能回答"最近 24/72 小时下了多少雨"。本模块按研究意图的时间窗，直接向
Open-Meteo 的 forecast 接口取 `past_days` 的逐小时降水，并按真实数据计算指标：

    {sum_24h_mm, sum_72h_mm, sum_window_mm, max_hourly_mm, coverage_ratio,
     missing_periods, continuous_rain, latest_observation_time, ...}

【口径与红线】
1. `rain`（液态降水）优先；接口不返回 `rain` 时退回 `precipitation`，并在
   `variable` 字段如实标注。单位只接受 mm/cm/inch，其它单位直接报错不猜。
2. 缺失就是缺失：不补 0、不插值；`sum_*` 在覆盖不完整时带 `complete=false`。
3. 本接口的 `past_days` 是**近期回算/分析场**，不是气象站雨量计实测；也不是预报。
   返回里用 `data_kind` / `is_observation` / `is_forecast` 三者分开标注。
4. 坐标只认可追溯来源（`county_points.json`，DataV 行政区划中心点），
   并明确"行政中心点 ≠ 县域面平均"的空间代表性限制；查不到就失败，不猜坐标。
5. 供应商条款：Open-Meteo 数据 CC BY 4.0，非商业免费、商业需订阅，需注明出处。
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

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.live_precipitation")

LIVE_URL = "https://api.open-meteo.com/v1/forecast"
PROVIDER = "Open-Meteo"
LICENSE = "CC BY 4.0"
USER_AGENT = "aegis-hazard-live-precip/1.0"
#: 时间分辨率/空间分辨率按供应商文档口径记录，不自行加精度。
TEMPORAL_RESOLUTION = "1h"
SPATIAL_RESOLUTION = "1-11 km (provider-stated)"
MAX_PAST_DAYS = 92
_UNIT_FACTOR = {"mm": 1.0, "millimeter": 1.0, "millimetre": 1.0, "cm": 10.0, "inch": 25.4, "in": 25.4}


class PrecipError(Exception):
    """取数/解析失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _default_points_path() -> Path:
    configured = _env("AEGIS_PRECIP_POINTS_FILE")
    if configured:
        return Path(configured)
    cwd_path = Path("data/precip/county_points.json")
    if cwd_path.exists():
        return cwd_path
    # src/aegis/agents/hazards/data_agent/tools → backend
    return Path(__file__).resolve().parents[6] / "data" / "precip" / "county_points.json"


def load_points(path: Path | None = None) -> list[dict]:
    target = path or _default_points_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PrecipError(f"县域坐标表不存在：{target.name}") from exc
    except (OSError, ValueError) as exc:
        raise PrecipError(f"县域坐标表读取失败：{type(exc).__name__}") from exc
    points = payload.get("points") if isinstance(payload, dict) else payload
    if not isinstance(points, list):
        raise PrecipError("县域坐标表格式错误：缺少 points 列表")
    return [p for p in points if isinstance(p, dict) and p.get("latitude") is not None and p.get("longitude") is not None]


def _gazetteer_point(text: str) -> dict | None:
    """县点表之外，用离线地名录（GeoNames）补点——与研究区解析同一口径。

    只做确定性匹配（名字/别名出现在输入里），命中不到返回 None（不猜坐标）。
    """
    try:
        from aegis.agents.hazards.data_agent.tools.gazetteer import load_gazetteer

        gazetteer = load_gazetteer()
    except Exception:  # 地名录不可用不影响既有县点表
        return None
    if gazetteer is None:
        return None
    matches = gazetteer.match(text)
    if not matches:
        return None
    match = matches[0]
    entry = match.entry
    return {
        "region_input": text,
        "matched_name": entry.name,
        "matched_alias": match.alias,
        "adcode": "",
        "prefecture": "",
        "latitude": entry.latitude,
        "longitude": entry.longitude,
        "point_kind": "geonames_point",
        "level": entry.level,
        "representativeness": (
            "GeoNames 行政点/居民点坐标，与官方驻地可能相差数十公里；"
            "山区降水空间差异大，结论只代表该网格点附近。"
        ),
        "centroid": None,
        "source_name": "GeoNames（CC BY 4.0）",
        "source_url": entry.source_url,
    }


#: 表示"写到了乡镇/具体地点"的标记
_SPECIFIC_PLACE_MARKERS = ("乡", "镇", "街道", "办事处", "村", "沟")


def _wants_specific_place(text: str) -> bool:
    return any(marker in (text or "") for marker in _SPECIFIC_PLACE_MARKERS)


def resolve_point(region: str, path: Path | None = None, *, allow_gazetteer: bool = True) -> dict:
    """区域名 → 可追溯坐标点。命中不到就报错（绝不猜坐标）。

    `allow_gazetteer=False` 时只用既有 36 县点表（研究区解析用它保持"精确/近似"的口径区分）。
    """
    text = (region or "").strip()
    if not text:
        raise PrecipError("未提供区域，无法确定降水查询坐标")
    points = load_points(path)
    best: tuple[tuple[int, int], dict, str] | None = None
    for point in points:
        name = str(point.get("name") or "")
        bare = name.rstrip("县区市")
        aliases = [str(a) for a in (point.get("aliases") or []) if a]
        if name:
            aliases.append(name)
        for alias in aliases:
            if not alias or alias not in text:
                continue
            # 县名自身（含去后缀）优先于"地市别名"：'日喀则市定结县' 必须命中定结县，
            # 不能被桑珠孜区的别名'日喀则'抢走。
            direct = 1 if alias in (name, bare) else 0
            score = (direct, len(alias))
            if best is None or score > best[0]:
                best = (score, point, alias)
    if best is None and allow_gazetteer:
        # 阶段 19：县点表之外先查离线地名录（省/市/县/乡镇/居民点），仍命中不到再考虑高德
        gazetteer_point = _gazetteer_point(text)
        if gazetteer_point is not None:
            return gazetteer_point
    if best is None:
        # 补充来源：高德地理编码（默认关闭，需 AEGIS_AMAP_GEOCODE_ENABLED + AEGIS_AMAP_KEY）。
        # 坐标表只覆盖西藏 3 地市 36 县，超出后整条环境链都取不到数；高德提供可追溯的补充。
        # 失败时**保留原错误**：不猜坐标，也不因为高德不可用而放松"查不到就报错"。
        from aegis.agents.hazards.data_agent.tools import amap_geocode

        if amap_geocode.is_enabled():
            try:
                resolved = amap_geocode.geocode_region(text)
                resolved.setdefault("centroid", None)
                return resolved
            except Exception as exc:
                log.warning("[ResolvePoint] 高德地理编码失败: %s", exc)
                raise PrecipError(
                    f"该区域『{text}』没有可追溯的坐标点（坐标表共 {len(points)} 个县域）；"
                    f"高德地理编码补充来源也失败：{exc}"
                ) from exc
        raise PrecipError(f"该区域『{text}』没有可追溯的坐标点（坐标表共 {len(points)} 个县域）")
    if best is not None and allow_gazetteer and _wants_specific_place(text):
        # 输入写到了乡镇/具体地点时，优先用地名录里**那一级**的点——
        # 否则"波密县易贡乡"会被县点表的"波密"抢走，地形/降水全落在县城（实测如此）。
        gazetteer_point = _gazetteer_point(text)
        if gazetteer_point is not None and str(gazetteer_point.get("level") or "") in {"township", "place"}:
            return gazetteer_point
    point = best[1]
    latitude = float(point["latitude"])
    longitude = float(point["longitude"])
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise PrecipError(f"坐标表的坐标越界：{latitude},{longitude}")
    adcode = str(point.get("adcode") or "")
    source_url = str(point.get("source_url") or "")
    if not source_url and len(adcode) >= 4:
        source_url = f"https://geo.datav.aliyun.com/areas_v3/bound/{adcode[:4]}00_full.json"
    return {
        "region_input": text,
        "matched_name": str(point.get("name") or ""),
        "matched_alias": best[2],
        "adcode": adcode,
        "prefecture": str(point.get("prefecture") or ""),
        "latitude": latitude,
        "longitude": longitude,
        "point_kind": str(point.get("point_kind") or "administrative_center"),
        # 坐标表自带的行政层级（district=县/区），供研究区半径选择使用
        "level": str(point.get("level") or ""),
        "representativeness": (
            "行政中心点（县城/驻地）坐标，不是县域面积中心或面平均；"
            "山区降水空间差异大，结论只代表该网格点附近。"
        ),
        "centroid": point.get("centroid"),
        "source_name": "DataV GeoAtlas 行政区划边界（阿里云）",
        "source_url": source_url,
    }


def build_url(latitude: float, longitude: float, past_days: int) -> str:
    query = urllib.parse.urlencode(
        {
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "hourly": "rain,precipitation",
            "past_days": max(1, min(int(past_days), MAX_PAST_DAYS)),
            "forecast_days": 1,
            "timezone": "UTC",
        }
    )
    return f"{_env('AEGIS_PRECIP_LIVE_URL', LIVE_URL)}?{query}"


def fetch_payload(url: str, timeout: float) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raise PrecipError(f"Open-Meteo HTTP {exc.code}：{exc.reason}") from exc
    except TimeoutError as exc:
        raise PrecipError(f"Open-Meteo 请求超时（>{timeout:.0f}s）") from exc
    except urllib.error.URLError as exc:
        raise PrecipError(f"Open-Meteo 网络错误：{exc.reason}") from exc
    except OSError as exc:
        raise PrecipError(f"Open-Meteo 请求失败：{type(exc).__name__}") from exc
    if status != 200:
        raise PrecipError(f"Open-Meteo HTTP {status}")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise PrecipError("Open-Meteo 返回不是合法 JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("hourly"), dict):
        raise PrecipError("Open-Meteo 响应缺少 hourly 数据")
    return payload


def _parse_time(raw: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _unit_multiplier(unit: str) -> float:
    key = (unit or "").strip().lower()
    if key not in _UNIT_FACTOR:
        raise PrecipError(f"降水单位不受支持：{unit or '(空)'}（只接受 mm/cm/inch）")
    return _UNIT_FACTOR[key]


def parse_hourly(payload: dict) -> tuple[list[tuple[datetime, float | None]], dict]:
    """解析逐小时序列；单位统一到 mm，非法值计数但不猜。"""
    hourly = payload.get("hourly") or {}
    units = payload.get("hourly_units") or {}
    variable = "rain" if hourly.get("rain") is not None else "precipitation"
    unit = str(units.get(variable) or units.get("precipitation") or "")
    multiplier = _unit_multiplier(unit)
    times = hourly.get("time")
    values = hourly.get(variable)
    if not isinstance(times, list) or not isinstance(values, list):
        raise PrecipError(f"Open-Meteo 响应缺少 {variable} 时间序列")
    if len(times) != len(values):
        raise PrecipError("Open-Meteo 返回的 time 与降水值长度不一致")

    series: dict[datetime, float | None] = {}
    invalid = 0
    for raw_time, raw_value in zip(times, values, strict=True):
        moment = _parse_time(str(raw_time))
        if moment is None:
            invalid += 1
            continue
        if raw_value is None:
            series[moment] = None
            continue
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            invalid += 1
            continue
        if not math.isfinite(value) or value < 0:
            invalid += 1
            continue
        series[moment] = value * multiplier
    if not series:
        raise PrecipError("Open-Meteo 响应中没有可解析的降水时段")
    ordered = sorted(series.items())
    return ordered, {
        "variable": variable,
        "unit_in_response": unit,
        "unit": "mm",
        "invalid_value_count": invalid,
    }


def _floor_hour(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _window_values(values: dict[datetime, float | None], end: datetime, hours: int) -> dict[datetime, float | None]:
    start = end - timedelta(hours=hours - 1)
    return {start + timedelta(hours=i): values.get(start + timedelta(hours=i)) for i in range(hours)}


def _sum_block(values: dict[datetime, float | None], hours: int, end: datetime) -> dict:
    window = _window_values(values, end, hours)
    valid = [v for v in window.values() if v is not None]
    return {
        f"sum_{hours}h_mm": round(math.fsum(valid), 2) if valid else None,
        f"coverage_{hours}h": round(len(valid) / hours, 3),
        f"complete_{hours}h": len(valid) == hours,
    }


def _missing_periods(expected: list[datetime], values: dict[datetime, float | None]) -> list[dict]:
    runs: list[list[datetime]] = []
    current: list[datetime] = []
    for moment in expected:
        if moment in values and values[moment] is not None:
            if current:
                runs.append(current)
                current = []
            continue
        current.append(moment)
    if current:
        runs.append(current)
    periods = []
    for run in runs:
        reasons = {"null_value" if moment in values else "no_record" for moment in run}
        periods.append(
            {
                "start": run[0].isoformat(),
                "end": run[-1].isoformat(),
                "hours": len(run),
                "reason": reasons.pop() if len(reasons) == 1 else "mixed",
            }
        )
    return periods


def _continuous_rain(expected: list[datetime], values: dict[datetime, float | None]) -> dict | None:
    best: dict | None = None
    run_start: datetime | None = None
    run_sum = 0.0
    run_hours = 0
    for moment in expected:
        value = values.get(moment)
        if value is not None and value > 0:
            if run_start is None:
                run_start = moment
            run_sum += value
            run_hours += 1
            continue
        if run_start is not None:
            if best is None or run_hours > best["hours"]:
                best = {
                    "start": run_start.isoformat(),
                    "end": (run_start + timedelta(hours=run_hours - 1)).isoformat(),
                    "hours": run_hours,
                    "sum_mm": round(run_sum, 2),
                }
            run_start, run_sum, run_hours = None, 0.0, 0
    if run_start is not None and (best is None or run_hours > best["hours"]):
        best = {
            "start": run_start.isoformat(),
            "end": (run_start + timedelta(hours=run_hours - 1)).isoformat(),
            "hours": run_hours,
            "sum_mm": round(run_sum, 2),
        }
    return best


def summarize(series: list[tuple[datetime, float | None]], now: datetime, window_hours: int) -> dict:
    """按 [now-(N-1)h, now] 的整点窗口计算指标；缺失不补 0。"""
    end = _floor_hour(now)
    hours = max(1, int(window_hours))
    # 只保留已发生的时段；未来小时（接口会带今天剩余小时）从指标中剔除。
    observed = [(moment, value) for moment, value in series if _floor_hour(moment) <= end]
    future_hours = sum(1 for moment, _ in series if _floor_hour(moment) > end)
    values = {_floor_hour(moment): value for moment, value in observed}
    expected = [end - timedelta(hours=hours - 1 - i) for i in range(hours)]
    valid = {moment: values[moment] for moment in expected if values.get(moment) is not None}
    missing = [moment for moment in expected if moment not in valid]
    absent = [moment for moment in missing if moment not in values]
    nulls = [moment for moment in missing if moment in values]
    latest = max((moment for moment, value in observed if value is not None), default=None)
    lag_hours = round((end - latest).total_seconds() / 3600, 1) if latest else None
    max_pair = max(((value, moment) for moment, value in valid.items()), default=None)
    hourly = []
    for moment in expected:
        value = values.get(moment)
        status = "ok" if value is not None else ("null_value" if moment in values else "no_record")
        hourly.append({"time": moment.isoformat(), "mm": None if value is None else round(value, 2), "status": status})

    result = {
        "window_hours": hours,
        "observation_start": min(valid).isoformat() if valid else None,
        "observation_end": max(valid).isoformat() if valid else None,
        "latest_observation_time": latest.isoformat() if latest else None,
        "latest_lag_hours": lag_hours,
        "coverage_ratio": round(len(valid) / hours, 3),
        "complete": len(valid) == hours,
        "missing_hours": len(missing),
        "missing_no_record_hours": len(absent),
        "missing_null_hours": len(nulls),
        "missing_periods": _missing_periods(expected, values),
        "sum_window_mm": round(math.fsum(valid.values()), 2) if valid else None,
        "max_hourly_mm": round(max_pair[0], 2) if max_pair else None,
        "max_hourly_time": max_pair[1].isoformat() if max_pair else None,
        "rain_hours": sum(1 for value in valid.values() if value > 0),
        "dry_hours": sum(1 for value in valid.values() if value == 0),
        "continuous_rain": _continuous_rain(expected, values),
        "forecast_hours_excluded": future_hours,
        "hourly": hourly,
    }
    result.update(_sum_block(values, 24, end))
    result.update(_sum_block(values, 72, end))
    return result


def probe_live_precipitation(
    region: str,
    window_hours: int = 72,
    *,
    now: datetime | None = None,
    fetcher=fetch_payload,
    points_path: Path | None = None,
) -> dict:
    """取指定区域近期逐小时降水，返回可溯源结果或明确的失败原因。"""
    if _env("AEGIS_PRECIP_LIVE_ENABLED", "1").lower() in ("0", "false", "off", "no"):
        return {"name": "precip_hourly_live", "available": False, "reason": "未启用在线降水取数（AEGIS_PRECIP_LIVE_ENABLED=0）"}

    hours = max(1, int(window_hours or 72))
    try:
        point = resolve_point(region, points_path)
    except PrecipError as exc:
        return {"name": "precip_hourly_live", "available": False, "reason": str(exc)}

    past_days = min(MAX_PAST_DAYS, max(4, math.ceil(hours / 24) + 2))
    url = build_url(point["latitude"], point["longitude"], past_days)
    timeout = _env_float("AEGIS_PRECIP_LIVE_TIMEOUT", 8.0)
    fetched_at = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        payload = fetcher(url, timeout)
        series, meta = parse_hourly(payload)
    except PrecipError as exc:
        log.warning("[LivePrecip] %s 取数失败: %s", region, exc)
        return {
            "name": "precip_hourly_live",
            "available": False,
            "reason": str(exc),
            "source": "open-meteo.forecast.recent_past",
            "source_url": url,
            "point": point,
            "fetched_at": fetched_at.isoformat(),
        }
    except Exception as exc:  # 防御：任何未预期异常都转成"不可用 + 原因"，不编数
        log.warning("[LivePrecip] %s 未预期异常: %s", region, exc)
        return {
            "name": "precip_hourly_live",
            "available": False,
            "reason": f"取数异常：{type(exc).__name__}",
            "source": "open-meteo.forecast.recent_past",
            "source_url": url,
            "point": point,
            "fetched_at": fetched_at.isoformat(),
        }

    metrics = summarize(series, fetched_at, hours)
    max_lag = _env_float("AEGIS_PRECIP_LIVE_MAX_LAG_HOURS", 6.0)
    lag = metrics.get("latest_lag_hours")
    stale = lag is None or lag > max_lag
    metrics.update(
        {
            "provider": PROVIDER,
            "source_name": "Open-Meteo forecast API（past_days 近期回算）",
            "source_url": url,
            "license": LICENSE,
            "fetched_at": fetched_at.isoformat(),
            "data_kind": "recent_model_past",
            "is_observation": False,
            "is_forecast": False,
            "is_mock": False,
            "temporal_resolution": TEMPORAL_RESOLUTION,
            "spatial_resolution": SPATIAL_RESOLUTION,
            "point": point,
            "stale": stale,
            "stale_threshold_hours": max_lag,
            **meta,
        }
    )
    if stale:
        reason = (
            f"源最新观测 {metrics.get('latest_observation_time')} 滞后 {lag}h > {max_lag}h"
            if lag is not None
            else "响应中没有已发生的降水值"
        )
    else:
        reason = ""
    result = {
        "name": "precip_hourly_live",
        "available": bool(metrics.get("observation_end")) and not stale,
        "reason": reason,
        "source": "open-meteo.forecast.recent_past",
        "source_url": url,
        "provider": PROVIDER,
        "is_mock": False,
        "is_observation": False,
        "is_forecast": False,
        "data_kind": "recent_model_past",
        "fetched_at": fetched_at.isoformat(),
        "point": point,
        "precipitation": metrics,
    }
    if result["available"]:
        result["factor"] = "rainfall_mm_h"
        result["value"] = metrics.get("max_hourly_mm")
    return result


__all__ = [
    "PrecipError",
    "build_url",
    "fetch_payload",
    "load_points",
    "parse_hourly",
    "probe_live_precipitation",
    "resolve_point",
    "summarize",
]
