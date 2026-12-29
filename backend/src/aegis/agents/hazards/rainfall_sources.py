"""降雨数据源登记与站点取数（阶段 14）。

【本模块做什么】
1. 登记**核验过**的降雨来源：类型（站点/雷达/卫星/再分析）、时间分辨率、空间分辨率、
   历史覆盖、许可、机器可达性，以及**能否取到历史事件时刻的雨量**；
2. 实现一条真正可用的取数路径：**NOAA NCEI ISD 全球逐时站点**（匿名 S3），
   用于事件时刻的**站点实测**降雨；
3. 把 ERA5 明确标为**再分析对照**，并写明其对短历时极端雨强的偏差方向，
   禁止把 ERA5 标定的阈值迁移到站点/雷达口径。

【红线】
1. 站点观测、雷达、卫星估算、再分析四类**不混为一谈**：每个来源都带 `data_kind`。
2. 取不到就如实返回原因，不拿再分析顶替站点实测。
3. 不把 ERA5 阈值当作站点/雷达阈值使用。
"""

from __future__ import annotations

import csv
import io
import logging
import math
import urllib.error
import urllib.request
from datetime import UTC, date, datetime

log = logging.getLogger("aegis.agents.hazards.rainfall_sources")

USER_AGENT = "aegis-rainfall-sources/1.0"
ISD_HISTORY_URL = "https://www.ncei.noaa.gov/pub/data/noaa/isd-history.csv"
ISD_DATA_URL = "https://noaa-global-hourly-pds.s3.amazonaws.com/{year}/{station}.csv"

#: 数据类型口径（不得混用）
DATA_KINDS = ("station_observation", "radar_product", "satellite_estimate", "reanalysis")

