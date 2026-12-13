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
        reader = csv.DictReader(fh)
        rows = [r for r in reader]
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
        "event_id": "event_id", "time": "event_date",
        "latitude": "latitude", "longitude": "longitude",
        "region": "admin_division_name",
        "trigger": "landslide_trigger", "size": "landslide_size",
        "category": "landslide_category", "fatality_count": "fatality_count",
        "injury_count": "injury_count",
        "source_name": "source_name", "source_link": "source_link",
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
        events.append({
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
                "lake_type": "Lake_type", "mechanism": "Mechanism",
                "peak_discharge": "Peak_discharge_Qp",
                "reported_fatalities": "reported_fatalities",
                "glacier_name": "Glacier", "lake_name": "Lake",
                "time": "Date", "latitude": "Latitude", "longitude": "Longitude",
            },
        })
    return events, total


# ============================================================
# 泥石流规模（PANGAEA）
# ============================================================

def _load_debris_flow_scale(region_mode="china"):
    """PANGAEA 全球泥石流规模目录：体积/面积/成因（无坐标，只有 Area 文本地名）。"""
    rows, total = _read_rows("泥石流/02_标准化表格/全球泥石流规模目录_PANGAEA_988条.csv")
    events = []
    for row in rows:
        events.append({
            "event_id": row.get("record_uid") or row.get("Debris flow ID") or "",
            "time": _parse_date(row.get("Sampling date")),
            "latitude": None, "longitude": None,
            "region": row.get("Area") or "",
            "hazard_type": DEBRIS_FLOW,
            "hazard_type_cn": HAZARD_CN_NAME[DEBRIS_FLOW],
            "debris_volume_m3": _to_float(row.get("Vol [m**3]")),
            "debris_area_m2": _to_float(row.get("Area [m**2]")),
            "origin": row.get("Origin") or "",
            "post_fire": row.get("Post-fire") or "",
            "reference": row.get("Reference") or "",
            "field_source": {
                "debris_volume_m3": "Vol [m**3]", "debris_area_m2": "Area [m**2]",
                "origin": "Origin", "post_fire": "Post-fire",
                "reference": "Reference", "region": "Area",
                "time": "Sampling date",
            },
        })
    return events, total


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

    if key == GLACIAL_LAKE_OUTBURST:
        events, total = _load_glof(region_mode=scope)
        detail = "GLOF_Database_V3_1"
    elif key == DEBRIS_FLOW:
        # 泥石流事件点（NASA GLC）+ 规模目录（PANGAEA）合并
        events, total = _load_glc(key, region_mode=scope)
        scale_events, scale_total = _load_debris_flow_scale()
        if region_filtered:
            # PANGAEA 规模目录无坐标、Area 是国外地名，文本无法定位到中国县域：
            # 指定 region 时整类排除，并把这个事实写进 note（不静默混入）。
            total += scale_total
        else:
            events += scale_events
            total += scale_total
        detail = "NASA_GLC_debris_flow + PANGAEA_debris_flow_scale"
    elif key in (LANDSLIDE, ROCKFALL, ICE_ROCK_SNOW_AVALANCHE):
        events, total = _load_glc(key, region_mode=scope)
        detail = "NASA_Global_Landslide_Catalog"
    else:
        raise UnsupportedHazardError(f"灾种'{hazard_type}'未提供或无法识别")

    catalog_count = len(events)
    if region_filtered:
        events = [event for event in events if _match_region(event, tokens)]

    note = (
        "真实历史灾害事件目录（非实时监测）。字段映射见每个 event 的 field_source；"
        "监测矩阵字段（如降雨/位移/含水率等）目录不含，置 None 而非编造。"
        f"scope={scope}"
    )
    if region_filtered:
        note += (
            f"；已按区域『{region_raw}』做文本包含过滤：命中 {len(events)}/{catalog_count} 条。"
            "无坐标的规模目录（PANGAEA）在此模式下列入目录总数但不出事件——文本无法定位县域。"
            "命中 0 条表示该区域在历史目录中没有记录，不回退全国目录。"
        )

    return {
        "query_params": query_params,
        "total_count": len(events),
        "catalog_total_count": total,
        "region_filter": {
            "region": region_raw,
            "applied": region_filtered,
            "tokens": tokens,
            "matched": len(events),
            "catalog_candidates": catalog_count,
        },
        "events": events,
        "data_source": "historical_catalog",
        "data_source_detail": detail,
        "is_mock": False,
        "fetch_timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "observation_note": note,
    }
