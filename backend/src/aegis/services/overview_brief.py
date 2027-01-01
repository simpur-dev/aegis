"""区域风险简报：把区划、历史画像、驻地地形、降水档案与文献方法合在一处，逐项标注依据与缺口。

每个分区只有 ready / empty / unavailable 三态；empty 只表示没有这份资料，不代表安全或无风险。
历史画像来自公路沿线普查（CC BY-NC 4.0）：先验供研判参考，不据此抬升等级；
文献只用于方法对照，不代表本县实测结论；地形只是行政中心周边窗口，不是全县范围。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from aegis.agents.hazards.literature_catalog import DOCUMENTS, PASSAGES, Passage
from aegis.domain.site import SiteProfile
from aegis.services.overview_regions import County, RegionDirectory, region_directory

_T = TypeVar("_T")
_DATA_ROOT = Path(__file__).resolve().parents[3] / "data"
_PRECIP_ROOT = _DATA_ROOT / "precip"
_TERRAIN_FILE = _DATA_ROOT / "overview" / "county_terrain.json"
TERRAIN_SCHEMA = "aegis.overview.county_terrain.v1"
_HAZARD_ORDER = ("rockfall", "debris_flow", "landslide")
_HAZARD_LABELS = {"rockfall": "崩塌", "debris_flow": "泥石流", "landslide": "滑坡"}
_ROAD_CENSUS = "sciencedb-road-census"
_ROAD_CENSUS_DISCLAIMER = "公路沿线台账统计（非全县面覆盖）；先验供研判参考，不得据此抬等级"
_MAX_LITERATURE = 4
_HAZARD_PASSAGE_TOPICS: dict[str, tuple[str, tuple[str, ...]]] = {
    "rockfall": ("general", ("崩塌调查要素",)),
    "landslide": ("general", ("滑坡调查要素",)),
    "debris_flow": ("general", ("泥石流调查要素", "泥石流流域")),
    "avalanche": ("avalanche", ("地形因素", "形成机制")),
    "lake_outburst": ("lake_outburst", ("研究方法", "坝体指标")),
}
_BASELINE_TOPICS: tuple[tuple[str, str, str | None], ...] = (
    ("general", "资料溯源", None),
    ("general", "地貌尺度", "terrain"),
    ("general", "降雨资料", "precip"),
    ("general", "隐患点来源", None),
)


class UnknownRegionError(LookupError):
    """区划目录中没有该县区。"""


class BriefSection(BaseModel, Generic[_T]):
    status: Literal["ready", "empty", "unavailable"]
    reason: str | None = None
    data: _T | None = None


class HazardCount(BaseModel):
    hazard: str
    label: str
    count: int


class HazardHistory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_events: int
    events: list[HazardCount]
    dominant_hazard: str | None = None
    peak_month: str | None = None
    peak_year: str | None = None
    potential_sites: int | None = None
    glc_landslides: int | None = None
    sources: list[str]
    surveyed_at: str | None = None
    window: str = "近 10 年（2013-01-01 起）"
    disclaimer: str = _ROAD_CENSUS_DISCLAIMER
    note: str | None = None
    zero_classified: bool = False


class ElevationStats(BaseModel):
    min: float
    max: float
    mean: float
    median: float


class SlopeStats(BaseModel):
    mean_deg: float
    median_deg: float
    p90_deg: float
    max_deg: float


class SlopeBands(BaseModel):
    lt15: float
    b15_30: float
    b30_45: float
    ge45: float


class TerrainReference(BaseModel):
    latitude: float
    longitude: float
    radius_km: float
    elevation_m: ElevationStats
    slope_deg: SlopeStats
    slope_bands: SlopeBands
    valid_cells: int
    missing_cells: int
    slope_cells: int
    tiles: list[str]
    source: str
    method: str
    window_note: str
    computed_at: str | None = None


class LiteratureReference(BaseModel):
    document: str
    title: str
    publication: str
    locator: str
    section: str
    topic: str
    application: str
    scope: Literal["reference_only"] = "reference_only"


class PrecipSummary(BaseModel):
    station_id: str
    source: str
    dataset: str
    years: list[str]
    months: int
    complete_months: int
    days: int


class BriefSource(BaseModel):
    name: str
    note: str


class RegionBrief(BaseModel):
    region_code: str
    name: str
    prefecture: str
    code_conflict: bool = False
    generated_at: datetime
    history: BriefSection[HazardHistory]
    terrain: BriefSection[TerrainReference]
    literature: BriefSection[list[LiteratureReference]]
    precip: BriefSection[PrecipSummary]
    gaps: list[str] = Field(default_factory=list)
    sources: list[BriefSource] = Field(default_factory=list)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
        return int(number) if number.is_integer() else None
    return None


def _as_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def history_from_profile(profile: SiteProfile | None) -> BriefSection[HazardHistory]:
    if profile is None:
        return BriefSection(status="empty", reason="该县区暂无历史灾害画像（数据集未覆盖或尚未导入）")
    attributes = [attribute for attribute in profile.attributes if attribute.key.startswith("history_")]
    if not attributes:
        return BriefSection(status="empty", reason="该县区画像不含历史灾害统计")
    values = {attribute.key: attribute.value for attribute in attributes}
    by_key = {attribute.key: attribute for attribute in attributes}
    counts: dict[str, int] = {}
    for key, value in values.items():
        match = re.fullmatch(r"history_([a-z_]+)_events_10y", key)
        if match and match.group(1) in _HAZARD_LABELS:
            number = _as_int(value)
            if number is not None and number > 0:
                counts[match.group(1)] = number
    total_key = "history_total_events_10y"
    total = _as_int(values.get(total_key))
    if total is None:
        total = sum(counts.values())
    zero_classified = total == 0
    events = [HazardCount(hazard=name, label=_HAZARD_LABELS[name], count=counts[name]) for name in _HAZARD_ORDER if name in counts]
    sources = sorted({attribute.source for attribute in attributes if attribute.source and attribute.source != "unknown"})
    surveyed_at = next((attribute.surveyed_at for attribute in attributes if attribute.surveyed_at), None)
    peak_keys = {"history_peak_year", "history_peak_month"}.intersection(values)
    census_time = (
        bool(peak_keys)
        and total_key in by_key
        and by_key[total_key].source == _ROAD_CENSUS
        and all(by_key[key].source == _ROAD_CENSUS for key in peak_keys)
    )
    note: str | None = None
    if census_time:
        note = "年份和月份统计包含灾种未明确的已发生记录。"
        if zero_classified:
            note = "已识别事件为 0 起，不能据此断定没有发生灾害或推断时间规律。"
    elif peak_keys and zero_classified:
        note = "原始画像有年月峰值，统计口径待核实，暂不推断时间规律。"
    disclaimer = (profile.provenance.disclaimer or "").strip() or _ROAD_CENSUS_DISCLAIMER
    history = HazardHistory(
        total_events=total,
        events=events,
        dominant_hazard=None if zero_classified else _as_text(values.get("history_dominant_hazard")),
        peak_month=None if zero_classified else _as_text(values.get("history_peak_month")),
        peak_year=None if zero_classified else _as_text(values.get("history_peak_year")),
        potential_sites=_as_int(values.get("history_potential_sites_10y")),
        glc_landslides=_as_int(values.get("history_glc_landslides")),
        sources=sources,
        surveyed_at=surveyed_at,
        disclaimer=disclaimer,
        note=note,
        zero_classified=zero_classified,
    )
    return BriefSection(status="ready", data=history)


@lru_cache(maxsize=4)
def _read_terrain(path_text: str, _stamp: tuple[int, int]) -> dict:
    document = json.loads(Path(path_text).read_text(encoding="utf-8"))
    if document.get("schema") != TERRAIN_SCHEMA or not isinstance(document.get("counties"), dict):
        raise ValueError("地形摘要格式不符")
    return document


def terrain_for(region_code: str, path: Path = _TERRAIN_FILE) -> BriefSection[TerrainReference]:
    if not path.is_file():
        return BriefSection(status="empty", reason="驻地周边地形摘要未生成。")
    try:
        stat = path.stat()
        document = _read_terrain(str(path), (stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, TypeError, KeyError):
        return BriefSection(status="unavailable", reason="驻地周边地形摘要暂不可用。")
    entry = document["counties"].get(region_code)
    if not isinstance(entry, dict):
        return BriefSection(status="empty", reason="驻地周边地形摘要未覆盖该县区。")
    try:
        center = entry["center"]
        data = TerrainReference(
            latitude=center["latitude"],
            longitude=center["longitude"],
            radius_km=entry["radius_km"],
            elevation_m=ElevationStats(**entry["elevation_m"]),
            slope_deg=SlopeStats(**entry["slope_deg"]),
            slope_bands=SlopeBands(**entry["slope_bands"]),
            valid_cells=entry["valid_cells"],
            missing_cells=entry["missing_cells"],
            slope_cells=entry["slope_cells"],
            tiles=[str(tile) for tile in entry.get("tiles", [])],
            source=str(document.get("source") or ""),
            method=str(document.get("method") or ""),
            window_note=str(document.get("window") or ""),
            computed_at=document.get("computed_at"),
        )
    except (KeyError, TypeError, ValueError):
        return BriefSection(status="unavailable", reason="驻地周边地形摘要暂不可用。")
    return BriefSection(status="ready", data=data)


def _locator(key: str, page: int) -> str:
    first = DOCUMENTS[key].first_page
    return f"PDF 第 {page} 页 · 刊页 {first + page - 1}" if first else f"转换版第 {page} 页"


def _find_passage(document: str, topic: str) -> Passage | None:
    return next((passage for passage in PASSAGES if passage.document == document and passage.topic == topic), None)


def _reference(passage: Passage) -> LiteratureReference:
    doc = DOCUMENTS[passage.document]
    return LiteratureReference(
        document=passage.document,
        title=doc.title,
        publication=doc.publication,
        locator=_locator(passage.document, passage.page),
        section=passage.section,
        topic=passage.topic,
        application=passage.application,
    )


def literature_for(hazards: list[str], *, terrain_ready: bool, precip_ready: bool) -> list[LiteratureReference]:
    chosen: list[Passage] = []
    seen: set[tuple[str, int, str]] = set()

    def add(passage: Passage | None) -> None:
        if passage is None:
            return
        key = (passage.document, passage.page, passage.topic)
        if key in seen:
            return
        seen.add(key)
        chosen.append(passage)

    for hazard in hazards:
        if len(chosen) >= _MAX_LITERATURE:
            break
        document, topics = _HAZARD_PASSAGE_TOPICS.get(hazard, ("", ()))
        for topic in topics:
            passage = _find_passage(document, topic)
            if passage is not None:
                add(passage)
                break
    for document, topic, requirement in _BASELINE_TOPICS:
        if len(chosen) >= _MAX_LITERATURE:
            break
        if requirement == "terrain" and not terrain_ready:
            continue
        if requirement == "precip" and not precip_ready:
            continue
        add(_find_passage(document, topic))
    return [_reference(passage) for passage in chosen]


def _precip_for(county: County, archive_available: bool) -> BriefSection[PrecipSummary]:
    archive = county.archive
    if archive is None:
        if not archive_available:
            return BriefSection(status="unavailable", reason="历史降水档案暂不可用。")
        return BriefSection(status="empty", reason="当前历史降水档案未覆盖该县区。")
    months = archive.months
    years = sorted({row.month[:4] for row in months})
    return BriefSection(
        status="ready",
        data=PrecipSummary(
            station_id=archive.station_id,
            source=archive.source,
            dataset=archive.dataset,
            years=years,
            months=len(months),
            complete_months=sum(row.mm is not None for row in months),
            days=sum(row.days for row in months),
        ),
    )


def region_brief(
    region_code: str,
    *,
    profile: SiteProfile | None = None,
    profile_error: bool = False,
    directory: RegionDirectory | None = None,
    precip_root: Path = _PRECIP_ROOT,
    terrain_path: Path = _TERRAIN_FILE,
) -> RegionBrief:
    catalog = directory if directory is not None else region_directory(precip_root)
    county = next((item for item in catalog.counties if item.code == region_code), None)
    if county is None:
        raise UnknownRegionError(region_code)
    if profile_error:
        history: BriefSection[HazardHistory] = BriefSection(status="unavailable", reason="历史灾害画像暂不可读。")
    else:
        history = history_from_profile(profile)
    terrain = terrain_for(region_code, terrain_path)
    hazards: list[str] = []
    if history.status == "ready" and history.data is not None:
        hazards = [item.hazard for item in sorted(history.data.events, key=lambda item: (-item.count, _HAZARD_ORDER.index(item.hazard)))]
    references = literature_for(
        hazards,
        terrain_ready=terrain.status == "ready",
        precip_ready=county.archive is not None and catalog.archive_available,
    )
    literature: BriefSection[list[LiteratureReference]] = (
        BriefSection(status="ready", data=references) if references else BriefSection(status="empty", reason="暂无适用方法参考。")
    )
    precip = _precip_for(county, catalog.archive_available)
    gaps = [section.reason for section in (history, terrain, precip) if section.status != "ready" and section.reason]
    sources = [BriefSource(name="区划目录", note=f"{catalog.source}，仅用于县区定位，不是降水观测。")]
    if precip.status == "ready" and precip.data is not None:
        sources.append(
            BriefSource(
                name="历史降水",
                note=f"{precip.data.source} 代表点最近格点日累计（{precip.data.station_id}），日值截至北京时间 20 时。",
            )
        )
    if history.status == "ready" and history.data is not None:
        sources.append(
            BriefSource(
                name="历史灾害画像",
                note="2022 年度西藏地质灾害普查数据（公路沿线，CC BY-NC 4.0，非全县面覆盖）；先验供研判参考。",
            )
        )
    if terrain.status == "ready" and terrain.data is not None:
        sources.append(BriefSource(name="驻地周边地形", note=f"{terrain.data.source}；{terrain.data.window_note}{terrain.data.method}"))
    if literature.status == "ready":
        sources.append(
            BriefSource(
                name="方法参考",
                note="本地文献索引：雪崩综述、冰湖溃决评估论文与西藏地质灾害危险性评估技术要求（试行）；仅用于方法对照。",
            )
        )
    return RegionBrief(
        region_code=county.code,
        name=county.name,
        prefecture=county.prefecture,
        code_conflict=county.code_conflict,
        generated_at=datetime.now(UTC),
        history=history,
        terrain=terrain,
        literature=literature,
        precip=precip,
        gaps=[gap for gap in gaps if gap],
        sources=sources,
    )