RAINFALL_SOURCES: tuple[dict, ...] = (
    {
        "source_id": "ncei_isd",
        "name": "NCEI Integrated Surface Database（全球逐时站点）",
        "data_kind": "station_observation",
        "temporal": "逐时/亚逐时",
        "spatial": "站点",
        "history": "1901 至今",
        "license": "NOAA（美国政府作品）",
        "machine_access": "匿名 S3 CSV（本机实测可用）",
        "event_time_usable": True,
        "calibration_usable": False,
        "calibration_block_reason": "AA1 字段语义（单位、累计时间窗口、质量标记）**未核验**："
        "本机取不到 ISD 格式文档，且按天汇总与同站 GSOD 日值对不上。"
        "在可靠文档核验之前，不得用于降雨阈值标定，也不得作为模型验证依据",
        "note": "山区站点稀疏；降水在 AA1–AA3 字段，带质量条件码",
    },
    {
        "source_id": "ncei_gsod",
        "name": "NCEI GSOD（全球日值站点）",
        "data_kind": "station_observation",
        "temporal": "日",
        "spatial": "站点",
        "history": "长序列",
        "license": "NOAA",
        "machine_access": "匿名 HTTPS CSV",
        "event_time_usable": True,
        "note": "只有日值，不够做短历时触发分析",
    },
    {
        "source_id": "meteoswiss_smn",
        "name": "MeteoSwiss SwissMetNet",
        "data_kind": "station_observation",
        "temporal": "10 分钟/逐时/日",
        "spatial": "158 个站点",
        "history": "自建站起，10 年一段",
        "license": "CC BY（须注明 Source: MeteoSwiss）",
        "machine_access": "STAC + CSV，匿名",
        "event_time_usable": True,
        "note": "瑞士事件时刻取数的首选；高山地区站点稀疏",
    },
    {
        "source_id": "meteoswiss_rhiresd",
        "name": "MeteoSwiss RhiresD（日值网格）",
        "data_kind": "station_observation",
        "temporal": "日（06:00 UTC 至次日 06:00 UTC）",
        "spatial": "有效分辨率 15–20 km（建议按 250–400 km² 面积均值解读）",
        "history": "1961 至今",
        "license": "CC BY",
        "machine_access": "STAC，匿名 NetCDF",
        "event_time_usable": True,
        "note": "只有日值，且有 3–6 周延迟",
    },
    {
        "source_id": "meteoswiss_combiprecip",
        "name": "MeteoSwiss CombiPrecip（雷达+雨量计）",
        "data_kind": "radar_product",
        "temporal": "60 分钟累积，每 5 分钟更新",
        "spatial": "约 1 km",
        "history": "**仅最近 14 天**；历史档案需申请",
        "license": "CC BY",
        "machine_access": "STAC，匿名",
        "event_time_usable": False,
        "note": "历史事件取不到——本项目不申请",
    },
    {
        "source_id": "dwd_radolan",
        "name": "DWD RADOLAN / RADKLIM",
        "data_kind": "radar_product",
        "temporal": "逐时（RADKLIM 另有 5 分钟）",
        "spatial": "约 1 km",
        "history": "RADOLAN 2005–2024；RADKLIM 重处理至 2026",
        "license": "CC BY 4.0",
        "machine_access": "匿名 HTTPS 目录索引",
        "event_time_usable": True,
        "note": "仅德国",
    },
    {
        "source_id": "noaa_mrms",
        "name": "NOAA MRMS",
        "data_kind": "radar_product",
        "temporal": "5/10/60 分钟及多时段累积",
        "spatial": "约 1 km（0.01°）",
        "history": "2020-10-14 至今",
        "license": "NOAA",
        "machine_access": "匿名 S3",
        "event_time_usable": True,
        "note": "仅覆盖美国及属地",
    },
    {
        "source_id": "gpm_imerg_v07",
        "name": "NASA GPM IMERG V07",
        "data_kind": "satellite_estimate",
        "temporal": "半小时",
        "spatial": "0.1°（约 11 km）",
        "history": "1998 至今",
        "license": "NASA",
        "machine_access": "**需要 Earthdata 账号**",
        "event_time_usable": True,
        "note": "山地地形下卫星估算误差大；本项目不注册账号",
    },
    {
        "source_id": "cmorph",
        "name": "CMORPH",
        "data_kind": "satellite_estimate",
        "temporal": "30 分钟/逐时/日",
        "spatial": "0.25°（约 28 km）",
        "history": "长序列",
        "license": "NOAA",
        "machine_access": "匿名 HTTPS",
        "event_time_usable": True,
        "note": "分辨率对滑坡触发尺度太粗",
    },
    {
        "source_id": "tibet_upper_brahmaputra_3h",
        "name": "雅鲁藏布江上游 3 小时 5 km 融合降水（1981–2016）",
        "data_kind": "satellite_estimate",
        "temporal": "3 小时",
        "spatial": "5 km",
        "history": "1981–2016",
        "license": "CC BY 4.0",
        "machine_access": "Zenodo 匿名（.rar 容器）",
        "event_time_usable": True,
        "note": "站点+卫星+再分析融合；只到 2016 年",
    },
    {
        "source_id": "era5_open_meteo",
        "name": "ERA5 / ERA5-Land（Open-Meteo Archive）",
        "data_kind": "reanalysis",
        "temporal": "逐时",
        "spatial": "ERA5 约 31 km；ERA5-Land 约 9 km",
        "history": "1940 至今",
        "license": "Copernicus",
        "machine_access": "Open-Meteo Archive API（本项目已在用）",
        "event_time_usable": True,
        "note": "**再分析，不是站点实测**；对短历时极端雨强系统性偏低，阈值不可迁移",
    },
)

