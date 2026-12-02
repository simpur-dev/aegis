"""
真实数据源加载器（五类高原典型山地灾害）

【本文件角色】
  从「5类高原典型山地灾害」标准化 CSV（02_标准化表格）读取真实历史灾害事件目录，
  映射到本项目的观测字段契约，供 Data Agent 使用。
  这是替换 Mock 构造器的【真实数据源】，is_mock 恒为 False。

【数据来源（诚实声明）】
  数据不是本项目实时爬取的，而是从公开数据库汇编而来：
    - 滑坡 / 泥石流 / 崩塌危岩 / 冰岩雪崩事件点：NASA Global Landslide Catalog (GLC)
    - 冰湖溃决：Glacier Lake Outburst Flood Database V3.1 (GLOF DB)
    - 泥石流规模：PANGAEA 全球泥石流规模目录
    - 雪崩：SLF 瑞士雪崩观测/事故/日活动
  这些是【历史事件目录】，不是实时监测数据；目录字段与 DZ/T 0438—2023 的
  监测矩阵字段存在天然缺口，本模块逐字段标注来源，缺失字段置 None 而不编造。

【对外契约】
  返回结构与 mock 工具完全一致：
    {"query_params", "total_count", "events", "data_source", "data_source_detail",
     "is_mock": False, "fetch_timestamp", "observation_note"}
  每个 event 额外携带 field_source 字典（字段 -> 来源列名 / "not_available"）。

【数据落盘位置】
  仓库根目录下的 data/zip_extract/5类高原典型山地灾害/<灾种>/02_标准化表格/*.csv。
  可用环境变量 AEGIS_HAZARD_DATA_ROOT 覆盖（指向 zip_extract 目录或 5类… 目录均可）。
"""

from __future__ import annotations

import csv
import os
from datetime import UTC, datetime
from pathlib import Path

from aegis.agents.hazards.hazard_registry import (
    DEBRIS_FLOW,
    GLACIAL_LAKE_OUTBURST,
    HAZARD_CN_NAME,
    ICE_ROCK_SNOW_AVALANCHE,
    LANDSLIDE,
    ROCKFALL,
    UnsupportedHazardError,
    normalize_hazard_type,
)

_DATASET_DIRNAME = "5类高原典型山地灾害"


def _resolve_extract_root() -> Path:
    """定位解压后的标准化数据目录。

    优先 env `AEGIS_HAZARD_DATA_ROOT`（给到 zip_extract 或 5类… 目录均可）；
    否则从本文件向上找第一个含 `data/zip_extract/5类高原典型山地灾害` 的祖先目录；
    都找不到时按仓库根兜底——不抛异常，读取端在文件缺失时安全返回空。
    """
    env = os.environ.get("AEGIS_HAZARD_DATA_ROOT")
    if env:
        base = Path(env)
        nested = base / _DATASET_DIRNAME
        return nested if nested.is_dir() else base
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "data" / "zip_extract" / _DATASET_DIRNAME
        if candidate.is_dir():
            return candidate
    # parents[0..7] = tools, data_agent, hazards, agents, aegis, src, backend, <repo>
    return here.parents[7] / "data" / "zip_extract" / _DATASET_DIRNAME


# 解压后的标准化数据根目录
EXTRACT_ROOT = _resolve_extract_root()


# ============================================================
# 通用小工具
# ============================================================


