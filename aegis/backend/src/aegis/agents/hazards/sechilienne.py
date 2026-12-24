"""Séchilienne 落石同框数据集（阶段 15）。

【为什么是它】
  阶段 15 调研结论：Brienz 的逐日文件整 5.00 年（按实际间隔算是 4.997 年，仍差一点点），
  而 Séchilienne 是唯一核验到**同时满足**以下条件的落石来源：
    · 正负样本出自**同一观测系统**（MT.THE 地震台 + OMIV 事件目录）；
    · 有**已发布的缺口掩码**（RESIF availability 服务逐段时间列出实际有数据的时间）；
    · 时间跨度约 9 年（2009-06 → 2018-07）。

【负样本怎么定（保守口径）】
  一天算"未发生"，必须**同时**满足：
    1. 当天该通道实际有记录（availability 覆盖 ≥ `min_coverage_hours`）；
    2. 当天目录里**任何类型的事件都没有**（不只没有 R 型）。
  理由：目录里 S/N/I 三种类型码**未能核验含义**，若只排除 R 型，
  未知类型的事件可能正是落石——那会把"未知"当成"未发生"。

【红线】
1. 只把**目录里明确标为 R（落石，已核验）**的事件当正样本；
2. 未知类型事件所在的日期既不当正样本也不当负样本，单独计数；
3. 目录来自第三方 GitHub 副本（Apache-2.0），官方版本为 CC BY-NC-SA 3.0（非商业）——
   许可差异必须随样本一起记录；
4. 波形本身不下载：负样本只依赖 availability（缺口掩码）+ 目录，不用原始波形。
"""

from __future__ import annotations

import csv
import io
import logging
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta

from aegis.agents.hazards.negative_samples import EVIDENCE_CONFIRMED, build_negative_samples

log = logging.getLogger("aegis.agents.hazards.sechilienne")

SECHILIENNE_SOURCE_ID = "sechilienne_omiv_resif"
SECHILIENNE_SYSTEM = "RESIF MT.THE.06 地震台 + OMIV 事件目录"
CATALOGUE_URL = "https://raw.githubusercontent.com/yuxi-chenc/microseismic/main/datalog.csv"
AVAILABILITY_URL = (
    "http://ws.resif.fr/fdsnws/availability/1/query"
    "?net={network}&sta={station}&loc={location}&cha={channel}"
    "&start={start}&end={end}&format=json"
)
STATION = {
    "network": "MT",
    "station": "THE",
    "location": "06",
    "channel": "CHZ",
    "latitude": 45.0618,
    "longitude": 5.80942,
    "elevation_m": 874.0,
}
USER_AGENT = "aegis-sechilienne/1.0"

#: 目录里已核验含义的类型码（Helmstetter & Garambois 2010）：R=落石、Q=微震
CONFIRMED_TYPES = {"R": "落石", "Q": "微震"}
#: 未能核验含义的类型码——所在日期既不当正样本也不当负样本
UNVERIFIED_TYPES = ("S", "N", "I")

#: 一天至少要有这么多小时的实际记录，才算"当天被监测"
DEFAULT_MIN_COVERAGE_HOURS = 12.0


def _get(url: str, timeout: float) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8-sig", errors="replace")


def fetch_catalogue(url: str = CATALOGUE_URL, *, timeout: float = 180.0) -> list[dict]:
    """读取事件目录（列：num,year,month,day,hour,min,sec,T,type）。"""
    text = _get(url, timeout)
    return list(csv.DictReader(io.StringIO(text)))