#: ERA5 偏差方向（联网核验的文献结论），用于说明为什么不能把 ERA5 阈值迁移到站点/雷达口径。
ERA5_BIAS_NOTE = {
    "direction": "ERA5 对短历时（亚日尺度，尤其 3 小时与逐时）极端降水强度系统性**低估**，同时高估降水频率与弱降水（日/候总量反而更接近）",
    "mechanism": "参数化对流与较粗网格；常表现为『下得太勤、太小』，且对流触发偏早",
    "citations": [
        {
            "authors": "Srivastava et al. 2023",
            "title": "Assessment of WRF dynamically downscaled precipitation on subdaily and daily timescales over CONUS",
            "doi": "10.5194/gmd-16-3699-2023",
            "quote": "ERA5 … severely underestimates the observed 3 h extreme precipitation",
        },
        {
            "authors": "Choi, Seo & Dirmeyer 2026",
            "title": "Evaluation of sub-daily precipitation variability … against ground-based observations",
            "doi": "10.5194/hess-30-6927-2026",
            "quote": "Reanalysis datasets place the land precipitation maximum 3–6 h ahead of observations",
        },
        {
            "authors": "Ma et al. 2025",
            "title": (
                "Added Value of Subdaily Precipitation and Its Extremes "
                "During a 15-Year Convection-Permitting Simulation Over the Tibetan Plateau"
            ),
            "doi": "10.1029/2025JD043452",
            "quote": "short-duration extreme events dominate accounting for 50% of extreme precipitation; "
            "these events are better reproduced by WRF than by ERA5",
        },
    ],
    "rule": "用 ERA5 标定的降雨阈值不得迁移为站点或雷达阈值；两类口径必须各自标定、各自验证。",
}


#: 使用规则（阶段 15 用户决定）：ISD 在字段语义核验之前**排除标定与验证用途**。
USAGE_RULES = {
    "ncei_isd": {
        "calibration_usable": False,
        "validation_usable": False,
        "reason": "字段语义/单位/累计时间窗口/质量标记未核验；按天汇总与 GSOD 对不上",
    },
}


def require_calibration_usable(source_id: str) -> dict:
    """标定/验证用途的准入闸：不可用的来源必须被挡住，而不是悄悄用上。"""
    rule = USAGE_RULES.get(str(source_id or ""))
    if rule and not rule.get("calibration_usable", False):
        return {
            "source_id": source_id,
            "allowed": False,
            "reason": rule.get("reason", "该来源未获准用于标定"),
        }
    source = next((item for item in RAINFALL_SOURCES if item["source_id"] == source_id), None)
    if source is None:
        return {"source_id": source_id, "allowed": False, "reason": "来源未登记"}
    if source.get("calibration_usable") is False:
        return {
            "source_id": source_id,
            "allowed": False,
            "reason": source.get("calibration_block_reason", "该来源未获准用于标定"),
        }
    scope = (
        "只能在**再分析口径内部**标定；阈值不得迁移到站点或雷达口径（见 ERA5_BIAS_NOTE）"
        if source.get("data_kind") == "reanalysis"
        else "只能在同一数据口径内部标定与验证"
    )
    return {"source_id": source_id, "allowed": True, "reason": "", "scope": scope}


def _get_text(url: str, timeout: float) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def load_isd_stations(timeout: float = 120.0) -> list[dict]:
    """读取 ISD 站点历史表（USAF+WBAN、名称、经纬度、高程、起止年份）。"""
    text = _get_text(ISD_HISTORY_URL, timeout)
    reader = csv.DictReader(io.StringIO(text))
    stations = []
    for row in reader:
        try:
            latitude = float(row.get("LAT") or "")
            longitude = float(row.get("LON") or "")
        except (TypeError, ValueError):
            continue
        usaf = str(row.get("USAF") or "").strip()
        wban = str(row.get("WBAN") or "").strip()
        if not usaf or usaf == "999999":
            continue
        stations.append(
            {
                "station_id": f"{usaf}{wban}",
                "name": str(row.get("STATION NAME") or "").strip(),
                "country": str(row.get("CTRY") or "").strip(),
                "latitude": latitude,
                "longitude": longitude,
                "elevation_m": row.get("ELEV(M)"),
                "begin": str(row.get("BEGIN") or ""),
                "end": str(row.get("END") or ""),
            }
        )
    return stations


def nearest_isd_station(latitude: float, longitude: float, *, stations=None, max_km: float = 100.0) -> dict | None:
    """最近站点（球面近似距离），超出 max_km 返回 None（不假装有站点）。"""
    pool = stations if stations is not None else load_isd_stations()
    best = None
    best_km = None
    for station in pool:
        distance = math.hypot(
            (station["latitude"] - latitude) * 111.0,
            (station["longitude"] - longitude) * 111.0 * math.cos(math.radians(latitude)),
        )
        if best_km is None or distance < best_km:
            best, best_km = station, distance
    if best is None or best_km is None or best_km > max_km:
        return None
    return {**best, "distance_km": round(best_km, 2)}


