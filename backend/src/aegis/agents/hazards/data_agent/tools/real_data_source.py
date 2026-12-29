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
  返回结构与 mock 工具一致，并额外带目录可用性：
    {"query_params", "total_count", "events", "data_source", "data_source_detail",
     "catalog_status", "catalog_files", "unavailable",
     "is_mock": False, "fetch_timestamp", "observation_note"}
  每个 event 额外携带 field_source 字典（字段 -> 来源列名 / "not_available"）。

  【目录缺失必须可见】
    目录文件全部不存在时 `data_source="catalog_missing"`、`catalog_status="missing"`、
    `unavailable` 列出缺失文件——**不允许**返回"真实目录 0 条"把部署问题伪装成区域史实。

【数据落盘位置】
  仓库根目录下的 data/zip_extract/5类高原典型山地灾害/<灾种>/02_标准化表格/*.csv。
  可用环境变量 AEGIS_HAZARD_DATA_ROOT 覆盖（指向 zip_extract 目录或 5类… 目录均可）。
"""

from __future__ import annotations

import csv
import hashlib
import io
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
    源码部署优先使用仓库统一导入目录，兼容仅挂载 backend/data 的旧部署。
    每次只选一个根目录，缺表时明确报缺，不能把两个版本拼起来。
    """
    env = (os.environ.get("AEGIS_HAZARD_DATA_ROOT") or "").strip()
    if env:
        base = Path(env)
        nested = base / _DATASET_DIRNAME
        return nested if nested.is_dir() else base
    here = Path(__file__).resolve()
    relative = Path("data") / "zip_extract" / _DATASET_DIRNAME
    for parent in here.parents:
        if parent.name == "backend":
            imported = parent.parent / relative
            if imported.is_dir():
                return imported
        candidate = parent / relative
        if candidate.is_dir():
            return candidate
    return here.parents[7] / relative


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
    """空值/非数值 -> None；否则 float。

    【必须挡下划线】Python 的 `float()` 接受下划线分隔的数字字面量
    （`float("40_45") == 4045.0`），而目录里的坡度区间列正是 `"35_40"` 这种写法——
    不挡这一下，区间会被静默读成 4045 度。区间请用 `_to_float_range`。
    """
    if value is None or value == "":
        return None
    if isinstance(value, str) and "_" in value:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_float_range(value):
    """`"35_40"` 这类区间写法 → (35.0, 40.0)；单值 → (x, x)；无法解析 → (None, None)。"""
    if value is None or value == "":
        return (None, None)
    text = str(value).strip()
    if "_" in text:
        low, _, high = text.partition("_")
        low_f, high_f = _to_float(low), _to_float(high)
        if low_f is None or high_f is None:
            return (None, None)
        return (min(low_f, high_f), max(low_f, high_f))
    single = _to_float(text)
    return (single, single) if single is not None else (None, None)


def _read_rows(rel_path, encoding="utf-8-sig"):
    """读取标准化 CSV，返回 (list[dict], 总行数, 文件回执)。

    文件状态三态，**不允许把"文件不存在"伪装成"目录为空"**：
      - "ok"      ：文件存在且有数据行；
      - "empty"   ：文件存在但一行数据都没有（目录本身为空）；
      - "missing" ：文件不存在（部署/分发问题，不是"该区域没有记录"）。

    旧实现对缺失文件返回 `([], 0)`，调用方无从区分"这个区域历史上没发生过"与
    "数据文件根本没装"——两者在报告里长得一模一样，而后者会被读成前者。
    """
    path = EXTRACT_ROOT / rel_path
    # 对解析使用的同一份字节计算校验和。回执只含相对路径，不暴露本机目录。
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return [], 0, {"file": rel_path, "status": "missing"}
    with io.TextIOWrapper(io.BytesIO(content), encoding=encoding, errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    receipt = {"file": rel_path, "status": "ok" if rows else "empty", "sha256": hashlib.sha256(content).hexdigest()}
    return rows, len(rows), receipt


def _catalog_status(files: list[dict]) -> str:
    """按各目录文件状态汇总目录整体状态。

    missing=全部文件缺失；partial=部分缺失；empty=文件都在但都没有数据行；ok=至少一份有数据。
    """
    if not files:
        return "missing"
    statuses = [str(f.get("status")) for f in files]
    if all(s == "missing" for s in statuses):
        return "missing"
    if any(s == "missing" for s in statuses):
        return "partial"
    if all(s == "empty" for s in statuses):
        return "empty"
    return "ok"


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

#: 灾种 → NASA GLC 标准化 CSV 相对路径（本区事件与跨区域候选池共用同一张表）。
_GLC_CSV_MAP = {
    LANDSLIDE: "滑坡/02_标准化表格/滑坡事件_NASA_GLC.csv",
    DEBRIS_FLOW: "泥石流/02_标准化表格/泥石流事件_NASA_GLC.csv",
    ROCKFALL: "崩塌危岩/02_标准化表格/崩塌危岩事件_NASA_GLC.csv",
    ICE_ROCK_SNOW_AVALANCHE: "冰岩雪崩/02_标准化表格/雪崩事件_NASA_GLC.csv",
}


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
        # 定位精度与地名库距离：验证数据集做"空间匹配误差"判定时必须用目录自带口径，
        # 不能由项目自己猜一个精度（实测：多数事件是 5km/10km/25km 级定位）。
        "location_accuracy": row.get("location_accuracy") or "",
        "gazeteer_distance": _to_float(row.get("gazeteer_distance")),
        "event_time": row.get("event_time") or "",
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
        "location_accuracy": "location_accuracy",
        "gazeteer_distance": "gazeteer_distance（单位 km）",
        "event_time": "event_time",
    }
    return event


def _load_glc(hazard_key, region_mode="china"):
    """加载某灾种的 NASA GLC 事件子集。返回 (events, 目录总行数, [文件状态])。"""
    rel_path = _GLC_CSV_MAP[hazard_key]
    rows, total, receipt = _read_rows(rel_path)
    events = []
    for row in rows:
        if region_mode == "china" and not _in_china(row):
            continue
        if region_mode == "tibet" and not _in_tibet(row):
            continue
        events.append(_map_glc_event(row, hazard_key))
    return events, total, [receipt]


# ============================================================
# 冰湖溃决（GLOF DB V3.1）映射
# ============================================================

#: GLOF DB V3.1 的湖体积列单位是 10⁶ m³（Parameter_Readme.ods 参数 17，2026-12-21 联网核实）。
_GLOF_VOLUME_TO_M3 = 1_000_000.0


def _glof_lake_volume_m3(raw_value):
    """GLOF 目录湖体积（10⁶ m³）→ m³；空值/非数值 → None（不补 0）。"""
    value = _to_float(raw_value)
    return None if value is None else value * _GLOF_VOLUME_TO_M3


#: GLOF DB V3.1 的 CSV **前两行是列说明行**（实测：ID='running number (regionally)'、
#: Date='Reported date of GLOF'、Latitude='Y coordinate'；第二行是格式示例
#: Date='YYYY-MM-DD'、Latitude='XX.XX°'、Country='e.g. Pakistan'）。
#: 旧实现把它们当事件读进来，变成两条"没有时间也没有坐标"的假事件。
_GLOF_DESCRIPTION_MARKERS = (
    "running number",
    "reported date of glof",
    "earliest possible date",
    "latest possible date",
    "y coordinate",
    "x coordinate",
    "yyyy-mm-dd",
    "source location of the glof",
)


def _glof_is_description_row(row) -> bool:
    """该行是不是 CSV 顶部的列说明/格式示例行（不是事件）。"""
    for column in ("ID", "Date", "Date_Min", "Date_Max", "Latitude", "Longitude", "Country"):
        value = str(row.get(column) or "").strip().lower()
        if any(marker in value for marker in _GLOF_DESCRIPTION_MARKERS):
            return True
        if value.startswith("xx.") or value.startswith("e.g."):
            return True
    return False


def _load_glof(region_mode="china"):
    rel_path = "冰湖溃决/02_标准化表格/全球冰湖溃决事件数据库_V3_1.csv"
    rows, total, receipt = _read_rows(rel_path)
    events = []
    skipped_description_rows = 0
    for row in rows:
        if _glof_is_description_row(row):
            # 列说明行不是事件，也不是"缺时间的记录"——直接不计
            skipped_description_rows += 1
            continue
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
                # ★ 单位换算：GLOF DB V3.1 的 Parameter_Readme.ods 第 17 行写明
                #   Mean_Lake_Volume_VL 单位是 **10⁶ m³**（不是 m³）。此前直接当 m³ 用，
                #   数值差 10⁶ 倍（实测触发"超出物理合理范围"告警）。换算依据随字段给出。
                "lake_volume_m3": _glof_lake_volume_m3(row.get("Mean_Lake_Volume_VL")),
                "lake_type": row.get("Lake_type") or "",
                "mechanism": row.get("Mechanism") or "",
                "peak_discharge": _to_float(row.get("Peak_discharge_Qp")),
                "reported_fatalities": _to_float(row.get("reported_fatalities")),
                "glacier_name": row.get("Glacier") or "",
                "lake_name": row.get("Lake") or "",
                # 目录自带的时间不确定性与证据确定性（阶段 13 数据质量审查）：
                #   Date_Min/Date_Max = 事件最早/最晚可能日期（部分记录只有年份），
                #   Certainty_level_* = 溃决前后湖面量测的确定性（1=不确定/云影遮挡，2=确定）。
                # 这两项目录本来就有，旧实现没读，导致时间误差与证据强度无从判断。
                "date_min": _parse_date(row.get("Date_Min")),
                "date_max": _parse_date(row.get("Date_Max")),
                # 原始串一并保留：目录里有只给年份的（如 "1896"），解析不了也不能丢
                "date_min_raw": str(row.get("Date_Min") or "").strip(),
                "date_max_raw": str(row.get("Date_Max") or "").strip(),
                "certainty_level_before": str(row.get("Certainty_level_before") or "").strip(),
                "certainty_level_after": str(row.get("Certainty_level_after") or "").strip(),
                # GLOF DB 不提供定位精度字段：如实标注"目录未提供"，不替它猜一个精度
                "location_accuracy": "",
                "location_accuracy_status": "not_provided_by_catalog",
                "field_source": {
                    "lake_volume_m3": "Mean_Lake_Volume_VL（单位 10⁶ m³，已 ×1e6 换算为 m³；"
                    "依据 GLOF DB V3.1 Parameter_Readme.ods 参数 17）",
                    "lake_type": "Lake_type",
                    "mechanism": "Mechanism",
                    "peak_discharge": "Peak_discharge_Qp（单位 m³/s）",
                    "reported_fatalities": "reported_fatalities",
                    "glacier_name": "Glacier",
                    "lake_name": "Lake",
                    "time": "Date",
                    "latitude": "Latitude",
                    "longitude": "Longitude",
                    "date_min": "Date_Min",
                    "date_max": "Date_Max",
                    "certainty_level_before": "Certainty_level_before",
                    "certainty_level_after": "Certainty_level_after",
                    "location_accuracy": "目录未提供定位精度字段",
                },
            }
        )
    return events, total, [{**receipt, "skipped_description_rows": skipped_description_rows}]


# ============================================================
# 泥石流规模（PANGAEA）
# ============================================================


def _load_debris_flow_scale(region_mode="china"):
    """PANGAEA 全球泥石流规模目录：体积/面积/成因（无坐标，只有 Area 文本地名）。"""
    rel_path = "泥石流/02_标准化表格/全球泥石流规模目录_PANGAEA_988条.csv"
    rows, total, receipt = _read_rows(rel_path)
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
    return events, total, [receipt]


# ============================================================
# 跨区域相似案例候选池（阶段 2）
# ============================================================
# 【红线】
#   1. 候选池**不进入 `events`**：events 仍是"本区/本国"口径，危险区识别、因子观测、
#      Feedback 的必需字段/时效判定都吃它。混入异区案例会把瑞士/达沃斯事件画成
#      "历史发生区"、污染本区案例数与"历史印证"逻辑。
#   2. 逐字段带 field_source，缺失置 None，**不编造**（尤其时间与坐标：达沃斯目录
#      根本没有坐标，就不填）。
#   3. 相似度只用于排序（见 case_similarity），不是概率、不进风险等级。
#   4. 来源链接不自行编造：目录未提供 URL 时只给数据集名与仓库内文件路径。

#: 候选池上限：避免把上万条案例塞进交付物（总线传输与 State 体积）。
ANALOG_CANDIDATE_LIMIT = 400

#: 灾种 → 可用候选来源。
_ANALOG_SOURCES: dict[str, tuple[str, ...]] = {
    LANDSLIDE: ("glc",),
    ROCKFALL: ("glc", "glacier_bay"),
    DEBRIS_FLOW: ("glc",),
    ICE_ROCK_SNOW_AVALANCHE: ("glc", "slf_davos", "slf_swiss"),
    GLACIAL_LAKE_OUTBURST: ("glof",),
}


def _analog_base(case_id, hazard_key: str, dataset: str, source_file: str, **fields) -> dict:
    """候选案例的统一形状（缺什么就是 None/空，不补值）。"""
    base: dict = {
        "case_id": str(case_id or ""),
        "hazard_type": hazard_key,
        "hazard_type_cn": HAZARD_CN_NAME.get(hazard_key, hazard_key),
        "time": None,
        "region": "",
        "country": "",
        "latitude": None,
        "longitude": None,
        "trigger": "",
        "trigger_raw": "",
        "magnitude": "",
        "elevation_m": None,
        "elevation_range_m": None,
        "slope_deg": None,
        "aspect_deg": None,
        "source_name": "",
        "source_link": "",
        "source_dataset": dataset,
        "source_file": source_file,
        "field_source": {},
        "is_local": False,
    }
    base.update(fields)
    return base


def _normalize_trigger(raw: str) -> str:
    """目录触发词 → 本项目触发词表；映射不到就留空（不硬凑，相似度会如实记为缺失）。"""
    from aegis.agents.hazards.data_agent.tools.historical_evidence import _TRIGGER_NORMALIZE

    text = str(raw or "").strip().lower()
    if not text or text in ("unknown", "none", "no_apparent_trigger", "other"):
        return ""
    return _TRIGGER_NORMALIZE.get(text, "")


def _load_glc_analogs(hazard_key: str):
    """NASA GLC 全球事件（同灾种）→ 归一化候选案例。

    直接读行（不经 `_map_glc_event`）：候选池要保留 `country_name` 与地点描述，
    本区事件那条映射只保留 region 一个字段。
    """
    rel_path = _GLC_CSV_MAP[hazard_key]
    rows, _total, receipt = _read_rows(rel_path)
    cases = []
    for row in rows:
        cases.append(
            _analog_base(
                row.get("event_id") or row.get("record_uid") or "",
                hazard_key,
                "NASA_GLC_global",
                rel_path,
                time=_parse_date(row.get("event_date")),
                region=str(row.get("admin_division_name") or ""),
                country=str(row.get("country_name") or ""),
                latitude=_to_float(row.get("latitude")),
                longitude=_to_float(row.get("longitude")),
                trigger=_normalize_trigger(row.get("landslide_trigger")),
                trigger_raw=str(row.get("landslide_trigger") or ""),
                magnitude=str(row.get("landslide_size") or ""),
                source_name=str(row.get("source_name") or ""),
                source_link=str(row.get("source_link") or ""),
                field_source={
                    "time": "event_date",
                    "region": "admin_division_name",
                    "country": "country_name",
                    "latitude": "latitude",
                    "longitude": "longitude",
                    "trigger_raw": "landslide_trigger",
                    "magnitude": "landslide_size",
                    "source_name": "source_name",
                    "source_link": "source_link",
                },
            )
        )
    return cases, [receipt]


def _load_glof_analogs():
    """GLOF DB V3.1 全球事件 → 候选案例（Mechanism 不是本项目触发词表，只保留原文）。"""
    rel_path = "冰湖溃决/02_标准化表格/全球冰湖溃决事件数据库_V3_1.csv"
    rows, _total, receipt = _read_rows(rel_path)
    cases = []
    for row in rows:
        cases.append(
            _analog_base(
                row.get("record_uid") or row.get("ID") or "",
                GLACIAL_LAKE_OUTBURST,
                "GLOF_DB_V3_1_global",
                rel_path,
                time=_parse_date(row.get("Date")),
                region=str(row.get("Mountain_range_Region") or ""),
                country=str(row.get("Country") or ""),
                latitude=_to_float(row.get("Latitude")),
                longitude=_to_float(row.get("Longitude")),
                trigger="",  # 溃决机理（Mechanism）不在触发词表内，不参与触发相似度
                trigger_raw=str(row.get("Mechanism") or ""),
                magnitude=f"lake_volume={row.get('Mean_Lake_Volume_VL')} (10^6 m3)",
                source_name="GLOF Database V3.1",
                field_source={
                    "time": "Date",
                    "region": "Mountain_range_Region",
                    "country": "Country",
                    "latitude": "Latitude",
                    "longitude": "Longitude",
                    "trigger_raw": "Mechanism",
                    "magnitude": "Mean_Lake_Volume_VL（单位 10⁶ m³，未换算）",
                },
            )
        )
    return cases, [receipt]


def _load_slf_davos_analogs():
    """SLF 达沃斯雪崩事件（13918 条，含高程/坡向/规模等级；**无坐标**）。"""
    rel_path = "冰岩雪崩/02_标准化表格/达沃斯雪崩事件_13918条.csv"
    rows, _total, receipt = _read_rows(rel_path)
    cases = []
    for row in rows:
        low = _to_float(row.get("min_elevation_m"))
        high = _to_float(row.get("max_elevation_m"))
        trigger_raw = str(row.get("trigger_type") or "").strip()
        cases.append(
            _analog_base(
                row.get("record_uid") or f"SLF-DAVOS-{row.get('no')}",
                ICE_ROCK_SNOW_AVALANCHE,
                "SLF_Davos_events",
                rel_path,
                time=_parse_date(row.get("date_release")),
                region="Davos",
                country="Switzerland",
                # 目录不含坐标：保持 None，不猜
                trigger="human" if trigger_raw.upper() == "HUMAN" else "",
                trigger_raw=trigger_raw,
                magnitude=f"aval_size_class={row.get('aval_size_class')}",
                elevation_m=(low + high) / 2.0 if low is not None and high is not None else None,
                elevation_range_m=[low, high] if low is not None and high is not None else None,
                aspect_deg=_to_float(row.get("aspect_degrees")),
                source_name="SLF 达沃斯雪崩事件目录",
                field_source={
                    "time": "date_release",
                    "trigger_raw": "trigger_type",
                    "magnitude": "aval_size_class",
                    "elevation_range_m": "min_elevation_m/max_elevation_m",
                    "aspect_deg": "aspect_degrees",
                    "snow_type": "snow_type",
                    "danger_level": "max.danger.corr",
                },
                snow_type=str(row.get("snow_type") or ""),
                danger_level=str(row.get("max.danger.corr") or ""),
            )
        )
    return cases, [receipt]


def _load_slf_swiss_analogs():
    """SLF 瑞士雪崩事故点（4868 条，含坐标/起始区高程/坡度/坡向/危险等级/死亡数）。"""
    rel_path = "冰岩雪崩/02_标准化表格/瑞士雪崩事故点_1970年以来.csv"
    rows, _total, receipt = _read_rows(rel_path)
    cases = []
    for row in rows:
        canton = str(row.get("canton") or "").strip()
        municipality = str(row.get("municipality") or "").strip()
        # 坡度列是**区间字符串**（如 "35_40"），不是单值：取区间中点做比对，
        # 并原样保留区间（此前 `float("40_45")` 会被 Python 当成 4045 度）。
        slope_low, slope_high = _to_float_range(row.get("start.zone.inclination"))
        slope_mid = (slope_low + slope_high) / 2.0 if slope_low is not None and slope_high is not None else None
        cases.append(
            _analog_base(
                row.get("record_uid") or row.get("avalanche.id") or "",
                ICE_ROCK_SNOW_AVALANCHE,
                "SLF_Swiss_accidents",
                rel_path,
                time=_parse_date(row.get("date")),
                region=" / ".join(part for part in (canton, municipality) if part),
                country="Switzerland",
                latitude=_to_float(row.get("start.zone.coordinates.latitude")),
                longitude=_to_float(row.get("start.zone.coordinates.longitude")),
                elevation_m=_to_float(row.get("start.zone.elevation")),
                slope_deg=slope_mid,
                aspect_deg=row.get("start.zone.slope.aspect") or None,
                magnitude=f"danger_level={row.get('forecasted.dangerlevel.rating1')}",
                source_name="SLF 瑞士雪崩事故点目录",
                field_source={
                    "time": "date",
                    "region": "canton/municipality",
                    "latitude": "start.zone.coordinates.latitude",
                    "longitude": "start.zone.coordinates.longitude",
                    "elevation_m": "start.zone.elevation",
                    "slope_deg": "start.zone.inclination（区间字符串，取中点）",
                    "slope_range_deg": "start.zone.inclination",
                    "aspect_deg": "start.zone.slope.aspect",
                    "magnitude": "forecasted.dangerlevel.rating1",
                    "fatalities": "number.dead",
                    "coordinate_precision_m": "coordinates.quality",
                },
                slope_range_deg=[slope_low, slope_high] if slope_low is not None else None,
                fatalities=_to_float(row.get("number.dead")),
                coordinate_precision_m=_to_float(row.get("coordinates.quality")),
            )
        )
    return cases, [receipt]


def _load_glacier_bay_analogs():
    """冰川湾冰川表面岩崩（69 条，含坐标/面积/长度/高程范围；**无事件时间**）。"""
    rel_path = "冰岩雪崩/02_标准化表格/冰川湾冰川表面岩崩属性_69条.csv"
    rows, _total, receipt = _read_rows(rel_path)
    cases = []
    for row in rows:
        low = _to_float(row.get("Min_Elev_m"))
        high = _to_float(row.get("Max_Elev_m"))
        cases.append(
            _analog_base(
                row.get("record_uid") or f"GLACIER-BAY-{row.get('OBJECTID')}",
                # 数据集名即"冰川表面岩崩"→ 归入崩塌危岩；文件虽放在雪崩目录下，
                # 但按灾种语义归类，不按目录位置猜。
                ROCKFALL,
                "GlacierBay_rockfalls",
                rel_path,
                time=None,  # 目录只有影像观测日期，没有事件发生时间：不填、不猜
                region=str(row.get("Name") or "Glacier Bay"),
                latitude=_to_float(row.get("Lat")),
                longitude=_to_float(row.get("Long")),
                elevation_m=(low + high) / 2.0 if low is not None and high is not None else None,
                elevation_range_m=[low, high] if low is not None and high is not None else None,
                aspect_deg=row.get("Aspect") or None,
                magnitude=f"area_km2={row.get('Area_km2')}",
                source_name="冰川湾冰川表面岩崩属性目录",
                field_source={
                    "latitude": "Lat",
                    "longitude": "Long",
                    "elevation_range_m": "Min_Elev_m/Max_Elev_m",
                    "aspect_deg": "Aspect",
                    "magnitude": "Area_km2",
                    "length_m": "length_m",
                    "height_m": "Height_m",
                },
                length_m=_to_float(row.get("length_m")),
                height_m=_to_float(row.get("Height_m")),
            )
        )
    return cases, [receipt]


_ANALOG_LOADERS = {
    "glof": _load_glof_analogs,
    "slf_davos": _load_slf_davos_analogs,
    "slf_swiss": _load_slf_swiss_analogs,
    "glacier_bay": _load_glacier_bay_analogs,
}


def _usable_feature_count(case: dict) -> int:
    """这条案例有几个可用于相似度比对的特征（缺字段就是缺，不补）。"""
    count = 0
    if str(case.get("trigger") or "").strip():
        count += 1
    if case.get("elevation_m") is not None or case.get("elevation_range_m") is not None:
        count += 1
    if case.get("slope_deg") is not None:
        count += 1
    if case.get("aspect_deg") not in (None, ""):
        count += 1
    return count


def load_analog_candidates(hazard_type: str, *, limit: int = ANALOG_CANDIDATE_LIMIT) -> dict:
    """加载跨区域相似案例候选池（**不进入 events**，不改变本区口径）。

    返回:
        {"hazard_type", "candidates", "sources", "unavailable", "pool_size", "kept",
         "limit", "cap_rule", "is_mock": False}
    """
    key = normalize_hazard_type(hazard_type)
    if not key:
        raise UnsupportedHazardError(f"灾种'{hazard_type}'未提供或无法识别")

    cases: list[dict] = []
    sources: list[dict] = []
    unavailable: list[dict] = []
    for source in _ANALOG_SOURCES.get(key, ()):
        source_cases, files = _load_glc_analogs(key) if source == "glc" else _ANALOG_LOADERS[source]()
        cases.extend(source_cases)
        for item in files:
            sources.append({"dataset": source, **item, "count": len(source_cases)})
            if item["status"] == "missing":
                unavailable.append(
                    {
                        "name": f"analog_source:{item['file']}",
                        "reason": f"跨区域案例目录文件不存在：{item['file']}（EXTRACT_ROOT={EXTRACT_ROOT}）",
                    }
                )

    # 截断规则（确定性，如实写进返回值）：先丢掉一个可比特征都没有的案例；
    # 仍超限时按"可比特征数降序 → 时间降序 → case_id"取前 limit 条。
    usable = [case for case in cases if _usable_feature_count(case) > 0]
    dropped_no_feature = len(cases) - len(usable)
    # 三次稳定排序叠出"特征数降序 → 时间降序 → case_id 升序"（单次排序做不到混合方向）。
    usable.sort(key=lambda case: str(case.get("case_id") or ""))
    usable.sort(key=lambda case: str(case.get("time") or ""), reverse=True)
    usable.sort(key=lambda case: -_usable_feature_count(case))
    kept = usable[: max(0, int(limit))]

    return {
        "hazard_type": key,
        "candidates": kept,
        "sources": sources,
        "unavailable": unavailable,
        "pool_size": len(cases),
        "dropped_without_features": dropped_no_feature,
        "kept": len(kept),
        "limit": int(limit),
        "cap_rule": "丢弃无可比特征的案例；仍超限时按（可比特征数降序, 时间降序, case_id 升序）截断",
        "is_mock": False,
    }


# ============================================================
# 对外入口
# ============================================================

#: 中文地名 → 目录里的英文写法（检索别名，不是行政区划真源）。
#:
#: 为什么需要：NASA GLC / GLOF / PANGAEA 的区域字段是**英文原文**
#: （如 `Tibet Autonomous Region`、描述里的 `Bomi, Nyingchi`），用户输入的是中文
#: （"西藏波密"）。不做这层映射，中文 region 会 100% 匹配不到、恒回 0 条——
#: 那等于过滤没接上。这张表只做"同一个地名的两种写法"，不新增任何事件、不改数值。
#: 不在表里的地名照原样匹配（多数会 0 条，如实返回，不猜）。
_REGION_ALIASES: dict[str, tuple[str, ...]] = {
    # 省 / 自治区
    "西藏": ("tibet", "xizang"),
    "西藏自治区": ("tibet", "xizang"),
    "四川": ("sichuan",),
    "云南": ("yunnan",),
    "青海": ("qinghai",),
    "甘肃": ("gansu",),
    "新疆": ("xinjiang",),
    # 藏区常见市 / 县（按目录里出现过的写法收录）
    "拉萨": ("lhasa",),
    "日喀则": ("shigatse", "xigaze"),
    "昌都": ("qamdo", "chamdo"),
    "林芝": ("nyingchi", "linzhi"),
    "山南": ("lhokha", "shannan"),
    "那曲": ("nagqu", "nagchu"),
    "阿里": ("ngari",),
    "波密": ("bomi", "bomê"),
    "墨脱": ("medog", "motuo"),
    "察隅": ("zayu", "chayu"),
    "八宿": ("baxoi", "basu"),
    "聂拉木": ("nyalam", "nyelam"),
    "樟木": ("zham", "zhangmu"),
    "定日": ("tingri",),
    "定结": ("dinggye", "dingjie"),
    "吉隆": ("gyirong", "kyirong"),
    "亚东": ("yadong",),
    "江孜": ("gyantse",),
    "当雄": ("damxung",),
    "丁青": ("dingqing", "denqen"),
    "类乌齐": ("riwoqe",),
}


def _region_tokens(region: str) -> list[str]:
    """把用户输入的区域串拆成可用于匹配的片段（含中文→目录英文写法的别名）。

    只做"从用户原话里取出可用于包含匹配的片段 + 补上目录里的对应英文写法"，
    不臆造行政区划、不扩事件、不改数值：
    例如 "西藏波密" → ["西藏波密", "西藏", "波密", "tibet", "xizang", "bomi", "bomê"]。
    匹配不到就如实返回 0 条，不回退全国目录。
    """
    text = (region or "").strip()
    if not text:
        return []
    tokens = [text]
    # 常见分隔符切分（"西藏/林芝"、"西藏、波密"、"波密县 沟道"）
    split_text = text
    for sep in ("/", "\\", "、", ",", "，", " ", "　"):
        split_text = split_text.replace(sep, "|")
    for piece in split_text.split("|"):
        piece = piece.strip()
        if len(piece) >= 2 and piece not in tokens:
            tokens.append(piece)
    # 去掉行政区划后缀做一次补充匹配（"波密县"→"波密"，"林芝市"→"林芝"）
    for suffix in ("自治州", "自治县", "地区", "市辖区", "县", "市", "区", "镇", "乡"):
        for token in list(tokens):
            if token.endswith(suffix) and len(token) - len(suffix) >= 2:
                trimmed = token[: -len(suffix)]
                if trimmed not in tokens:
                    tokens.append(trimmed)
    # 中文地名 → 目录英文写法（检索别名）。对每个片段做最长前缀命中：
    # "西藏波密" 没有整串别名，但它包含"西藏"和"波密"，两个都补进去。
    for base in list(tokens):
        for cn, aliases in _REGION_ALIASES.items():
            if cn in base:
                for alias in aliases:
                    if alias not in tokens:
                        tokens.append(alias)
    return tokens


def _match_region(event: dict, tokens: list[str]) -> bool:
    """事件的区域描述是否命中任一 token（大小写不敏感的子串包含）。

    匹配面覆盖 region（映射后的 admin/name）+ description（原始事件描述，
    常带更细的县镇名，如 "Bomi, Nyingchi"）。只做包含匹配：宁可漏匹配，
    也不把不相干的事件算成"本地"。
    """
    if not tokens:
        return True
    haystack = f"{event.get('region') or ''} {event.get('description') or ''}".lower()
    if not haystack.strip():
        return False
    return any(token.lower() in haystack for token in tokens)


def load_real_events(hazard_type: str, query_params: dict | None = None) -> dict:
    """按灾种加载真实历史事件目录，返回统一契约。

    参数:
        hazard_type: 标准键或中文名
        query_params: {"region": "西藏/林芝/波密", "time_range": "24h", "scope": "china|tibet|global"}

    【region 的真实语义】
      `region` 非空时按 **region + description 文本包含** 过滤事件（见 `_match_region`）。
      这是真实过滤，不是装饰：填"波密"只回区域/描述里含"波密"的事件，命中 0 条就回 0 条，
      **不回退到全国/全球目录**——把"本地没有记录"伪装成"有一堆记录"比空结果更危险。
      没有坐标的目录（PANGAEA 泥石流规模）无法用文本可靠定位，region 过滤时整类排除。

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
    region_raw = str(query_params.get("region") or "").strip()
    tokens = _region_tokens(region_raw)
    region_filtered = bool(tokens)

    # 研究区（阶段 18）：调用方传了就以**空间约束**为主口径；
    # 传了但解析不出来 → 不静默退化成全国目录，直接给"区域无法定位"。
    from aegis.agents.hazards.data_agent.tools.request_area import from_query_params

    study_area = from_query_params(query_params)
    region_unresolved = study_area is not None and not study_area.resolved
    spatial_mode = study_area is not None and study_area.spatial_filter_active
    # 无坐标的目录（PANGAEA 规模表）在空间口径下无法定位，整类排除并如实计数
    exclude_no_coords_catalog = region_unresolved or spatial_mode or region_filtered

    if key == GLACIAL_LAKE_OUTBURST:
        events, total, files = _load_glof(region_mode=scope)
        detail = "GLOF_Database_V3_1"
    elif key == DEBRIS_FLOW:
        # 泥石流事件点（NASA GLC）+ 规模目录（PANGAEA）合并
        events, total, files = _load_glc(key, region_mode=scope)
        scale_events, scale_total, scale_files = _load_debris_flow_scale()
        files = files + scale_files
        if exclude_no_coords_catalog:
            # PANGAEA 规模目录无坐标、Area 是国外地名，文本/空间都无法定位到中国县域：
            # 指定区域时整类排除，并把这个事实写进 note（不静默混入）。
            total += scale_total
        else:
            events += scale_events
            total += scale_total
        detail = "NASA_GLC_debris_flow + PANGAEA_debris_flow_scale"
    elif key in (LANDSLIDE, ROCKFALL, ICE_ROCK_SNOW_AVALANCHE):
        events, total, files = _load_glc(key, region_mode=scope)
        detail = "NASA_Global_Landslide_Catalog"
    else:
        raise UnsupportedHazardError(f"灾种'{hazard_type}'未提供或无法识别")

    catalog_count = len(events)
    text_matched = [event for event in events if _match_region(event, tokens)] if region_filtered else []
    no_coords_candidates = sum(1 for event in events if event.get("latitude") is None or event.get("longitude") is None)

    if region_unresolved:
        # 区域无法定位：**不猜地点、不退化成全国目录**，本轮不产出本地事件
        events = []
        filter_mode = "unresolved"
    elif spatial_mode and study_area is not None:
        events = [
            event
            for event in events
            if event.get("latitude") is not None
            and event.get("longitude") is not None
            and study_area.contains(event["latitude"], event["longitude"])
        ]
        filter_mode = "spatial"
    elif region_filtered:
        events = text_matched
        filter_mode = "text"
    else:
        filter_mode = "none"

    text_matched_outside_area = max(0, len(text_matched) - len(events)) if spatial_mode else 0

    # 目录可用性：区分"文件根本没装"与"目录里没有这个区域/这种事件"。
    catalog_status = _catalog_status(files)
    unavailable = [
        {
            "name": f"historical_catalog:{item['file']}",
            "reason": f"历史目录文件不存在：{item['file']}（EXTRACT_ROOT={EXTRACT_ROOT}）",
        }
        for item in files
        if item.get("status") == "missing"
    ]
    data_source = "catalog_missing" if catalog_status == "missing" else "historical_catalog"
    if region_unresolved:
        data_source = "region_unresolved"

    note = (
        "真实历史灾害事件目录（非实时监测）。字段映射见每个 event 的 field_source；"
        "监测矩阵字段（如降雨/位移/含水率等）目录不含，置 None 而非编造。"
        f"scope={scope}"
    )
    if filter_mode == "unresolved" and study_area is not None:
        note += (
            f"；★ 区域『{region_raw}』无法定位：{study_area.reason}。"
            "本次**不产出本地事件**，也**不退化成全国目录**——不能据此认为该区域有无历史记录。"
        )
    elif filter_mode == "spatial" and study_area is not None and study_area.shape == "bbox" and study_area.bbox:
        lon_min, lat_min, lon_max, lat_max = study_area.bbox
        note += (
            f"；已按研究区做**空间过滤**（外接矩形 {lon_min:.2f}–{lon_max:.2f}°E, "
            f"{lat_min:.2f}–{lat_max:.2f}°N，{study_area.radius_basis}；"
            f"定位精度={study_area.precision}，来源={study_area.source_name}）："
            f"区内 {len(events)} 条 / 目录候选 {catalog_count} 条。"
            f"文本匹配命中 {len(text_matched)} 条，其中 {text_matched_outside_area} 条**落在研究区外**（不计入本地）；"
            f"另有 {no_coords_candidates} 条无坐标、无法空间判定（不计入本地）。"
            "命中 0 条只表示该研究区内目录没有记录，不回退更大范围。"
        )
    elif filter_mode == "spatial" and study_area is not None:
        note += (
            f"；已按研究区做**空间过滤**（中心 {study_area.center_latitude:.4f},{study_area.center_longitude:.4f}，"
            f"半径 {study_area.radius_km} km，{study_area.radius_basis}；"
            f"定位精度={study_area.precision}，来源={study_area.source_name}）："
            f"区内 {len(events)} 条 / 目录候选 {catalog_count} 条。"
            f"文本匹配命中 {len(text_matched)} 条，其中 {text_matched_outside_area} 条**落在研究区外**（不计入本地）；"
            f"另有 {no_coords_candidates} 条无坐标、无法空间判定（不计入本地）。"
            "命中 0 条只表示该研究区内目录没有记录，不回退更大范围。"
        )
    elif filter_mode == "text":
        note += (
            f"；已按区域『{region_raw}』做文本包含过滤：命中 {len(events)}/{catalog_count} 条。"
            "⚠ 这是**文本匹配**（目录区域字段多为省级），不等于空间定位；"
            "无坐标的规模目录（PANGAEA）在此模式下列入目录总数但不出事件。"
        )
    if catalog_status == "missing":
        note += (
            "；★ 历史目录文件全部缺失（catalog_missing）：本次没有读到任何目录文件，"
            "不能据此认为『该区域无历史记录』，也不能把空结果当作目录结论使用。"
        )
    elif catalog_status == "partial":
        note += "；部分历史目录文件缺失，缺失明细见 unavailable。"
    elif catalog_status == "empty":
        note += "；历史目录文件存在但没有任何数据行。"

    return {
        "query_params": query_params,
        "total_count": len(events),
        "catalog_total_count": total,
        "region_filter": {
            "region": region_raw,
            "applied": filter_mode != "none",
            "mode": filter_mode,
            "tokens": tokens,
            "matched": len(events),
            "catalog_candidates": catalog_count,
            "text_matched": len(text_matched),
            "text_matched_outside_area": text_matched_outside_area,
            "no_coords_candidates": no_coords_candidates,
            "study_area": study_area.as_dict() if study_area is not None else None,
            "unresolved_reason": study_area.reason if region_unresolved and study_area is not None else "",
        },
        "events": events,
        "data_source": data_source,
        "data_source_detail": detail,
        "catalog_status": catalog_status,
        "catalog_files": files,
        "unavailable": unavailable,
        "is_mock": False,
        "fetch_timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "observation_note": note,
    }