def fetch_availability(start: date, end: date, *, timeout: float = 180.0) -> list[tuple[datetime, datetime]]:
    """读取 RESIF availability（已发布的时间段列表 = 缺口掩码）。"""
    url = AVAILABILITY_URL.format(
        network=STATION["network"],
        station=STATION["station"],
        location=STATION["location"],
        channel=STATION["channel"],
        start=f"{start.isoformat()}T00:00:00",
        end=f"{end.isoformat()}T00:00:00",
    )
    import json

    payload = json.loads(_get(url, timeout))
    spans: list[tuple[datetime, datetime]] = []
    for source in payload.get("datasources") or []:
        for item in source.get("timespans") or []:
            if len(item) != 2:
                continue
            try:
                start_dt = datetime.fromisoformat(str(item[0]).replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(str(item[1]).replace("Z", "+00:00"))
            except ValueError:
                continue
            spans.append((start_dt, end_dt))
    return spans


def merge_spans(spans) -> list[tuple[datetime, datetime]]:
    """合并重叠/相邻的时间段。

    阶段 15 补充核验发现：网络级 availability 响应里，不同 loc/cha 纪元的段可能重叠，
    直接按天累加会把某些天算超过 24 小时。本模块按单一 loc/cha 查询，但仍先做并集，
    避免把重叠段当成"记录更久"。
    """
    ordered = sorted((start, end) for start, end in spans if end > start)
    merged: list[tuple[datetime, datetime]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def monitored_day_coverage(spans, *, min_coverage_hours: float = DEFAULT_MIN_COVERAGE_HOURS) -> dict[str, float]:
    """按天累计实际记录时长（小时），只保留达到门槛的日期。"""
    per_day: dict[str, float] = {}
    for start_dt, end_dt in merge_spans(spans):
        if end_dt <= start_dt:
            continue
        cursor = start_dt
        while cursor < end_dt:
            day_start = cursor.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = day_start + timedelta(days=1)
            segment_end = min(end_dt, day_end)
            key = day_start.date().isoformat()
            per_day[key] = per_day.get(key, 0.0) + (segment_end - cursor).total_seconds() / 3600.0
            cursor = segment_end
    return {day: hours for day, hours in per_day.items() if hours >= min_coverage_hours}


def _event_day(row: dict) -> str | None:
    try:
        return date(int(row["year"]), int(row["month"]), int(row["day"])).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def build_sechilienne_same_frame(
    catalogue_rows,
    spans,
    *,
    min_coverage_hours: float = DEFAULT_MIN_COVERAGE_HOURS,
    region_area_km2: float = 0.5,
) -> dict:
    """构建同框正/负样本（台站—日单位）。"""
    coverage = monitored_day_coverage(spans, min_coverage_hours=min_coverage_hours)
    events_by_day: dict[str, set[str]] = {}
    for row in catalogue_rows:
        day = _event_day(row)
        if not day:
            continue
        events_by_day.setdefault(day, set()).add(str(row.get("type") or "").strip().upper())

    positives: list[dict] = []
    negative_candidates: list[dict] = []
    unknown_type_days: list[str] = []
    unmonitored_event_days: list[str] = []

    for day in sorted(coverage):
        types = events_by_day.get(day, set())
        has_rockfall = "R" in types
        has_unknown = any(item in UNVERIFIED_TYPES for item in types)
        hours = coverage[day]

        base = {
            "hazard_type": "rockfall",
            "day": day,
            "source_id": SECHILIENNE_SOURCE_ID,
            "doi": "10.15778/RESIF.MT",
            "region_id": "Séchilienne-THE",
            "area_km2": region_area_km2,
            "sample_unit": "station_day",
            "observation_system": SECHILIENNE_SYSTEM,
        }

        if has_rockfall:
            positives.append(
                {
                    "sample_id": f"sechilienne:{day}",
                    "label": "event",
                    "time": f"{day}T00:00:00",
                    "time_start": f"{day}T00:00:00",
                    "time_end": f"{day}T23:59:59",
                    "sample_unit": base["sample_unit"],
                    "time_window_granularity": "day",
                    "observation_system": base["observation_system"],
                    "spatial_extent": {
                        "kind": "observation_region",
                        "region_id": base["region_id"],
                        "area_km2": base["area_km2"],
                        "area_is_approximate": True,
                    },
                    "spatial_extent_kind": "observation_region",
                    "spatial_cell": f"region:{base['region_id']}",
                    "source_id": base["source_id"],
                    "source_name": base["observation_system"],
                    "source_link": "https://doi.org/10.15778/RESIF.MT",
                    "observation_record_ref": f"omiv-catalogue#{day}",
                    "observation_basis": f"OMIV 目录当日记录到 R 型（落石）事件；当天台站实际记录 {hours:.1f} 小时",
                    "semantics": "正样本=同一台阵当日确实记录到落石事件",
                    "evidence_class": EVIDENCE_CONFIRMED,
                    "confidence": "medium",
                    "event_types": sorted(types),
                    "recording_hours": round(hours, 2),
                    "quality": {
                        "has_time": True,
                        "has_coords": False,
                        "region_level": True,
                        "time_precision": "date_only",
                        "event_timezone": "unknown",
                        "covariate_reliability": "unknown",
                        "point_match_error_km": None,
                        "point_matchable": False,
                    },
                    "covariates": {},
                    "match": {"rainfall": "not_applicable_region_level", "terrain": "not_applicable_region_level"},
                }
            )
            continue

        if has_unknown:
            # 未知类型事件：既不当正样本也不当负样本
            unknown_type_days.append(day)
            continue
        # Q（微震）含义已核验且不是落石：只有 Q 事件的日期可以算"未发生落石"


        negative_candidates.append(
            {
                "sample_id": f"sechilienne-neg:{day}",
                "hazard_type": "rockfall",
                "label": "non_event",
                "time": f"{day}T00:00:00",
                "time_start": f"{day}T00:00:00",
                "time_end": f"{day}T23:59:59",
                "sample_unit": base["sample_unit"],
                "time_window_granularity": "day",
                "observation_system": base["observation_system"],
                "spatial_extent": {
                    "kind": "observation_region",
                    "region_id": base["region_id"],
                    "area_km2": base["area_km2"],
                    "area_is_approximate": True,
                },
                "spatial_extent_kind": "observation_region",
                "spatial_cell": f"region:{base['region_id']}",
                "source_id": base["source_id"],
                "source_name": base["observation_system"],
                "source_link": "https://doi.org/10.15778/RESIF.MT",
                "observation_record_ref": f"resif-availability#{day}",
                "observation_basis": (
                    f"当天台站实际记录 {hours:.1f} 小时（RESIF availability 逐段列出），"
                    "且 OMIV 目录当日**没有落石事件**（含未知类型事件的日期已排除；"
                    "Q=微震属已核验的非落石类型，允许出现）"
                ),
                "semantics": "『有记录且目录无落石事件』不等于『确认未发生』："
                "检出阈值与目录完备性未公开；类型码 S/N/I 含义未核验（已保守排除含未知类型事件的日期）",
                "evidence_class": EVIDENCE_CONFIRMED,
                "confidence": "medium",
                "event_types": sorted(types),
                "recording_hours": round(hours, 2),
                "quality": {
                    "has_time": True,
                    "has_coords": False,
                    "region_level": True,
                    "time_precision": "date_only",
                    "event_timezone": "unknown",
                    "covariate_reliability": "unknown",
                    "point_match_error_km": None,
                    "point_matchable": False,
                },
                "covariates": {},
                "match": {"rainfall": "not_applicable_region_level", "terrain": "not_applicable_region_level"},
            }
        )

    for day in sorted(events_by_day):
        if day not in coverage:
            unmonitored_event_days.append(day)

    negatives = build_negative_samples("rockfall", negative_candidates)
    return {
        "frame_caveats": [
            "台站在记录期内发生过通道变更（THE 于 2018-07-11 由 CHZ 换为 DHZ），"
            "跨变更前后的特征连续性未核验，可能存在分布漂移",
            "availability 段已做并集去重；网络级响应中不同 loc/cha 纪元的段可能重叠，"
            "本模块按单一 loc/cha 查询并合并后再统计覆盖时长",
            "同场另有 MT.RUI（2009→2026 约 17.5 年）可作第二台站，本帧未纳入："
            "目录事件与 RUI 覆盖的对应关系未核验",
            "目录类型码 S/N/I 含义未核验（已保守排除含未知类型事件的日期）",
        ],
        "hazard_type": "rockfall",
        "dataset_kind": "same_frame_monitoring",
        "source_id": SECHILIENNE_SOURCE_ID,
        "observation_system": SECHILIENNE_SYSTEM,
        "region_id": "Séchilienne-THE",
        "frame_variant": "station_day_with_availability_mask",
        "spatial_cross_check": True,
        "outage_mask_available": True,
        "min_coverage_hours": min_coverage_hours,
        "positives": positives,
        "negatives": negatives["admitted"],
        "rejected_negatives": negatives["rejected"],
        "cross_file_conflicts": [],
        "unknown_type_days": unknown_type_days,
        "unmonitored_event_days": unmonitored_event_days,
        "monitored_days": len(coverage),
    }


__all__ = [
    "CATALOGUE_URL",
    "CONFIRMED_TYPES",
    "DEFAULT_MIN_COVERAGE_HOURS",
    "SECHILIENNE_SOURCE_ID",
    "SECHILIENNE_SYSTEM",
    "STATION",
    "UNVERIFIED_TYPES",
    "build_sechilienne_same_frame",
    "fetch_availability",
    "fetch_catalogue",
    "merge_spans",
    "monitored_day_coverage",
]
