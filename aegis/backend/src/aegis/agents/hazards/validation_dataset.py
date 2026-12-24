"""定量模型的**标定与验证数据集**构建（阶段 12）。

【它做什么】
  从**真实历史事件目录**（NASA GLC / GLOF DB）构建每类灾害的事件样本，
  按事件时间与位置匹配环境数据（历史降雨档案、DEM 地形），并给出
  训练/验证/测试划分与**预先声明**的准入评价标准。

【红线（本模块绝不做的事）】
1. **不构造负样本**：目录里"没有记录"的区域**不等于**确认没发生灾害，
   因此一律不当作负样本；负样本缺失会直接反映在准入结论上。
2. 不编造事件标签、时间、位置或数据来源；匹配不到就如实标 `unmatched_*`。
3. 不重复复制事件来凑数量；样本不足就如实说明。
4. 不使用模拟/合成数据充当验证样本。
5. 划分优先按**时间**独立，并对测试集出现的空间格网做**清洗（purge）**，
   防止同一空间单元同时进入训练与测试。
6. 空间匹配误差按**目录自带口径**记录（`location_accuracy` / `gazeteer_distance`），
   不由项目替事件猜一个精度。

【数据来源标注】
  · 事件：NASA GLC / GLOF DB（真实历史目录，逐条带 source_name/source_link）
  · 降雨：Open-Meteo Archive API（**ERA5 再分析**，不是气象站实测；1940 年起）
  · 地形：NASA SRTM 1″ DEM（**2000 年静态高程**，与事件年份存在时间差）

【关于准入标准的声明时点】
  `ADMISSION_CRITERIA` 在本阶段**尚未构建、尚未匹配任何环境数据之前**写定；
  其中空间匹配相关的两项（`max_point_match_error_km` / `min_point_matchable_ratio`）
  是在读完目录的 `location_accuracy` 分布后、**跑任何匹配之前**补写的，
  只会让准入更严、不会更松。跑出结果后**不再调整门槛**。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.validation_dataset")

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
USER_AGENT = "aegis-validation-dataset/1.0"

#: ERA5（Open-Meteo Archive）最早可用年份；更早的事件**无法**匹配降雨，如实标注。
ERA5_START_YEAR = 1940
#: SRTM 采集年份（静态高程），用于计算与事件年份的时间差。
SRTM_EPOCH_YEAR = 2000

#: 预先声明的准入标准（**先定标准、后看结果**，跑出结果后不得调整）。
#:
#: `min_reliable_covariate_match_ratio` 是阶段 13 数据质量审查后**新增**的一条：
#: 审查发现旧口径把"定位误差 25/50km 的样本也匹配上了点值"算作匹配成功，
#: 这类匹配并不能代表事件发生处。门槛沿用同一数值，只会更严、不会更松。
ADMISSION_CRITERIA: dict = {
    "min_event_samples": 200,
    "min_test_samples": 50,
    "min_time_span_years": 5.0,
    "require_negatives": True,
    "max_leaked_spatial_cells": 0,
    "min_covariate_match_ratio": 0.8,
    "min_reliable_covariate_match_ratio": 0.8,
    "max_point_match_error_km": 10.0,
    "min_point_matchable_ratio": 0.6,
    # 阶段 14 **在任何新样本进入数据集之前**声明：
    #   · 负样本最小数量门槛——独立测试要能估计误报率，负样本太少这个估计就不稳；
    #     数值与正样本口径对称（正样本要求 200 可用 / 测试 50）。
    #   · 正负样本单位一致性——见 negative_samples.unit_consistency。
    "min_negative_samples": 200,
    "min_negative_test_samples": 50,
    # 阶段 13 新增（只会更严）：负样本必须与正样本处在同一个采样框里。
    # 接入真实负样本后发现落石负样本全在瑞士 Brienz、正样本是全球分布，
    # 两者空间完全不相交——这种数据不能用来标定任何模型。
    "min_negative_frame_overlap_ratio": 0.5,
    "metrics": {
        "event_hit_rate_min": 0.70,
        "note": "命中率只能说明阈值覆盖了已知事件；没有负样本时无法评估误报率，"
        "因此 `require_negatives` 未满足前不得准入。",
    },
}


class DatasetError(Exception):
    """数据集构建失败：message 直接作为失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def dataset_dir() -> Path:
    return Path(_env("AEGIS_VALIDATION_DATA_DIR", "data/validation"))


def _normalize_hazard(hazard_type: str) -> str:
    from aegis.agents.hazards.hazard_registry import normalize_hazard_type

    return normalize_hazard_type(hazard_type) or str(hazard_type or "")


def _parse_time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _spatial_cell(latitude: float, longitude: float, cell_deg: float = 1.0) -> str:
    return f"{math.floor(latitude / cell_deg) * cell_deg:.0f}_{math.floor(longitude / cell_deg) * cell_deg:.0f}"


def _accuracy_km(raw) -> float | None:
    """目录的 `location_accuracy`（`exact` / `5km` / `unknown` / 空）→ 公里；无法判定 → None。"""
    text = str(raw or "").strip().lower()
    if not text or text == "unknown":
        return None
    if text == "exact":
        return 0.0
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*km", text)
    return float(match.group(1)) if match else None


def _point_match_error_km(quality: dict) -> float | None:
    """点匹配误差口径：优先取目录定位精度，其次取地名库距离；都没有 → None（不可判定）。"""
    candidates = [quality.get("spatial_accuracy_km"), quality.get("gazeteer_distance_km")]
    known = [float(value) for value in candidates if isinstance(value, (int, float))]
    return max(known) if known else None


def elapsed_years(samples) -> tuple[float, str | None, str | None]:
    """时间跨度（年）= **最早样本到最晚样本的实际间隔**（天 / 365.25）。

    【为什么不用年份相减】阶段 15 发现旧算法用 `max(年份) - min(年份)`，会把
    2018-01-01 → 2022-12-31 这种**整 5 年**的跨度算成 4 年。这是实现缺陷，不是门槛问题；
    修正后门槛本身（≥5 年）不变。
    """
    times = sorted(str(item.get("time")) for item in samples or [] if item.get("time"))
    if not times:
        return 0.0, None, None
    if len(times) == 1:
        return 0.0, times[0], times[0]
    start, end = _parse_time(times[0]), _parse_time(times[-1])
    if start is None or end is None:
        return 0.0, times[0], times[-1]
    return round((end - start).days / 365.25, 3), times[0], times[-1]