def _parse_date(value):
    """把目录里的日期字符串尽量解析成 ISO 8601。失败返回 None。"""
    if not value:
        return None
    s = str(value).strip()
    # 目录里常见的几种格式
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m"):
        try:
            return datetime.strptime(s, fmt).isoformat()
        except ValueError:
            continue
    # GLOF 库形如 "1931-06-06" / "1935-08-28"
    try:
        return datetime.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _to_float(value):
    """空值/非数值 -> None；否则 float。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _read_rows(rel_path, encoding="utf-8-sig"):
    """读取标准化 CSV，返回 (list[dict], 总行数)。文件不存在返回 ([], 0)。"""
    path = EXTRACT_ROOT / rel_path
    if not path.exists():
        return [], 0
    with open(path, encoding=encoding, errors="replace", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return rows, len(rows)


def _in_china(row, country_col="country_name"):
    """是否落在中国境内（含中国 admin 名称）。"""
    c = (row.get(country_col) or "").strip()
    return c.lower() in ("china", "cn", "xizang", "tibet") or "西藏" in c


def _in_tibet(row, lon_col="longitude", lat_col="latitude"):
    """按经纬度粗略判断是否在青藏高原/西藏范围内（76°E~102°E, 26°N~37°N）。"""
    lon = _to_float(row.get(lon_col))
    lat = _to_float(row.get(lat_col))
    if lon is None or lat is None:
        return False
    return 76.0 <= lon <= 102.0 and 26.0 <= lat <= 37.0


# ============================================================
# NASA GLC 通用映射（滑坡/泥石流/崩塌危岩/冰岩雪崩事件点共用）
# ============================================================


def _map_glc_event(row, hazard_key):
    """把 NASA GLC 标准化行映射为项目观测事件 dict。"""
    event = {
        "event_id": row.get("event_id") or row.get("record_uid") or "",
        "time": _parse_date(row.get("event_date")),
        "latitude": _to_float(row.get("latitude")),
        "longitude": _to_float(row.get("longitude")),
        "region": row.get("admin_division_name") or row.get("country_name") or "",
        "hazard_type": hazard_key,
        "hazard_type_cn": HAZARD_CN_NAME.get(hazard_key, hazard_key),
        # 目录本身携带的字段（风险判定的候选输入）
        "trigger": row.get("landslide_trigger") or "",
        "size": row.get("landslide_size") or "",
        "category": row.get("landslide_category") or "",
        "fatality_count": _to_float(row.get("fatality_count")),
        "injury_count": _to_float(row.get("injury_count")),
        "source_name": row.get("source_name") or "",
        "source_link": row.get("source_link") or "",
        "description": row.get("event_description") or "",
    }
    # 目录没有监测矩阵字段，一律置 None（不编造），并在 field_source 里说明
    event["field_source"] = {
        "event_id": "event_id",
        "time": "event_date",
        "latitude": "latitude",
        "longitude": "longitude",
        "region": "admin_division_name",
        "trigger": "landslide_trigger",
        "size": "landslide_size",
        "category": "landslide_category",
        "fatality_count": "fatality_count",
        "injury_count": "injury_count",
        "source_name": "source_name",
        "source_link": "source_link",
        "description": "event_description",
    }
    return event


def _load_glc(hazard_key, region_mode="china"):
    """加载某灾种的 NASA GLC 事件子集。"""
    csv_map = {
        LANDSLIDE: "滑坡/02_标准化表格/滑坡事件_NASA_GLC.csv",
        DEBRIS_FLOW: "泥石流/02_标准化表格/泥石流事件_NASA_GLC.csv",
        ROCKFALL: "崩塌危岩/02_标准化表格/崩塌危岩事件_NASA_GLC.csv",
        ICE_ROCK_SNOW_AVALANCHE: "冰岩雪崩/02_标准化表格/雪崩事件_NASA_GLC.csv",
    }
    rows, total = _read_rows(csv_map[hazard_key])
    events = []
    for row in rows:
        if region_mode == "china" and not _in_china(row):
            continue
        if region_mode == "tibet" and not _in_tibet(row):
            continue
        events.append(_map_glc_event(row, hazard_key))
    return events, total


# ============================================================
# 冰湖溃决（GLOF DB V3.1）映射
# ============================================================


def _load_glof(region_mode="china"):
    rows, total = _read_rows("冰湖溃决/02_标准化表格/全球冰湖溃决事件数据库_V3_1.csv")
    events = []
    for row in rows:
        if region_mode == "china" and (row.get("Country") or "").strip() != "China":
            continue
        if region_mode == "tibet" and not _in_tibet(row, lon_col="Longitude", lat_col="Latitude"):
            continue
        events.append(
            {
                "event_id": row.get("record_uid") or row.get("ID") or "",
                "time": _parse_date(row.get("Date")),
                "latitude": _to_float(row.get("Latitude")),
                "longitude": _to_float(row.get("Longitude")),
                "region": row.get("Mountain_range_Region") or row.get("Country") or "",
                "hazard_type": GLACIAL_LAKE_OUTBURST,
                "hazard_type_cn": HAZARD_CN_NAME[GLACIAL_LAKE_OUTBURST],
                # 目录字段 -> 项目观测字段（能映射的映射）
                "lake_volume_m3": _to_float(row.get("Mean_Lake_Volume_VL")),
                "lake_type": row.get("Lake_type") or "",
                "mechanism": row.get("Mechanism") or "",
                "peak_discharge": _to_float(row.get("Peak_discharge_Qp")),
                "reported_fatalities": _to_float(row.get("reported_fatalities")),
                "glacier_name": row.get("Glacier") or "",
                "lake_name": row.get("Lake") or "",
                "field_source": {
                    "lake_volume_m3": "Mean_Lake_Volume_VL",
                    "lake_type": "Lake_type",
                    "mechanism": "Mechanism",
                    "peak_discharge": "Peak_discharge_Qp",
                    "reported_fatalities": "reported_fatalities",
                    "glacier_name": "Glacier",
                    "lake_name": "Lake",
                    "time": "Date",
                    "latitude": "Latitude",
                    "longitude": "Longitude",
                },
            }
        )
    return events, total


# ============================================================
# 泥石流规模（PANGAEA）
# ============================================================


def _load_debris_flow_scale(region_mode="china"):
    """PANGAEA 全球泥石流规模目录：体积/面积/成因（无坐标，只有 Area 文本地名）。"""
    rows, total = _read_rows("泥石流/02_标准化表格/全球泥石流规模目录_PANGAEA_988条.csv")
    events = []
    for row in rows:
        events.append(
            {
                "event_id": row.get("record_uid") or row.get("Debris flow ID") or "",
                "time": _parse_date(row.get("Sampling date")),
                "latitude": None,
                "longitude": None,
                "region": row.get("Area") or "",
                "hazard_type": DEBRIS_FLOW,
                "hazard_type_cn": HAZARD_CN_NAME[DEBRIS_FLOW],
                "debris_volume_m3": _to_float(row.get("Vol [m**3]")),
                "debris_area_m2": _to_float(row.get("Area [m**2]")),
                "origin": row.get("Origin") or "",
                "post_fire": row.get("Post-fire") or "",
                "reference": row.get("Reference") or "",
                "field_source": {
                    "debris_volume_m3": "Vol [m**3]",
                    "debris_area_m2": "Area [m**2]",
                    "origin": "Origin",
                    "post_fire": "Post-fire",
                    "reference": "Reference",
                    "region": "Area",
                    "time": "Sampling date",
                },
            }
        )
    return events, total


# ============================================================
# 对外入口
# ============================================================


def load_real_events(hazard_type: str, query_params: dict | None = None) -> dict:
    """按灾种加载真实历史事件目录，返回统一契约。

    参数:
        hazard_type: 标准键或中文名
        query_params: {"region": "西藏/林芝", "time_range": "24h", "scope": "china|tibet|global"}

    返回:
        统一数据源契约（与 mock 工具一致），is_mock=False。
    """
    key = normalize_hazard_type(hazard_type)
    if not key:
        raise UnsupportedHazardError(f"灾种'{hazard_type}'未提供或无法识别")

    query_params = query_params or {}
    scope = (query_params.get("scope") or "china").lower()
    if scope not in ("china", "tibet", "global"):
        scope = "china"

    if key == GLACIAL_LAKE_OUTBURST:
        events, total = _load_glof(region_mode=scope)
        detail = "GLOF_Database_V3_1"
    elif key == DEBRIS_FLOW:
        # 泥石流事件点（NASA GLC）+ 规模目录（PANGAEA）合并
        events, total = _load_glc(key, region_mode=scope)
        scale_events, scale_total = _load_debris_flow_scale()
        events += scale_events
        total += scale_total
        detail = "NASA_GLC_debris_flow + PANGAEA_debris_flow_scale"
    elif key in (LANDSLIDE, ROCKFALL, ICE_ROCK_SNOW_AVALANCHE):
        events, total = _load_glc(key, region_mode=scope)
        detail = "NASA_Global_Landslide_Catalog"
    else:
        raise UnsupportedHazardError(f"灾种'{hazard_type}'未提供或无法识别")

    return {
        "query_params": query_params,
        "total_count": len(events),
        "catalog_total_count": total,
        "events": events,
        "data_source": "historical_catalog",
        "data_source_detail": detail,
        "is_mock": False,
        "fetch_timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "observation_note": (
            "真实历史灾害事件目录（非实时监测）。字段映射见每个 event 的 field_source；"
            "监测矩阵字段（如降雨/位移/含水率等）目录不含，置 None 而非编造。"
            "scope=" + scope
        ),
    }