#: ISD 格式文档在本环境取不到（PDF，且 doc 目录只返回 S3 浏览器页），
#: 因此 AA1 各字段语义**未核验**。下面只是"按惯例的候选解析"，不是已验证口径。
AA1_INTERPRETATION_VERIFIED = False
AA1_INTERPRETATION_NOTE = (
    "AA1 值形如 `01,0000,9,1`。本模块按『时段小时数, 深度(0.1 mm), 第三字段, 第四字段』解析，"
    "但**未核验**：本机取不到 ISD 格式文档；且实测把 AA1 深度按天求和后，"
    "与同站 GSOD 日降水量**对不上**（例：2019-01-05 达沃斯站 14.6 mm vs 0.3 mm），"
    "说明字段语义或累积时段处理有问题。**在核验之前不得用这些数值做阈值标定。**"
)


def _parse_aa1(value: str) -> dict | None:
    """按候选口径解析 AA1，**结果标记为未核验**（见 AA1_INTERPRETATION_NOTE）。"""
    parts = [item.strip() for item in str(value or "").split(",") if item.strip() != ""]
    if len(parts) < 3:
        return None
    if parts[0].upper() == "AA1":
        parts = parts[1:]
    if len(parts) < 3:
        return None
    try:
        period_hours = int(parts[0])
        depth_tenths = int(parts[1])
    except (TypeError, ValueError):
        return None
    return {
        "raw": str(value),
        "period_hours": period_hours,
        "depth_mm": round(depth_tenths / 10.0, 1),
        "field_3": parts[2],
        "field_4": parts[3] if len(parts) > 3 else "",
        "interpretation_verified": AA1_INTERPRETATION_VERIFIED,
    }


def fetch_isd_precipitation(station_id: str, start: date, end: date, *, timeout: float = 120.0) -> dict:
    """取某站点在 [start, end] 期间的降水记录（站点实测，不是再分析）。"""
    records: list[dict] = []
    years = sorted(set(range(start.year, end.year + 1)))
    unavailable_years: list[dict] = []
    for year in years:
        url = ISD_DATA_URL.format(year=year, station=station_id)
        try:
            text = _get_text(url, timeout)
        except urllib.error.HTTPError as exc:
            unavailable_years.append({"year": year, "reason": f"HTTP {exc.code}"})
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            unavailable_years.append({"year": year, "reason": f"{type(exc).__name__}: {str(exc)[:80]}"})
            continue
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            stamp = str(row.get("DATE") or "").strip()
            if not stamp:
                continue
            try:
                moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                continue
            if not (start <= moment.date() <= end):
                continue
            for field in ("AA1", "AA2", "AA3"):
                parsed = _parse_aa1(row.get(field) or "")
                if parsed:
                    records.append(
                        {
                            "observed_at": stamp,
                            "field": field,
                            "raw": parsed["raw"],
                            "period_hours": parsed["period_hours"],
                            "depth_mm": parsed["depth_mm"],
                            "field_3": parsed["field_3"],
                            "field_4": parsed["field_4"],
                            "interpretation_verified": parsed["interpretation_verified"],
                            "report_type": row.get("REPORT_TYPE"),
                        }
                    )
    return {
        "source_id": "ncei_isd",
        "data_kind": "station_observation",
        "station_id": station_id,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "records": records,
        "record_count": len(records),
        "unavailable_years": unavailable_years,
        "interpretation_verified": AA1_INTERPRETATION_VERIFIED,
        "note": AA1_INTERPRETATION_NOTE,
        "fetched_at": datetime.now(UTC).isoformat(),
    }


def source_table() -> list[dict]:
    return [dict(source) for source in RAINFALL_SOURCES]


__all__ = [
    "AA1_INTERPRETATION_NOTE",
    "AA1_INTERPRETATION_VERIFIED",
    "DATA_KINDS",
    "ERA5_BIAS_NOTE",
    "RAINFALL_SOURCES",
    "USAGE_RULES",
    "fetch_isd_precipitation",
    "load_isd_stations",
    "nearest_isd_station",
    "require_calibration_usable",
    "source_table",
]