def _reliability_tier(error_km: float | None) -> str:
    """点值协变量（降雨/地形）的可信度分级。

    · high   —— 定位误差 ≤ 1 km：点值基本能代表事件发生处；
    · medium —— ≤ 10 km：点值只能代表"该点一带"；
    · low    —— > 10 km：点值与事件发生处关系很弱；
    · unknown —— 目录没给精度：不可判定，按不可靠处理。
    """
    if error_km is None:
        return "unknown"
    if error_km <= 1.0:
        return "high"
    if error_km <= ADMISSION_CRITERIA["max_point_match_error_km"]:
        return "medium"
    return "low"


def negative_event_conflicts(dataset: dict, negatives: list[dict], *, radius_km: float = 50.0) -> list[dict]:
    """负样本与事件目录的一致性核对（区域级负样本专用）。

    区域级负样本说"该区域当天未记录到事件"；如果事件目录里当天、该区域附近恰有事件，
    两者就矛盾——必须报出来，不能悄悄留着。区域中心点是**近似值**，只用于这项核对。
    """
    from aegis.agents.hazards.negative_ingest import REGION_CENTERS

    events = [
        sample
        for sample in dataset.get("samples") or []
        if sample["quality"]["has_coords"] and sample["quality"]["has_time"]
    ]
    conflicts: list[dict] = []
    for negative in negatives:
        extent = negative.get("spatial_extent") or {}
        center = REGION_CENTERS.get(str(extent.get("region_id") or ""))
        if center is None:
            continue
        day = str(negative.get("time_start") or "")[:10]
        for event in events:
            if str(event.get("time") or "")[:10] != day:
                continue
            latitude, longitude = float(event["latitude"]), float(event["longitude"])
            distance = math.hypot(
                (latitude - center[0]) * 111.0,
                (longitude - center[1]) * 111.0 * math.cos(math.radians(center[0])),
            )
            if distance <= radius_km:
                conflicts.append(
                    {
                        "negative_ref": negative.get("observation_record_ref"),
                        "event_id": event.get("event_id"),
                        "event_time": event.get("time"),
                        "distance_km": round(distance, 1),
                    }
                )
    return conflicts


def negative_frame_overlap(dataset: dict, negatives: list[dict], *, radius_km: float = 50.0) -> dict:
    """负样本与正样本是否处在**同一个采样框**里（阶段 13 新增的诚实性检查）。

    阶段 13 接入真实负样本后发现：落石负样本全部来自瑞士 Brienz 一个场地，
    而正样本（NASA GLC）是全球分布——两者**空间上完全不相交**。
    拿这种数据去标定，等于用一个场地教模型判断全球，指标再好看也没有意义。
    这里统计"负样本所在区域 50 km 内是否存在正样本"，比例过低即判为采样框不匹配。
    """
    from aegis.agents.hazards.negative_ingest import REGION_CENTERS

    def _coords(sample: dict) -> tuple[float, float] | None:
        """坐标可能在样本顶层（目录事件），也可能在 spatial_extent 里（同框样本）。"""
        extent = sample.get("spatial_extent") or {}
        for latitude, longitude in (
            (sample.get("latitude"), sample.get("longitude")),
            (extent.get("latitude"), extent.get("longitude")),
        ):
            if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
                return float(latitude), float(longitude)
        return None

    positive_points = [
        point
        for point in (_coords(sample) for sample in dataset.get("samples") or [])
        if point is not None
    ]
    # 区域级正样本没有点位坐标：按区域标识比对（同区域即同框）
    positive_regions = {
        str((s.get("spatial_extent") or {}).get("region_id") or "")
        for s in dataset.get("samples") or []
        if (s.get("spatial_extent") or {}).get("region_id")
    }

    def _near_any(latitude: float, longitude: float) -> bool:
        for plat, plon in positive_points:
            if math.hypot(
                (latitude - plat) * 111.0,
                (longitude - plon) * 111.0 * math.cos(math.radians(plat)),
            ) <= radius_km:
                return True
        return False

    total = 0
    overlapping = 0
    unknown_center = 0
    for negative in negatives:
        total += 1
        extent = negative.get("spatial_extent") or {}
        region_id = str(extent.get("region_id") or "")
        if region_id and region_id in positive_regions:
            overlapping += 1
            continue
        latitude = extent.get("latitude")
        longitude = extent.get("longitude")
        if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
            center = (float(latitude), float(longitude))
        else:
            center = REGION_CENTERS.get(str(extent.get("region_id") or ""))
        if center is None:
            # 区域中心未知 → 不假装它在采样框里
            unknown_center += 1
            continue
        if _near_any(center[0], center[1]):
            overlapping += 1

    return {
        "negatives_total": total,
        "negatives_overlapping": overlapping,
        "negatives_unknown_center": unknown_center,
        "overlap_ratio": round(overlapping / total, 4) if total else None,
        "radius_km": radius_km,
    }


def _time_uncertainty_days(event: dict, parsed: datetime | None, time_precision: str) -> float | None:
    """事件时间的可量化不确定度（天）。

    目录自带 Date_Min/Date_Max（GLOF）时用目录口径；否则按"只有日精度"记 1 天。
    事件时刻的时区目录未提供，另在样本上标 `event_timezone="unknown"`——
    因此实际错位可能再多 ±1 天，这一点不并进数字里充数。
    """
    lower, upper = _parse_time(event.get("date_min")), _parse_time(event.get("date_max"))
    if lower is not None and upper is not None and upper >= lower:
        return float((upper - lower).days)
    if parsed is None:
        return None
    return 1.0 if time_precision == "date_only" else 0.0


