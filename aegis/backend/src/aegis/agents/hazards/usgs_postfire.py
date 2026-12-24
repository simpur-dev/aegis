"""USGS 火后泥石流清单的正负样本同框构建（阶段 14）。

【它是什么】
  USGS Open-File Report 2016-1106 附表 1：1,550 条"火场流域段 × 暴雨"的**野外核实**记录，
  `Response=1` 表示发生泥石流、`Response=0` 表示未发生泥石流。
  正负样本出自**同一套野外核实流程、同一场暴雨、同一个流域段**——这是真正的同框。

【红线】
1. `Response=0` 只表示"野外核实未发生泥石流"，仍可能有含沙量较低的水文响应；
   清单作者明确说它时空范围有限，不能当作所有流域所有火后暴雨的完整记录。
2. 坐标由 UTM 逆解得到（WGS84 椭球），属于**换算**而非实测经纬度，样本里如实标注。
3. 许可：USGS 页面未见明确许可声明（美国政府作品通常为公有领域，但措辞未核验）。
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from aegis.agents.hazards.negative_samples import EVIDENCE_CONFIRMED, build_negative_samples

USGS_POSTFIRE_SOURCE_ID = "usgs_postfire_ofr20161106"
USGS_POSTFIRE_SYSTEM = "USGS post-fire field verification (OFR 2016-1106)"
USGS_POSTFIRE_DOI = "10.3133/ofr20161106"
USGS_POSTFIRE_SHEET = "Appendix1_ModelData"


def utm_to_wgs84(zone: int, easting: float, northing: float, northern: bool = True) -> tuple[float, float]:
    """UTM → WGS84 经纬度（Krüger 逆解，纯标准库实现）。"""
    a = 6378137.0
    f = 1 / 298.257223563
    k0 = 0.9996
    e2 = f * (2 - f)
    e_prime2 = e2 / (1 - e2)
    n = f / (2 - f)
    a_hat = a / (1 + n) * (1 + n**2 / 4 + n**4 / 64)

    x = easting - 500000.0
    y = northing if northern else northing - 10000000.0
    m = y / k0
    mu = m / a_hat
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))

    phi1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
    )
    sin_phi = math.sin(phi1)
    cos_phi = math.cos(phi1)
    tan_phi = math.tan(phi1)
    n1 = a / math.sqrt(1 - e2 * sin_phi**2)
    t1 = tan_phi**2
    c1 = e_prime2 * cos_phi**2
    r1 = a * (1 - e2) / (1 - e2 * sin_phi**2) ** 1.5
    d = x / (n1 * k0)

    latitude = phi1 - (n1 * tan_phi / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * e_prime2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * e_prime2 - 3 * c1**2) * d**6 / 720
    )
    longitude = (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * e_prime2 + 24 * t1**2) * d**5 / 120
    ) / cos_phi
    longitude += math.radians((zone - 1) * 6 - 180 + 3)
    return math.degrees(latitude), math.degrees(longitude)


def excel_serial_to_date(serial: float) -> date:
    """Excel 日期序列值 → date（1900 历法）。"""
    return date(1899, 12, 30) + timedelta(days=int(round(float(serial))))


def build_usgs_postfire_same_frame(xlsx_path, *, max_rows: int | None = None) -> dict:
    """读附表 → 构建同框正/负样本（坐标由 UTM 换算，时间由 Excel 序列值换算）。"""
    from aegis.agents.hazards.xlsx_reader import read_sheet

    rows = read_sheet(xlsx_path, USGS_POSTFIRE_SHEET)
    positives: list[dict] = []
    negative_candidates: list[dict] = []
    problems: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()

    for row in rows:
        if max_rows is not None and len(positives) + len(negative_candidates) >= max_rows:
            break
        response = str(row.get("Response") or "").strip()
        if response not in ("0", "1"):
            problems.append({"row": row.get("Fire_SegID"), "reason": f"Response 值异常：{response}"})
            continue
        key = (str(row.get("Fire_SegID") or ""), str(row.get("StormDate") or ""))
        if key in seen_keys:
            # 同一流域段 + 同一场暴雨出现多行：只留一行，其余记为重复（不重复计数）
            problems.append({"row": row.get("Fire_SegID"), "reason": f"重复行（{key[0]} / {key[1]}），只保留首行"})
            continue
        seen_keys.add(key)
        try:
            zone = int(float(row.get("UTM_Zone") or 0))
            easting = float(row.get("UTM_X") or "")
            northing = float(row.get("UTM_Y") or "")
            storm_serial = float(row.get("StormDate") or "")
        except (TypeError, ValueError):
            problems.append({"row": row.get("Fire_SegID"), "reason": "UTM 坐标或暴雨日期缺失"})
            continue

        latitude, longitude = utm_to_wgs84(zone, easting, northing)
        storm_date = excel_serial_to_date(storm_serial)
        try:
            area_km2 = float(row.get("ContributingArea_km2") or 0)
        except (TypeError, ValueError):
            area_km2 = 0.0
        radius_km = round(math.sqrt(area_km2 / math.pi), 3) if area_km2 > 0 else None
        try:
            gauge_km = round(float(row.get("GaugeDist_m") or 0) / 1000.0, 3)
        except (TypeError, ValueError):
            gauge_km = None
        spatial_cell = f"{math.floor(latitude)}_ {math.floor(longitude)}".replace(" ", "")

        sample = {
            "sample_id": f"usgs-postfire:{row.get('Fire_SegID')}:{storm_date.isoformat()}",
            "hazard_type": "debris_flow",
            "label": "event" if response == "1" else "non_event",
            "time": f"{storm_date.isoformat()}T00:00:00",
            "time_start": f"{storm_date.isoformat()}T00:00:00",
            "time_end": f"{storm_date.isoformat()}T23:59:59",
            "sample_unit": "storm_basin_segment",
            "time_window_granularity": "event",
            "observation_system": USGS_POSTFIRE_SYSTEM,
            "spatial_extent": {
                "kind": "point_radius",
                "latitude": round(latitude, 6),
                "longitude": round(longitude, 6),
                "radius_km": radius_km if radius_km else 1.0,
                "radius_basis": (
                    "由 ContributingArea_km2 折算的等面积圆半径"
                    if radius_km
                    else "汇水面积缺失，用 1 km 占位（不代表实际范围）"
                ),
            },
            "spatial_extent_kind": "point_radius",
            "spatial_cell": spatial_cell,
            "source_id": USGS_POSTFIRE_SOURCE_ID,
            "source_name": USGS_POSTFIRE_SYSTEM,
            "source_link": f"https://doi.org/{USGS_POSTFIRE_DOI}",
            "observation_record_ref": f"ofr20161106:{row.get('Fire_SegID')}:{storm_date.isoformat()}",
            "observation_basis": (
                "野外核实的火后水文响应：Response=1 表示发生泥石流"
                if response == "1"
                else "野外核实的火后水文响应：Response=0 表示未发生泥石流（可能有含沙量较低的水文响应）"
            ),
            "semantics": "同一场暴雨 × 同一火场流域段、同一野外核实流程；"
            "作者提示该清单时空范围有限，不能当作所有流域所有火后暴雨的完整记录；"
            "经纬度由 UTM 换算，不是实测经纬度",
            "evidence_class": EVIDENCE_CONFIRMED,
            "confidence": "medium",
            "quality": {
                "has_time": True,
                "has_coords": True,
                "region_level": False,
                "time_precision": "date_only",
                "event_timezone": "unknown",
                # 降雨协变量来自源表的雨量计：匹配误差取"雨量计到流域的距离"
                "covariate_reliability": (
                    "high" if gauge_km is not None and gauge_km <= 1.0
                    else "medium" if gauge_km is not None and gauge_km <= 10.0
                    else "low" if gauge_km is not None
                    else "unknown"
                ),
                "point_match_error_km": gauge_km,
                "point_matchable": bool(gauge_km is not None and gauge_km <= 10.0),
                "basin_radius_km": radius_km,
            },
            "covariates": {
                "storm_accum_mm": row.get("StormAccum_mm"),
                "storm_duration_h": row.get("StormDur_H"),
                "storm_avg_intensity_mm_h": row.get("StormAvgI_mm/h"),
                "peak_i15_mm_h": row.get("Peak_I15_mm/h"),
                "peak_i30_mm_h": row.get("Peak_I30_mm/h"),
                "peak_i60_mm_h": row.get("Peak_I60_mm/h"),
                "contributing_area_km2": row.get("ContributingArea_km2"),
                "gauge_distance_m": row.get("GaugeDist_m"),
            },
            "match": {"rainfall": "from_source_table", "terrain": "not_requested"},
            "state": row.get("State"),
            "fire_name": row.get("Fire Name"),
            "database_split": row.get("Database"),
        }
        if response == "1":
            positives.append(sample)
        else:
            negative_candidates.append(sample)

    negatives = build_negative_samples("debris_flow", negative_candidates)
    return {
        "hazard_type": "debris_flow",
        "dataset_kind": "same_frame_monitoring",
        "source_id": USGS_POSTFIRE_SOURCE_ID,
        "observation_system": USGS_POSTFIRE_SYSTEM,
        "region_id": None,
        "positives": positives,
        "negatives": negatives["admitted"],
        "rejected_negatives": negatives["rejected"],
        "cross_file_conflicts": problems,
    }


__all__ = [
    "USGS_POSTFIRE_DOI",
    "USGS_POSTFIRE_SHEET",
    "USGS_POSTFIRE_SOURCE_ID",
    "USGS_POSTFIRE_SYSTEM",
    "build_usgs_postfire_same_frame",
    "excel_serial_to_date",
    "utm_to_wgs84",
]
