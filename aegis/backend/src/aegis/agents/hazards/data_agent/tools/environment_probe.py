"""当前区域环境数据探测（"现在这个区域有什么真实环境数据"）。

职责：把平台**已经接上的真实数据源**探测一遍，回一份诚实的可用性清单：

    {available: bool, factors: {...}, sources: [...], unavailable: [...], notes: [...]}

数据来源（按顺序）：
1. **在线降水支路**（`live_precipitation`，Open-Meteo `past_days`）：**模型近期回算**，
   不是雨量计实测、也不是预报；不可用时回退本地 CSV（`AEGIS_PRECIP_HOURLY_FILE`）。
2. **在线气象支路**（`live_weather`，同一接口）：气温/新雪/雪深等，同样是模型近期回算；
   只把注册表已声明的 `air_temp_c` / `snow_depth_cm` / `new_snow_24h_cm` 写进 `factors`。
3. **站点画像**（`AEGIS_SITE_PROFILE_FILE` / 运行态库）：静态孕灾属性（坡度/汇水面积等），
   逐条带来源与勘测时间；`is_mock=True` 的演示画像**不当作真实观测**。
4. **气候背景**（CHM_PRE 派生日降水表）：只作背景，不进 `factors`。

【红线】
1. 只报"文件里/库里真有什么"，缺就列进 `unavailable` 并写明原因；**绝不补数**。
2. 演示/模拟来源（`is_mock=True`）单独标注，不进 `factors` 参与定量计算。
3. 本模块不做风险评估，只回答"环境数据够不够、有什么"。
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.environment_probe")

#: 小时降水最大允许滞后（与 `connectors/precip_hourly.MAX_LAG_HOURS` 同口径）。
_MAX_LAG_HOURS = 6

#: 区域名 → 县域区划码（仅用于把用户输入的区域对到降水站点所属县域）。
#: 只收录站点表里真实存在的县域；对不上就如实说"该区域无降水站点"。
_REGION_TO_CODES = {
    "巴宜": ("540121",),
    "林芝": ("540121",),
    "定结": ("540221",),
    "日喀则": ("540221",),
    "八宿": ("540321",),
    "昌都": ("540321",),
}

#: 县/市 → 所属地市（用于"没有本县站点时，用地市级代理站点"并如实标注）。
#: 只收录能确定归属的；用于把"波密"这类无站点的县对到"林芝"的地市站点。
_REGION_TO_CITY = {
    "波密": "林芝",
    "墨脱": "林芝",
    "察隅": "林芝",
    "朗县": "林芝",
    "米林": "林芝",
    "工布江达": "林芝",
    "定日": "日喀则",
    "吉隆": "日喀则",
    "聂拉木": "日喀则",
    "亚东": "日喀则",
    "类乌齐": "昌都",
    "丁青": "昌都",
    "芒康": "昌都",
    "左贡": "昌都",
}


def _resolve_codes(region: str) -> list[str]:
    """区域 → 站点所属县域码。县级无站点时，用所属地市站点做**代理**（调用方负责标注）。"""
    text = (region or "").strip()
    codes: list[str] = []
    for name, mapped in _REGION_TO_CODES.items():
        if name in text:
            codes.extend(code for code in mapped if code not in codes)
    if not codes:
        # 没有本县站点：按地市归属找代理站点（如"波密"→"林芝"）
        for county, city in _REGION_TO_CITY.items():
            if county in text:
                codes.extend(code for code in _REGION_TO_CODES.get(city, ()) if code not in codes)
                break
    return codes


def _parse_hour(raw: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _env_path(name: str) -> str:
    """从**进程环境变量**取路径（灾种模块不 import L4 的 `aegis.config`）。

    `.env` → 进程环境变量由平台装配层在启动时完成（`api/app.py`）。
    """
    return (os.environ.get(name) or "").strip()


def _probe_precip_hourly(region: str, window_hours: int = 0) -> dict:
    """探测小时降水腿：返回该项的可用性与读数（只取命中区域）。

    window_hours > 0 时，取"最新整点往前 window_hours 小时"窗口内的最大雨强与样本数；
    仍先做停更判定——数据源停更时窗口内数据同样不可当作当前环境。
    """
    raw_path = _env_path("AEGIS_PRECIP_HOURLY_FILE")
    if not raw_path:
        return {"name": "precip_hourly", "available": False, "reason": "未配置 AEGIS_PRECIP_HOURLY_FILE"}
    path = Path(raw_path)
    if not path.exists():
        return {"name": "precip_hourly", "available": False, "reason": f"文件不存在：{path.name}"}

    codes = _resolve_codes(region)
    rows: list[tuple[datetime, str, str, float]] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                moment = _parse_hour(row.get("datetime_utc") or "")
                if moment is None:
                    continue
                try:
                    value = float(row.get("precip_mm_h") or "")
                except ValueError:
                    continue
                rows.append((moment, str(row.get("region_code") or "").strip(), str(row.get("station_id") or "").strip(), value))
    except OSError as exc:
        return {"name": "precip_hourly", "available": False, "reason": f"读取失败：{type(exc).__name__}"}

    if not rows:
        return {"name": "precip_hourly", "available": False, "reason": "文件中没有可用行"}
    latest = max(moment for moment, *_ in rows)
    lag = datetime.now(UTC) - latest
    if lag > timedelta(hours=_MAX_LAG_HOURS):
        return {
            "name": "precip_hourly",
            "available": False,
            "reason": f"源停更：最新整点 {latest.isoformat()} 滞后 {lag.total_seconds() / 3600:.1f}h > {_MAX_LAG_HOURS}h",
            "latest_observed_at": latest.isoformat(),
        }
    if not codes:
        return {
            "name": "precip_hourly",
            "available": False,
            "reason": f"该区域『{region}』没有已接入的降水站点（现有站：巴宜/林芝、定结/日喀则、八宿/昌都）",
            "latest_observed_at": latest.isoformat(),
        }

    window_start = latest - timedelta(hours=window_hours) if window_hours > 0 else latest
    picked = [
        (station, value)
        for moment, code, station, value in rows
        if moment >= window_start and moment <= latest and code in codes
    ]
    if not picked:
        return {
            "name": "precip_hourly",
            "available": False,
            "reason": "窗口内没有命中区域站点的读数",
            "latest_observed_at": latest.isoformat(),
        }

    values = [value for _, value in picked]
    return {
        "name": "precip_hourly",
        "available": True,
        "factor": "rainfall_mm_h",
        "value": round(max(values), 2),
        "samples": len(values),
        "window_hours": window_hours,
        "window_start": window_start.isoformat(),
        "stations": sorted({station for station, _ in picked})[:8],
        "observed_at": latest.isoformat(),
        "source": "open-meteo.hourly",
        "is_mock": False,
    }


def _probe_site_profile(region: str) -> dict:
    """探测站点画像（静态孕灾属性）。演示画像单独标注，不进真实因子。

    路径来源：环境变量 `AEGIS_SITE_PROFILE_FILE`（Settings 未定义该键，故直接读环境）。
    """
    raw_path = (os.environ.get("AEGIS_SITE_PROFILE_FILE") or "").strip()
    if not raw_path:
        return {"name": "site_profile", "available": False, "reason": "未配置 AEGIS_SITE_PROFILE_FILE"}
    path = Path(raw_path)
    if not path.exists():
        return {"name": "site_profile", "available": False, "reason": f"文件不存在：{path.name}"}

    codes = _resolve_codes(region)
    best: dict | None = None
    try:
        with path.open(encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                import json

                item = json.loads(line)
                if not isinstance(item, dict):
                    continue
                code = str(item.get("region_code") or "")
                name = str(item.get("name") or "")
                if (codes and code in codes) or (not codes and region and region in name):
                    best = item
                    break
    except (OSError, ValueError) as exc:
        return {"name": "site_profile", "available": False, "reason": f"读取失败：{type(exc).__name__}"}

    if best is None:
        return {"name": "site_profile", "available": False, "reason": f"该区域『{region}』没有站点画像记录"}

    provenance = best.get("provenance") or {}
    is_mock = bool(provenance.get("is_mock"))
    attributes = best.get("attributes") or []
    factors = {
        str(attr.get("key")): attr.get("value")
        for attr in attributes
        if isinstance(attr, dict) and attr.get("key") and not is_mock
    }
    return {
        "name": "site_profile",
        "available": True,
        "region_code": str(best.get("region_code") or ""),
        "factors": factors,
        "attribute_count": len(attributes),
        "source": str((provenance.get("sources") or ["site_profile"])[0]),
        "is_mock": is_mock,
        "note": "演示画像（is_mock=true）仅作字段示例，未计入真实环境因子。" if is_mock else "",
    }


def _probe_climate_background(region: str) -> dict:
    """探测区域**历史日降水背景**（真实 CHM_PRE 派生表，2020–2022）。

    它不是"当前天气"，也不能当"实时雨量"用——只作区域气候背景：
    「这个区域历史上日降水能到什么量级」。因此它的值**不进 `factors`**（不参与定量评分），
    只作为定性研判的一条背景证据（`background` 字段），并明确标注数据年份。
    """
    raw_path = (os.environ.get("AEGIS_PRECIP_DAILY_FILE") or "").strip()
    if not raw_path:
        default = Path("data/precip/station_daily.csv")
        raw_path = str(default) if default.exists() else ""
    if not raw_path:
        return {"name": "climate_background", "available": False, "reason": "未配置/未找到日降水背景表"}
    path = Path(raw_path)
    if not path.exists():
        return {"name": "climate_background", "available": False, "reason": f"文件不存在：{path.name}"}

    codes = _resolve_codes(region)
    if not codes:
        return {"name": "climate_background", "available": False, "reason": f"该区域『{region}』没有降水背景站点"}

    daily_values: list[float] = []
    years: set[str] = set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("region_code") or "").strip() not in codes:
                    continue
                try:
                    daily_values.append(float(row.get("precip_mm") or ""))
                except ValueError:
                    continue
                date = str(row.get("date") or "")
                if len(date) >= 4:
                    years.add(date[:4])
    except OSError as exc:
        return {"name": "climate_background", "available": False, "reason": f"读取失败：{type(exc).__name__}"}

    if not daily_values:
        return {"name": "climate_background", "available": False, "reason": "该区域站点无降水背景记录"}

    values_sorted = sorted(daily_values)
    p99 = values_sorted[min(len(values_sorted) - 1, int(len(values_sorted) * 0.99))]
    # 代理标注：本区域是否直接有站点，还是用了所属地市的代理站点。
    direct = any(name in (region or "") for name in _REGION_TO_CODES)
    return {
        "name": "climate_background",
        "available": True,
        "background": {
            "daily_max_mm": round(max(daily_values), 2),
            "daily_p99_mm": round(p99, 2),
            "sample_days": len(daily_values),
            "years": sorted(years),
        },
        "source": "chm_pre.daily.derived",
        "is_mock": False,
        "proxy": (not direct),
        "note": (
            "历史日降水背景，非当前天气，不参与定量因子评分。"
            + ("" if direct else "注：本区域无直接站点，采用所属地市代表站点的背景值（代理）。")
        ),
    }


def probe_current_environment(region: str, window_hours: int = 0) -> dict:
    """探测当前区域可用的真实环境数据，返回诚实可用性清单。

    降雨支路优先在线取数（`live_precipitation`，近期逐小时、按窗口算累计）；
    在线不可用时回退本地 CSV，并把"在线为什么失败"一并列出。
    window_hours 为 0 时按 72h 口径（同时给出 24h/72h 指标）。
    """
    from aegis.agents.hazards.data_agent.tools.live_precipitation import probe_live_precipitation
    from aegis.agents.hazards.data_agent.tools.live_weather import probe_live_weather

    hours = int(window_hours or 72)
    live = probe_live_precipitation(region, window_hours=hours)
    extra_unavailable: list[dict] = []
    if live.get("available"):
        probes = [live, _probe_site_profile(region), _probe_climate_background(region)]
    else:
        extra_unavailable.append({"name": "precip_hourly_live", "reason": live.get("reason", "")})
        probes = [_probe_precip_hourly(region, window_hours=window_hours), _probe_site_profile(region), _probe_climate_background(region)]

    # 气象支路（气温/新雪/雪深等）：与降雨各自独立取数，失败如实进 unavailable。
    try:
        probes.append(probe_live_weather(region, window_hours=hours))
    except Exception as exc:  # 防御：气象取数异常不阻断环境探测
        extra_unavailable.append({"name": "weather_live", "reason": f"气象探测失败：{type(exc).__name__}: {exc}"})
        log.warning("[EnvProbe] 气象探测失败: %s", exc)

    # 矢量支路（河网/冰川）：只读上次探测缓存（廉价，不触发扫描）；
    # 只提供空间证据，不构成灾害结论。
    if os.environ.get("AEGIS_VECTOR_ENABLED", "0").strip().lower() not in ("0", "false", "off", "no"):
        try:
            from aegis.agents.hazards.data_agent.tools.vector_probe import load_vector_status

            probes.append({"name": "vectors", "available": True, "vectors": load_vector_status()})
        except Exception as exc:
            extra_unavailable.append({"name": "vectors", "reason": f"矢量状态读取失败：{type(exc).__name__}: {exc}"})

    # 土地覆盖支路（ESA WorldCover 2021 v200）：只给类别占比，不设阈值、不做风险判断。
    try:
        from aegis.agents.hazards.data_agent.tools.landcover_probe import probe_land_cover

        probes.append(probe_land_cover(region))
    except Exception as exc:
        extra_unavailable.append({"name": "land_cover", "reason": f"土地覆盖探测失败：{type(exc).__name__}: {exc}"})
        log.warning("[EnvProbe] 土地覆盖探测失败: %s", exc)

    # 遥感支路（Sentinel-2 L2A 光学，阶段 8）：只给分布统计与产品分类占比，不设阈值。
    try:
        from aegis.agents.hazards.data_agent.tools.satellite_probe import probe_satellite

        probes.append(probe_satellite(region))
    except Exception as exc:
        extra_unavailable.append({"name": "satellite_optical", "reason": f"遥感探测失败：{type(exc).__name__}: {exc}"})
        log.warning("[EnvProbe] 遥感探测失败: %s", exc)

    factors: dict[str, object] = {}
    sources: list[dict] = []
    unavailable: list[dict] = []
    background: dict[str, object] = {}
    weather: dict[str, object] = {}
    remote_sensing: dict[str, object] = {}
    vectors: dict[str, object] = {}
    land_cover: dict[str, object] = {}
    precipitation: dict[str, object] = dict(live.get("precipitation") or {})

    for probe in probes:
        if probe.get("available"):
            sources.append(probe)
            if probe.get("factor"):
                factors[str(probe["factor"])] = probe.get("value")
            for key, value in (probe.get("factors") or {}).items():
                factors[str(key)] = value
            # 气候背景只作为筛选后的背景证据，明确不进 factors（不参与定量评分）
            if probe.get("background"):
                background = dict(probe["background"])
                background["proxy"] = bool(probe.get("proxy"))
                background["note"] = str(probe.get("note") or "")
            if probe.get("precipitation"):
                precipitation = dict(probe["precipitation"])
            if probe.get("weather"):
                weather = dict(probe["weather"])
            if probe.get("remote_sensing"):
                remote_sensing = dict(probe["remote_sensing"])
            if probe.get("vectors"):
                vectors = dict(probe["vectors"])
            if probe.get("land_cover"):
                land_cover = dict(probe["land_cover"])
        else:
            unavailable.append({"name": probe["name"], "reason": probe.get("reason", "")})
    unavailable = extra_unavailable + unavailable

    return {
        "region": region,
        "available": bool(factors),
        "window_hours": window_hours,
        "factors": factors,
        "sources": sources,
        "unavailable": unavailable,
        "background": background,
        "weather": weather,
        "remote_sensing": remote_sensing,
        "vectors": vectors,
        "land_cover": land_cover,
        "precipitation": precipitation,
        "notes": (
            ["环境数据不可用项："] + [f"{u.get('name')}（{u.get('reason')}）" for u in unavailable] if unavailable else []
        ),
        "probed_at": datetime.now(UTC).isoformat(),
    }


__all__ = ["probe_current_environment"]