def build_event_samples(hazard_type: str, *, scope: str = "china", limit: int | None = None) -> dict:
    """从真实历史目录构建事件样本（**只有事件，不含负样本**）。"""
    from aegis.agents.hazards.data_agent.tools.real_data_source import load_real_events

    key = _normalize_hazard(hazard_type)
    result = load_real_events(key, {"scope": scope, "region": ""})
    events = result.get("events") or []
    if limit is not None:
        events = events[: max(0, int(limit))]
    detail = str(result.get("data_source_detail") or "")

    samples: list[dict] = []
    for index, event in enumerate(events):
        latitude, longitude = event.get("latitude"), event.get("longitude")
        time_value = event.get("time")
        parsed = _parse_time(time_value)
        has_coords = isinstance(latitude, (int, float)) and isinstance(longitude, (int, float))
        accuracy_km = _accuracy_km(event.get("location_accuracy"))
        gazeteer_km = event.get("gazeteer_distance")
        time_precision = "date_only" if not str(event.get("event_time") or "").strip() else "datetime"
        quality = {
            "has_time": parsed is not None,
            "has_coords": has_coords,
            # 目录的 event_time 基本为空 → 实际只有"日"精度，降雨窗口只能按事件日对齐
            "time_precision": time_precision,
            "location_accuracy": event.get("location_accuracy") or None,
            "location_accuracy_status": (
                event.get("location_accuracy_status")
                or ("provided_by_catalog" if accuracy_km is not None else "unknown_or_not_provided")
            ),
            "spatial_accuracy_km": accuracy_km,
            "gazeteer_distance_km": gazeteer_km if isinstance(gazeteer_km, (int, float)) else None,
            # 目录没给事件时刻的时区：如实标 unknown，不假定 UTC
            "event_timezone": "unknown",
            "time_uncertainty_days": _time_uncertainty_days(event, parsed, time_precision),
            "date_min": event.get("date_min"),
            "date_max": event.get("date_max"),
        }
        error_km = _point_match_error_km(quality)
        quality["point_match_error_km"] = error_km
        quality["point_matchable"] = bool(error_km is not None and error_km <= ADMISSION_CRITERIA["max_point_match_error_km"])
        quality["covariate_reliability"] = _reliability_tier(error_km)

        samples.append(
            {
                "sample_id": f"{key}:{event.get('event_id') or index}",
                "hazard_type": key,
                "label": "event",
                "event_id": event.get("event_id"),
                "time": time_value,
                "latitude": latitude if has_coords else None,
                "longitude": longitude if has_coords else None,
                "region": event.get("region"),
                "trigger": event.get("trigger"),
                "size": event.get("size"),
                "fatality_count": event.get("fatality_count"),
                # 来源可追溯：目录逐条带 source_name/source_link；目录本身没给逐条来源的
                # （如 GLOF DB）只回落到**数据集名**，不编造链接。
                "source_name": str(event.get("source_name") or "") or detail,
                "source_link": str(event.get("source_link") or ""),
                "spatial_cell": _spatial_cell(latitude, longitude) if has_coords else None,
                # 单位口径（阶段 14）：正负样本必须能在同一口径上比较
                "sample_unit": "point_event",
                "time_window_granularity": "day" if time_precision == "date_only" else "hour",
                "observation_system": detail,
                "spatial_extent_kind": "point_radius",
                "quality": quality,
                "covariates": {},
                "match": {"rainfall": "not_requested", "terrain": "not_requested"},
            }
        )

    usable = [s for s in samples if s["quality"]["has_time"] and s["quality"]["has_coords"]]
    years = sorted({_parse_time(s["time"]).year for s in usable if _parse_time(s["time"])})
    from aegis.agents.hazards.negative_samples import (
        load_negative_samples,
        negative_availability,
        unit_consistency,
    )

    negatives = negative_availability(key)
    loaded_negatives = load_negative_samples(key)
    conflicts = negative_event_conflicts({"samples": samples}, loaded_negatives.get("admitted") or [])
    if conflicts:
        # 负样本与事件目录自相矛盾时**先关门**：不得一边报矛盾一边当作可用负样本
        negatives = dict(negatives)
        negatives["negatives_available"] = False
        negatives["reason"] = (
            f"负样本与事件目录存在 {len(conflicts)} 处矛盾（同一区域同一天既有未发生记录又有事件），"
            "需人工核查后才能使用"
        )
    uncertainties = sorted(
        s["quality"]["time_uncertainty_days"] for s in usable if isinstance(s["quality"]["time_uncertainty_days"], (int, float))
    )
    summary = {
        "event_samples": len(samples),
        "usable_samples": len(usable),
        "missing_time": sum(1 for s in samples if not s["quality"]["has_time"]),
        "missing_coords": sum(1 for s in samples if not s["quality"]["has_coords"]),
        "point_matchable_samples": sum(1 for s in usable if s["quality"]["point_matchable"]),
        "point_match_unknown_samples": sum(1 for s in usable if s["quality"]["point_match_error_km"] is None),
        "reliability_high_samples": sum(1 for s in usable if s["quality"]["covariate_reliability"] == "high"),
        "reliability_medium_samples": sum(1 for s in usable if s["quality"]["covariate_reliability"] == "medium"),
        "reliability_low_samples": sum(1 for s in usable if s["quality"]["covariate_reliability"] == "low"),
        "reliability_unknown_samples": sum(1 for s in usable if s["quality"]["covariate_reliability"] == "unknown"),
        "samples_with_catalog_date_range": sum(1 for s in usable if s["quality"]["date_min"] and s["quality"]["date_max"]),
        "time_uncertainty_days_median": uncertainties[len(uncertainties) // 2] if uncertainties else None,
        "time_uncertainty_days_max": uncertainties[-1] if uncertainties else None,
        "time_span_years": elapsed_years(usable)[0],
        "time_span_start": elapsed_years(usable)[1],
        "time_span_end": elapsed_years(usable)[2],
        "time_span_definition": "最早样本到最晚样本的实际间隔（天 / 365.25）",
        "year_range": [min(years), max(years)] if years else [],
        "distinct_spatial_cells": len({s["spatial_cell"] for s in usable if s["spatial_cell"]}),
        # 负样本一律来自 negative_samples 模块的**逐条校验结果**，不在这里构造
        "negatives_available": negatives["negatives_available"],
        "admitted_negative_samples": negatives["admitted_negative_samples"],
        "negative_source_candidates": negatives["candidate_source_count"],
        "negatives_reason": negatives["reason"],
        "negative_sources": negatives["sources"],
        "negative_event_conflicts": len(conflicts),
        "negative_event_conflict_detail": conflicts[:10],
        "negative_frame_overlap": negative_frame_overlap(
            {"samples": samples}, loaded_negatives.get("admitted") or []
        ),
        # 阶段 14：负样本划分与正负样本单位一致性（预先声明的两项标准要用）
        "negative_split": split_negative_samples(loaded_negatives.get("admitted") or []),
        "unit_consistency": unit_consistency(samples, loaded_negatives.get("admitted") or []),
    }
    return {
        "hazard_type": key,
        "scope": scope,
        "source": detail,
        "catalog_status": result.get("catalog_status"),
        # 目录来源自报是否 mock：验证样本只接受真实目录，mock 一律不得进数据集
        "catalog_is_mock": bool(result.get("is_mock")),
        "catalog_files": result.get("catalog_files"),
        "built_at": datetime.now(UTC).isoformat(),
        "samples": samples,
        "summary": summary,
    }


def _fetch_archive_precipitation(latitude: float, longitude: float, start: str, end: str, timeout: float = 30.0) -> dict:
    query = urllib.parse.urlencode(
        {
            "latitude": f"{latitude:.4f}",
            "longitude": f"{longitude:.4f}",
            "start_date": start,
            "end_date": end,
            "hourly": "precipitation",
            "timezone": "UTC",
        }
    )
    request = urllib.request.Request(f"{ARCHIVE_URL}?{query}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def enrich_rainfall(dataset: dict, *, max_samples: int = 50, pause_seconds: float = 0.0) -> dict:
    """为事件样本匹配**事件日 + 前 72 小时**的历史降雨（ERA5 再分析，非实测）。

    只处理前 `max_samples` 个可用样本（避免触发上游限流）；其余标 `skipped_cap`。
    """
    attempted = matched = skipped = before_era5 = 0
    for sample in dataset.get("samples") or []:
        if attempted >= max_samples:
            sample["match"]["rainfall"] = "skipped_cap"
            skipped += 1
            continue
        parsed = _parse_time(sample.get("time"))
        if parsed is None or not sample["quality"]["has_coords"]:
            sample["match"]["rainfall"] = "unmatched_missing_time_or_coords"
            continue
        if parsed.year < ERA5_START_YEAR:
            sample["match"]["rainfall"] = f"unmatched_before_era5_start({ERA5_START_YEAR})"
            before_era5 += 1
            continue

        attempted += 1
        end = parsed.date()
        start = end - timedelta(days=3)
        try:
            payload = _fetch_archive_precipitation(
                float(sample["latitude"]), float(sample["longitude"]), start.isoformat(), end.isoformat()
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            sample["match"]["rainfall"] = f"unmatched_error:{type(exc).__name__}"
            continue
        hourly = (payload.get("hourly") or {}).get("precipitation") or []
        values = [float(v) for v in hourly if isinstance(v, (int, float))]
        if not values:
            sample["match"]["rainfall"] = "unmatched_no_values"
            continue

        rolling_24h = [sum(values[i : i + 24]) for i in range(max(1, len(values) - 23))]
        sample["covariates"].update(
            {
                "rainfall_sum_24h_mm": round(sum(values[-24:]), 2),
                "rainfall_sum_72h_mm": round(sum(values[-72:]), 2),
                "rainfall_max_hourly_mm": round(max(values[-72:]), 2),
                # 事件时刻与时区都未知 → 事件日窗口可能整体偏早/偏晚一天。
                # 额外给出"窗口内任意连续 24h 的最大值"作为敏感性对照：
                # 它不修正错位，只是让"错位是否会让雨量被系统性低估"可以被检查。
                "rainfall_max_rolling_24h_mm": round(max(rolling_24h), 2),
                "rainfall_event_day_window_mm": round(sum(values[-24:]), 2),
                "rainfall_window_start": start.isoformat(),
                "rainfall_window_end": end.isoformat(),
                "rainfall_data_kind": "era5_reanalysis",
                "rainfall_is_station_observation": False,
                # 事件时刻未知时，24h 窗口只能对齐到事件日整天：如实写明这个 ±1 天的不确定性
                "rainfall_alignment": (
                    "event_day_utc（事件时刻与时区未知，24h 窗口=事件日 00:00–23:00 UTC，存在约 ±1 天错位）"
                    if sample["quality"]["time_precision"] == "date_only"
                    else "event_hour_utc"
                ),
                "rainfall_event_timezone": sample["quality"]["event_timezone"],
                "rainfall_point_match_error_km": sample["quality"]["point_match_error_km"],
                "rainfall_reliability": sample["quality"]["covariate_reliability"],
            }
        )
        sample["match"]["rainfall"] = "matched"
        matched += 1
        if pause_seconds:
            time.sleep(pause_seconds)

    summary = dataset["summary"]
    summary["rainfall_attempted"] = attempted
    summary["rainfall_matched"] = matched
    summary["rainfall_matched_reliable"] = sum(
        1
        for s in dataset.get("samples") or []
        if s["match"]["rainfall"] == "matched" and s["quality"]["covariate_reliability"] in ("high", "medium")
    )
    summary["rainfall_skipped_cap"] = skipped
    summary["rainfall_before_era5_start"] = before_era5
    summary.update(rainfall_window_diagnostics(dataset))
    return dataset


def rainfall_window_diagnostics(dataset: dict) -> dict:
    """时间错位的量化披露（可对已落盘数据集重算，不必重新联网）。

    事件时刻与时区未知时，"事件日窗口"会系统性偏低：这里统计"窗口内最大连续 24h"
    比"事件日窗口"高 1.5 倍以上的样本数，以及两者比值的中位数。
    """
    ratios: list[float] = []
    exceeded = 0
    for sample in dataset.get("samples") or []:
        if sample.get("match", {}).get("rainfall") != "matched":
            continue
        event_day = (sample.get("covariates") or {}).get("rainfall_sum_24h_mm")
        rolling = (sample.get("covariates") or {}).get("rainfall_max_rolling_24h_mm")
        if not isinstance(event_day, (int, float)) or not isinstance(rolling, (int, float)):
            continue
        if rolling > event_day * 1.5:
            exceeded += 1
        if event_day > 0:
            ratios.append(rolling / event_day)
    ratios.sort()
    return {
        "rainfall_rolling_exceeds_event_day_count": exceeded,
        "rainfall_rolling_vs_event_day_ratio_median": ratios[len(ratios) // 2] if ratios else None,
    }


def enrich_terrain(dataset: dict, *, max_samples: int = 20, radius_km: float = 1.0) -> dict:
    """为事件样本匹配 SRTM 地形（事件点高程 + 窗口平均坡度）。

    【口径】窗口是**事件点周边固定半径**，不是灾害范围；SRTM 是 2000 年静态高程，
    与事件年份的时间差如实记录。定位精度差于窗口半径的样本，坡度只代表"该点一带"，
    不代表真实物源区——由 `point_match_error_km` 披露。
    """
    from aegis.agents.hazards.data_agent.tools import terrain_dem

    attempted = matched = skipped = 0
    for sample in dataset.get("samples") or []:
        if attempted >= max_samples:
            sample["match"]["terrain"] = "skipped_cap"
            skipped += 1
            continue
        if not sample["quality"]["has_coords"] or not sample["quality"]["has_time"]:
            sample["match"]["terrain"] = "unmatched_missing_time_or_coords"
            continue

        attempted += 1
        try:
            sub = terrain_dem.fetch_dem(float(sample["latitude"]), float(sample["longitude"]), radius_km)
            from aegis.agents.hazards.data_agent.tools.terrain_analysis import slope_aspect

            _, _, stats = slope_aspect(sub)
        except Exception as exc:  # 地形取数失败如实记录，不阻断数据集构建
            sample["match"]["terrain"] = f"unmatched_error:{type(exc).__name__}"
            continue

        center = sub.value(sub.height // 2, sub.width // 2)
        event_year = _parse_time(sample["time"]).year
        sample["covariates"].update(
            {
                "elevation_m": int(center) if sub.valid(center) else None,
                "slope_mean_deg": stats.get("mean_deg"),
                "slope_median_deg": stats.get("median_deg"),
                "slope_p90_deg": stats.get("p90_deg"),
                "terrain_window_radius_km": radius_km,
                "terrain_valid_cells": stats.get("valid_cells"),
                "terrain_coverage": round(float(sub.coverage), 4),
                "terrain_tile": sub.info.name,
                "terrain_data_kind": "srtm_dem_static",
                "terrain_epoch_year": SRTM_EPOCH_YEAR,
                "terrain_time_mismatch_years": event_year - SRTM_EPOCH_YEAR,
                "terrain_point_match_error_km": sample["quality"]["point_match_error_km"],
                "terrain_reliability": sample["quality"]["covariate_reliability"],
            }
        )
        sample["match"]["terrain"] = "matched"
        matched += 1

    summary = dataset["summary"]
    summary["terrain_attempted"] = attempted
    summary["terrain_matched"] = matched
    summary["terrain_matched_reliable"] = sum(
        1
        for s in dataset.get("samples") or []
        if s["match"]["terrain"] == "matched" and s["quality"]["covariate_reliability"] in ("high", "medium")
    )
    summary["terrain_skipped_cap"] = skipped
    return dataset


def split_samples(
    dataset: dict,
    *,
    val_fraction: float = 0.2,
    test_fraction: float = 0.2,
    strategy: str = "time",
    key: str = "split",
) -> dict:
    """划分训练/验证/测试，两种防泄漏策略二选一。

    - `time`（默认）：按事件时间排序后切分，再把训练/验证集中与测试集同处一个 1° 空间格网
      的样本**剔除**（purge）。时间上独立，但空间复发严重时会损失不少训练样本。
    - `spatial`：按 1° 空间格网整组划分（同一格网只进一个集合），不丢样本、空间完全独立，
      但训练/测试之间存在时间重叠。

    两种策略都保证 `leaked_spatial_cells == 0`。

    `key` 指定结果写在数据集的哪个键下（默认 `split`），便于同时留一份备选划分。
    """
    usable = [
        sample
        for sample in dataset.get("samples") or []
        if sample["quality"]["has_time"]
        and (sample["quality"]["has_coords"] or sample["quality"].get("region_level"))
    ]
    usable.sort(key=lambda s: str(s.get("time")))
    total = len(usable)
    region_level = bool((dataset.get("summary") or {}).get("region_level"))

    if region_level:
        # 单一监测区域：空间清洗会把训练集清空（所有样本同格），
        # 而且同场地的时间序列**本来就不可能**空间独立——只能做时间独立切分，并如实标注。
        n_test = int(total * test_fraction)
        n_val = int(total * val_fraction)
        test = usable[total - n_test :] if n_test else []
        validation = usable[total - n_test - n_val : total - n_test] if n_val else []
        train = usable[: total - n_test - n_val]
        dataset[key] = {
            "strategy": "time_ordered_split_single_region",
            "train": [s["sample_id"] for s in train],
            "validation": [s["sample_id"] for s in validation],
            "test": [s["sample_id"] for s in test],
            "purged": [],
            "purged_count": 0,
            "leaked_spatial_cells": None,
            "spatial_independence": "not_applicable_single_region",
            "note": "单一监测区域：所有样本同处一个区域，空间独立在物理上不可能；"
            "这里只保证时间独立（训练集早于验证集早于测试集）。",
        }
        return dataset
    if total == 0:
        dataset[key] = {
            "strategy": f"{strategy}_split",
            "train": [],
            "validation": [],
            "test": [],
            "purged": [],
            "purged_count": 0,
            "leaked_spatial_cells": 0,
        }
        return dataset

    if strategy == "cell_time":
        # 阶段 13 审查发现：时间切分 + 空间清洗会**成片丢掉复发热点**（实测滑坡清洗掉的
        # 样本密度是训练集的 5 倍）。这里按格网整组划分，再按"格网内事件的中位时间"排序，
        # 让活跃期靠后的格网进测试集：不丢样本、无空间泄漏，时间上近似独立。
        grouped: dict[str, list[dict]] = {}
        for sample in usable:
            cell = sample.get("spatial_cell")
            if cell:
                grouped.setdefault(cell, []).append(sample)

        def _cell_time(items: list[dict]) -> str:
            times = sorted(str(item.get("time")) for item in items if item.get("time"))
            return times[len(times) // 2] if times else ""

        ordered_cells = sorted(grouped, key=lambda cell: _cell_time(grouped[cell]))
        n_test_cells = max(1, int(len(ordered_cells) * test_fraction)) if len(ordered_cells) >= 3 else 0
        n_val_cells = max(1, int(len(ordered_cells) * val_fraction)) if len(ordered_cells) >= 3 else 0
        test_cells = set(ordered_cells[len(ordered_cells) - n_test_cells :]) if n_test_cells else set()
        val_cells = (
            set(ordered_cells[len(ordered_cells) - n_test_cells - n_val_cells : len(ordered_cells) - n_test_cells])
            if n_val_cells
            else set()
        )
        test = [s for cell in test_cells for s in grouped[cell]]
        validation = [s for cell in val_cells for s in grouped[cell]]
        train = [s for cell in ordered_cells if cell not in test_cells | val_cells for s in grouped[cell]]
        dataset[key] = {
            "strategy": "cell_group_split_ordered_by_cell_time",
            "train": [s["sample_id"] for s in train],
            "validation": [s["sample_id"] for s in validation],
            "test": [s["sample_id"] for s in test],
            "purged": [],
            "purged_count": 0,
            "leaked_spatial_cells": len({s["spatial_cell"] for s in train + validation if s.get("spatial_cell")} & test_cells),
            "note": "按 1° 格网整组划分（不丢样本），格网按其中位事件时间排序后切分；"
            "空间完全独立，时间近似独立（格网内事件可跨时段，故各集合的时间区间会重叠）。",
        }
        return dataset

    if strategy == "spatial":
        cells = sorted({s["spatial_cell"] for s in usable if s.get("spatial_cell")})
        n_test_cells = max(1, int(len(cells) * test_fraction)) if len(cells) >= 3 else 0
        n_val_cells = max(1, int(len(cells) * val_fraction)) if len(cells) >= 3 else 0
        test_cells = set(cells[len(cells) - n_test_cells :]) if n_test_cells else set()
        val_cells = set(cells[len(cells) - n_test_cells - n_val_cells : len(cells) - n_test_cells]) if n_val_cells else set()
        test = [s for s in usable if s.get("spatial_cell") in test_cells]
        validation = [s for s in usable if s.get("spatial_cell") in val_cells]
        train = [s for s in usable if s.get("spatial_cell") not in test_cells | val_cells]
        dataset[key] = {
            "strategy": "spatial_group_split",
            "train": [s["sample_id"] for s in train],
            "validation": [s["sample_id"] for s in validation],
            "test": [s["sample_id"] for s in test],
            "purged": [],
            "purged_count": 0,
            "leaked_spatial_cells": len(
                {s["spatial_cell"] for s in train + validation if s.get("spatial_cell")} & test_cells
            ),
            "note": "按 1° 空间格网整组划分：同一格网的全部事件只进一个集合，训练/测试空间完全独立。",
        }
        return dataset

    n_test = int(total * test_fraction)
    n_val = int(total * val_fraction)
    test = usable[total - n_test :] if n_test else []
    validation = usable[total - n_test - n_val : total - n_test] if n_val else []
    train = usable[: total - n_test - n_val]

    test_cells = {s["spatial_cell"] for s in test if s.get("spatial_cell")}
    purged = [s for s in train + validation if s.get("spatial_cell") in test_cells]
    train = [s for s in train if s.get("spatial_cell") not in test_cells]
    validation = [s for s in validation if s.get("spatial_cell") not in test_cells]

    dataset[key] = {
        "strategy": "time_ordered_split_with_spatial_purge",
        "train": [s["sample_id"] for s in train],
        "validation": [s["sample_id"] for s in validation],
        "test": [s["sample_id"] for s in test],
        "purged": [s["sample_id"] for s in purged],
        # 清洗后训练/验证集与测试集不再共享任何 1° 格网
        "leaked_spatial_cells": len(test_cells & {s["spatial_cell"] for s in train + validation if s.get("spatial_cell")}),
        "purged_count": len(purged),
        "note": "按事件时间排序后切分；训练/验证集中与测试集同处一个 1° 空间格网的样本被剔除，"
        "防止同一空间单元同时出现在训练与测试。",
    }
    return dataset


def split_diagnostics(dataset: dict, *, key: str = "split") -> dict:
    """划分质量诊断：清洗损失、格网分布与代表性偏差。

    1° 格网清洗的代价是"把复发格网整格剔除"，这会让训练集偏向**事件密度低**的格网。
    这里把损失比例与训练/测试的格网密度摆出来，供使用方判断这份划分能不能用。
    """
    split = dataset.get(key) or {}
    by_id = {s["sample_id"]: s for s in (dataset.get("samples") or [])}

    def _stats(ids) -> dict:
        samples = [by_id[i] for i in ids if i in by_id]
        cells = {s["spatial_cell"] for s in samples if s.get("spatial_cell")}
        times = sorted(str(s.get("time")) for s in samples if s.get("time"))
        return {
            "samples": len(samples),
            "cells": len(cells),
            "samples_per_cell": round(len(samples) / len(cells), 2) if cells else None,
            "time_start": times[0] if times else None,
            "time_end": times[-1] if times else None,
        }

    train = _stats(split.get("train") or [])
    test = _stats(split.get("test") or [])
    purged = _stats(split.get("purged") or [])
    total = train["samples"] + test["samples"] + purged["samples"] + _stats(split.get("validation") or [])["samples"]
    purged_fraction = round(purged["samples"] / total, 4) if total else 0.0

    # 被清洗掉的样本密度 vs 训练集密度：密度差得越多，说明丢掉的越是复发热点
    density_ratio = None
    if purged["samples_per_cell"] and train["samples_per_cell"]:
        density_ratio = round(purged["samples_per_cell"] / train["samples_per_cell"], 2)

    bias_note = ""
    if purged_fraction >= 0.3:
        bias_note = (
            f"清洗剔除了 {purged_fraction:.0%} 的样本，且被剔除样本的格网密度是训练集的 "
            f"{density_ratio} 倍：训练/验证集系统性偏向事件密度低的格网，用它标定会把高发区的"
            "复发规律一起丢掉；此时应改用不丢样本的整组划分（spatial / cell_time）。"
        )
    elif purged_fraction > 0:
        bias_note = (
            f"清洗剔除 {purged_fraction:.0%} 的样本（密度是训练集的 {density_ratio} 倍），"
            "代表性偏差存在但有限。"
        )
    else:
        bias_note = "没有样本被清洗。"

    return {
        "strategy": split.get("strategy"),
        "train": train,
        "validation": _stats(split.get("validation") or []),
        "test": test,
        "purged": purged,
        "purged_fraction": purged_fraction,
        "purged_density_ratio_vs_train": density_ratio,
        "representativeness_note": bias_note,
    }


def modeling_feasibility(dataset: dict) -> dict:
    """这份事件数据**够不够独立建模**（只看预先声明的样本量口径，不涉及标定与负样本）。"""
    summary = dataset.get("summary") or {}
    split = dataset.get("split") or {}
    blockers: list[str] = []
    if int(summary.get("usable_samples") or 0) < ADMISSION_CRITERIA["min_event_samples"]:
        blockers.append(f"可用事件样本 {summary.get('usable_samples', 0)} < {ADMISSION_CRITERIA['min_event_samples']}")
    if len(split.get("test") or []) < ADMISSION_CRITERIA["min_test_samples"]:
        blockers.append(f"独立测试样本 {len(split.get('test') or [])} < {ADMISSION_CRITERIA['min_test_samples']}")
    if float(summary.get("time_span_years") or 0) < ADMISSION_CRITERIA["min_time_span_years"]:
        blockers.append(f"时间跨度 {summary.get('time_span_years')} 年 < {ADMISSION_CRITERIA['min_time_span_years']}")
    return {
        "independent_modeling_feasible": not blockers,
        "blockers": blockers,
        "note": "只回答『样本量是否支撑独立建模』；是否准入仍以 evaluate_admission 的全部标准为准。",
    }


def evaluate_admission(dataset: dict) -> dict:
    """按**预先声明**的标准评估是否具备准入条件（不事后调门槛）。"""
    summary = dataset.get("summary") or {}
    split = dataset.get("split") or {}
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check(
        "min_event_samples",
        summary.get("usable_samples", 0) >= ADMISSION_CRITERIA["min_event_samples"],
        f"可用事件样本 {summary.get('usable_samples', 0)} / 要求 ≥ {ADMISSION_CRITERIA['min_event_samples']}",
    )
    check(
        "min_test_samples",
        len(split.get("test") or []) >= ADMISSION_CRITERIA["min_test_samples"],
        f"独立测试样本 {len(split.get('test') or [])} / 要求 ≥ {ADMISSION_CRITERIA['min_test_samples']}",
    )
    check(
        "min_time_span_years",
        float(summary.get("time_span_years") or 0) >= ADMISSION_CRITERIA["min_time_span_years"],
        f"时间跨度 {summary.get('time_span_years')} 年 / 要求 ≥ {ADMISSION_CRITERIA['min_time_span_years']}",
    )
    check(
        "require_negatives",
        bool(summary.get("negatives_available")),
        str(summary.get("negatives_reason") or "缺少负样本：目录中『没有记录』不等于确认未发生灾害，本模块不构造负样本")
        + f"（已通过校验的负样本 {summary.get('admitted_negative_samples', 0)} 条）",
    )
    region_level = bool(summary.get("region_level"))
    not_evaluated: list[dict] = [
        {
            "metric": name,
            "reason": "没有已标定模型与独立测试结果；本阶段只建数据集，不计算任何指标",
        }
        for name in (ADMISSION_CRITERIA.get("metrics") or {})
        if name != "note"
    ]

    if split.get("leaked_spatial_cells") is None:
        not_evaluated.append(
            {
                "metric": "max_leaked_spatial_cells",
                "reason": "单一监测区域：所有样本同处一地，空间独立不适用；本数据集只保证时间独立",
            }
        )
    else:
        check(
            "max_leaked_spatial_cells",
            int(split.get("leaked_spatial_cells", 0)) <= ADMISSION_CRITERIA["max_leaked_spatial_cells"],
            f"空间泄漏格网 {split.get('leaked_spatial_cells', 0)}（清洗 {split.get('purged_count', 0)} 个样本）",
        )

    attempted = int(summary.get("rainfall_attempted") or 0) + int(summary.get("terrain_attempted") or 0)
    matched = int(summary.get("rainfall_matched") or 0) + int(summary.get("terrain_matched") or 0)
    ratio = (matched / attempted) if attempted else 0.0
    if region_level:
        # 区域级样本没有点位坐标：点值协变量匹配不适用，不得拿区域中心点冒充点位
        for metric in ("min_covariate_match_ratio", "min_reliable_covariate_match_ratio", "min_point_matchable_ratio"):
            not_evaluated.append(
                {
                    "metric": metric,
                    "reason": str(
                        summary.get("covariate_enrichment_note")
                        or "区域级样本没有点位坐标，点值协变量匹配不适用"
                    ),
                }
            )
    else:
        check(
            "min_covariate_match_ratio",
            ratio >= ADMISSION_CRITERIA["min_covariate_match_ratio"],
            f"环境数据匹配率 {matched}/{attempted}（{ratio:.0%}）/ 要求 ≥ {ADMISSION_CRITERIA['min_covariate_match_ratio']:.0%}"
            + ("（尚未发起任何匹配）" if not attempted else ""),
        )

    if not region_level:
        # 阶段 13 新增：只认"定位误差 ≤ 10km"的匹配。旧口径把 25/50km 精度的样本也算作匹配成功，
        # 但那些点值并不代表事件发生处——这条只让准入更严。
        reliable = int(summary.get("rainfall_matched_reliable") or 0) + int(summary.get("terrain_matched_reliable") or 0)
        reliable_ratio = (reliable / attempted) if attempted else 0.0
        check(
            "min_reliable_covariate_match_ratio",
            reliable_ratio >= ADMISSION_CRITERIA["min_reliable_covariate_match_ratio"],
            f"可信匹配率（定位误差 ≤ {ADMISSION_CRITERIA['max_point_match_error_km']}km）{reliable}/{attempted}"
            f"（{reliable_ratio:.0%}）/ 要求 ≥ {ADMISSION_CRITERIA['min_reliable_covariate_match_ratio']:.0%}"
            + ("（尚未发起任何匹配）" if not attempted else ""),
        )

        usable = int(summary.get("usable_samples") or 0)
        matchable = int(summary.get("point_matchable_samples") or 0)
        matchable_ratio = (matchable / usable) if usable else 0.0
        check(
            "min_point_matchable_ratio",
            matchable_ratio >= ADMISSION_CRITERIA["min_point_matchable_ratio"],
            f"定位误差 ≤ {ADMISSION_CRITERIA['max_point_match_error_km']}km 的可用样本 {matchable}/{usable}"
            f"（{matchable_ratio:.0%}）/ 要求 ≥ {ADMISSION_CRITERIA['min_point_matchable_ratio']:.0%}"
            f"；另有 {summary.get('point_match_unknown_samples', 0)} 个样本目录未给定位精度",
        )

    # 阶段 14 预先声明的两项标准（任何新样本进入数据集之前写定）：
    #   ① 负样本最小数量门槛；② 正负样本单位一致性。
    # 没有负样本时这两条**无法评估**，如实进 not_evaluated，不写成"通过"。
    admitted_negatives = int(summary.get("admitted_negative_samples") or 0)
    negative_split = summary.get("negative_split") or {}
    consistency = summary.get("unit_consistency") or {}
    if admitted_negatives > 0:
        check(
            "min_negative_samples",
            admitted_negatives >= ADMISSION_CRITERIA["min_negative_samples"],
            f"通过校验的负样本 {admitted_negatives} / 要求 ≥ {ADMISSION_CRITERIA['min_negative_samples']}",
        )
        test_negatives = int((negative_split.get("counts") or {}).get("test") or 0)
        check(
            "min_negative_test_samples",
            test_negatives >= ADMISSION_CRITERIA["min_negative_test_samples"],
            f"测试集负样本 {test_negatives} / 要求 ≥ {ADMISSION_CRITERIA['min_negative_test_samples']}",
        )
        check(
            "positive_negative_unit_consistency",
            bool(consistency.get("consistent")),
            "正负样本单位一致" if consistency.get("consistent") else "；".join(consistency.get("mismatches") or ["未知"]),
        )
    else:
        for metric in (
            "min_negative_samples",
            "min_negative_test_samples",
            "positive_negative_unit_consistency",
        ):
            not_evaluated.append(
                {
                    "metric": metric,
                    "reason": "没有通过校验的负样本，无法评估（require_negatives 已拦下）",
                }
            )

    # 阶段 13 新增：负样本必须与正样本处在同一个采样框里。
    # 没有负样本时这条**无法评估**（已由 require_negatives 拦下），不写成"通过"。
    overlap = summary.get("negative_frame_overlap") or {}
    if int(summary.get("admitted_negative_samples") or 0) > 0:
        overlap_ratio = overlap.get("overlap_ratio")
        ok = isinstance(overlap_ratio, (int, float)) and overlap_ratio >= ADMISSION_CRITERIA[
            "min_negative_frame_overlap_ratio"
        ]
        check(
            "min_negative_frame_overlap_ratio",
            ok,
            f"负样本与正样本同框比例 {overlap.get('negatives_overlapping', 0)}/{overlap.get('negatives_total', 0)}"
            f"（{overlap_ratio if overlap_ratio is not None else '不可算'}）/ 要求 ≥ "
            f"{ADMISSION_CRITERIA['min_negative_frame_overlap_ratio']:.0%}"
            f"；另有 {overlap.get('negatives_unknown_center', 0)} 条区域中心未知，按不同框处理",
        )
    else:
        not_evaluated.append(
            {
                "metric": "min_negative_frame_overlap_ratio",
                "reason": "没有通过校验的负样本，无法评估采样框是否匹配（require_negatives 已拦下）",
            }
        )

    return {
        "hazard_type": dataset.get("hazard_type"),
        "admitted": all(item["ok"] for item in checks),
        # 【重要】这里只评价**数据集侧**条件；数据集达标不等于任何模型可用。
        "scope": "dataset_only",
        "model_admission": "not_granted",
        "criteria": ADMISSION_CRITERIA,
        "checks": checks,
        "blocking": [item["check"] for item in checks if not item["ok"]],
        # 指标类标准本阶段**无法评估**（没有已标定模型、也没有独立测试结果）：
        # 如实列出，不当作"通过"，也不为了填指标去跑未标定的模型。
        "not_evaluated": not_evaluated,
        "note": "准入标准在评估前声明；本结论只覆盖数据集侧条件。"
        "数据集达标**不等于**模型可用：方法仍需完成标定与独立验证（见 calibration_registry），"
        "未满足全部条件时不得登记为可用定量方法。",
    }


def build_validation_dataset(
    hazard_type: str,
    *,
    scope: str = "china",
    rainfall_samples: int = 0,
    terrain_samples: int = 0,
    limit: int | None = None,
    split_strategy: str = "time",
) -> dict:
    """一站式：建样本 → （可选）匹配降雨/地形 → 划分（时间 + 空间备选）→ 诊断 → 准入评估。"""
    dataset = build_event_samples(hazard_type, scope=scope, limit=limit)
    if rainfall_samples:
        enrich_rainfall(dataset, max_samples=rainfall_samples)
    if terrain_samples:
        enrich_terrain(dataset, max_samples=terrain_samples)
    split_samples(dataset, strategy=split_strategy, key="split")
    # 备选划分一并留档：时间切分在空间复发严重时会清洗掉大量样本，
    # 留两份不丢样本的整组划分，便于使用方比较（准入仍按声明的 `split` 评估）。
    split_samples(dataset, strategy="spatial", key="split_spatial")
    split_samples(dataset, strategy="cell_time", key="split_cell_time")
    dataset["split_diagnostics"] = split_diagnostics(dataset, key="split")
    dataset["split_diagnostics_spatial"] = split_diagnostics(dataset, key="split_spatial")
    dataset["split_diagnostics_cell_time"] = split_diagnostics(dataset, key="split_cell_time")
    dataset["modeling_feasibility"] = modeling_feasibility(dataset)
    dataset["admission"] = evaluate_admission(dataset)
    return dataset


def _summary_payload(dataset: dict) -> dict:
    """给注册表看的**小体积**证据：只留统计、划分规模与准入结论，不带逐条样本。"""
    split = dataset.get("split") or {}
    spatial = dataset.get("split_spatial") or {}
    cell_time = dataset.get("split_cell_time") or {}

    def _split_sizes(item: dict) -> dict:
        return {
            "strategy": item.get("strategy"),
            "train_count": len(item.get("train") or []),
            "validation_count": len(item.get("validation") or []),
            "test_count": len(item.get("test") or []),
            "purged_count": item.get("purged_count", 0),
            "leaked_spatial_cells": item.get("leaked_spatial_cells", 0),
        }

    return {
        "hazard_type": dataset.get("hazard_type"),
        "scope": dataset.get("scope"),
        "source": dataset.get("source"),
        "catalog_status": dataset.get("catalog_status"),
        "built_at": dataset.get("built_at"),
        "summary": dataset.get("summary") or {},
        "split": _split_sizes(split),
        "split_spatial": _split_sizes(spatial),
        "split_cell_time": _split_sizes(cell_time),
        "split_diagnostics": dataset.get("split_diagnostics"),
        "split_diagnostics_spatial": dataset.get("split_diagnostics_spatial"),
        "split_diagnostics_cell_time": dataset.get("split_diagnostics_cell_time"),
        "modeling_feasibility": dataset.get("modeling_feasibility"),
        "admission": dataset.get("admission"),
    }


def save_dataset(dataset: dict) -> Path:
    """落盘完整数据集 + 一份小体积证据摘要（注册表只读摘要，避免在线读大文件）。"""
    directory = dataset_dir()
    directory.mkdir(parents=True, exist_ok=True)
    key = _normalize_hazard(dataset["hazard_type"])
    path = directory / f"{key}_validation_dataset.json"
    path.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / f"{key}_validation_summary.json").write_text(
        json.dumps(_summary_payload(dataset), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def load_validation_evidence(hazard_type: str) -> dict | None:
    """读取该灾种已落盘的验证证据摘要；没有落盘过 → None（不是"没验证"，是"没证据"）。"""
    path = dataset_dir() / f"{_normalize_hazard(hazard_type)}_validation_summary.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


__all__ = [
    "ADMISSION_CRITERIA",
    "ERA5_START_YEAR",
    "SRTM_EPOCH_YEAR",
    "DatasetError",
    "build_event_samples",
    "build_validation_dataset",
    "enrich_rainfall",
    "enrich_terrain",
    "evaluate_admission",
    "load_validation_evidence",
    "elapsed_years",
    "modeling_feasibility",
    "negative_event_conflicts",
    "split_negative_samples",
    "rainfall_window_diagnostics",
    "save_dataset",
    "split_diagnostics",
    "split_samples",
    "dataset_dir",
]


def split_negative_samples(negatives, *, val_fraction: float = 0.2, test_fraction: float = 0.2) -> dict:
    """负样本按时间顺序切分（与正样本同样的比例），供"测试集负样本数量"检查使用。"""
    ordered = sorted(negatives or [], key=lambda item: str(item.get("time_start") or ""))
    total = len(ordered)
    if total == 0:
        return {"strategy": "time_ordered_split", "train": [], "validation": [], "test": []}
    n_test = int(total * test_fraction)
    n_val = int(total * val_fraction)
    test = ordered[total - n_test :] if n_test else []
    validation = ordered[total - n_test - n_val : total - n_test] if n_val else []
    train = ordered[: total - n_test - n_val]
    return {
        "strategy": "time_ordered_split",
        "train": [item.get("observation_record_ref") for item in train],
        "validation": [item.get("observation_record_ref") for item in validation],
        "test": [item.get("observation_record_ref") for item in test],
        "counts": {"train": len(train), "validation": len(validation), "test": len(test)},
    }
