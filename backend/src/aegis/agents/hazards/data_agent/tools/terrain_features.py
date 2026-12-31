"""五类灾害的共享地形特征路由与装配。

底层是同一份 SRTM DEM 与同一套算法；上层按灾种只计算/返回所需指标：
- 不会把泥石流的流域/沟道指标塞给崩塌或雪崩；
- 用户研究意图（触发因素/焦点）只做"增补"，不改变灾种专属口径；
- 缺少的数据（冰湖多边形、坝体几何、冰川边界、岩体结构）明确列入 unavailable，
  不用地形代理冒充。
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime

from aegis.agents.hazards.data_agent.tools import terrain_analysis as ta
from aegis.agents.hazards.data_agent.tools.terrain_dem import (
    SOURCE_LICENSE,
    SOURCE_NAME,
    DemError,
    SubGrid,
    fetch_dem,
    radius_km,
)

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.terrain_features")

LANDSLIDE = "landslide"
ROCKFALL = "rockfall"
DEBRIS_FLOW = "debris_flow"
AVALANCHE = "avalanche"
LAKE_OUTBURST = "lake_outburst"

#: 灾种 → 必需特征组。组名对应 `_build_*` 里的计算块。
REQUIREMENTS: dict[str, frozenset[str]] = {
    LANDSLIDE: frozenset({"elevation", "slope", "aspect", "ruggedness", "curvature", "hypsometry", "sliding"}),
    ROCKFALL: frozenset({"elevation", "slope", "aspect", "ruggedness", "cliff", "movement"}),
    DEBRIS_FLOW: frozenset({"elevation", "slope", "ruggedness", "hypsometry", "hydrology"}),
    AVALANCHE: frozenset({"elevation", "slope", "aspect", "ruggedness", "high_altitude", "movement", "runout"}),
    LAKE_OUTBURST: frozenset({"elevation", "slope", "ruggedness", "downstream", "lake_context"}),
}

#: 每个灾种明确无法从 DEM 得到的输入（如实列出，不用假值）。
_UNAVAILABLE_BY_HAZARD: dict[str, list[dict]] = {
    LANDSLIDE: [
        {"feature": "lithology_structure", "reason": "没有接入岩性/构造/软弱面矢量数据；坡体形态只按 DEM 地形描述"},
    ],
    ROCKFALL: [
        {"feature": "rock_mass_joints", "reason": "没有结构面/节理测量数据；陡崖识别只按坡度阈值"},
    ],
    DEBRIS_FLOW: [
        {"feature": "sediment_supply", "reason": "没有松散物源/崩滑堆积体调查数据；沟道指标只反映地形"},
    ],
    AVALANCHE: [
        {"feature": "snow_depth_and_glacier_extent", "reason": "没有雪深/冰川边界数据；高海拔与陡坡只按 DEM 高程/坡度统计"},
        {"feature": "avalanche_dynamics", "reason": "运动路径是 D8 地形下坡代理，不是雪崩动力学模型"},
    ],
    LAKE_OUTBURST: [
        {"feature": "lake_polygon", "reason": "没有冰湖边界矢量数据；无法计算湖面高程、湖面面积与水位"},
        {"feature": "moraine_dam_geometry", "reason": "没有坝体几何/坝高/坝体材料数据；无法计算坝体稳定性"},
        {"feature": "lake_glacier_relation", "reason": "没有冰川边界与冰湖-冰川空间关系数据"},
    ],
}


def terrain_requirements(hazard_type: str) -> frozenset[str]:
    return REQUIREMENTS.get(hazard_type, frozenset({"elevation", "slope"}))


def list_terrain_capabilities() -> dict:
    """地形工具注册信息：数据源 + 五类灾害的指标路由（供审计/自检）。"""
    return {
        "source_name": SOURCE_NAME,
        "license": SOURCE_LICENSE,
        "crs": "EPSG:4326 (WGS84 geographic)",
        "spatial_resolution": "1 arc-second (~30 m)",
        "hazards": {hazard: sorted(features) for hazard, features in REQUIREMENTS.items()},
        "unavailable_inputs": _UNAVAILABLE_BY_HAZARD,
    }


def _intent_additions(hazard_type: str, intent: dict) -> tuple[set[str], list[str]]:
    """研究意图只做增补：触发因素决定是否加算更重的特征。"""
    triggers = {str(t) for t in (intent.get("triggers") or [])}
    added: set[str] = set()
    notes: list[str] = []
    if hazard_type == DEBRIS_FLOW and (triggers & {"rainfall", "snowmelt"}):
        added.add("hydrology")
        notes.append("研究触发含降雨/融雪 → 保留流域/汇流/沟道指标")
    if hazard_type == AVALANCHE and (triggers & {"snowmelt", "ice_collapse"}):
        added.add("high_altitude")
        notes.append("研究触发含融雪/冰崩 → 加算高海拔带指标")
    if hazard_type == LAKE_OUTBURST and "outburst" in triggers:
        added.add("downstream")
        notes.append("研究触发含溃决 → 加算下游河谷剖面")
    return added, notes


def _resolve_center(region: str) -> dict:
    from aegis.agents.hazards.data_agent.tools.live_precipitation import PrecipError, resolve_point

    try:
        return resolve_point(region)
    except PrecipError as exc:
        raise DemError(str(exc)) from exc


def _build_base(sub: SubGrid) -> dict:
    return ta.base_stats(sub)


def build_terrain(
    region: str,
    hazard_type: str,
    intent: dict | None = None,
    *,
    study_point: dict | None = None,
    radius: float | None = None,
    loader=fetch_dem,
) -> dict:
    """取 DEM 并按灾种装配地形指标；任何失败都返回 available=False + 原因。"""
    intent = intent or {}
    required = set(terrain_requirements(hazard_type))
    additions, intent_notes = _intent_additions(hazard_type, intent)
    required |= additions
    unavailable = list(_UNAVAILABLE_BY_HAZARD.get(hazard_type, []))
    started = datetime.now(UTC)

    try:
        center = study_point or _resolve_center(region)
    except DemError as exc:
        return {
            "available": False,
            "region": region,
            "hazard_type": hazard_type,
            "reason": str(exc),
            "is_mock": False,
            "requested_features": sorted(required),
            "unavailable": unavailable,
        }

    try:
        sub = loader(center["latitude"], center["longitude"], radius)
    except DemError as exc:
        return {
            "available": False,
            "region": region,
            "hazard_type": hazard_type,
            "reason": str(exc),
            "point": center,
            "is_mock": False,
            "requested_features": sorted(required),
            "unavailable": unavailable,
        }
    except Exception as exc:  # 防御：不把未知异常伪装成数据
        log.warning("[Terrain] %s DEM 加载失败: %s", region, exc)
        return {
            "available": False,
            "region": region,
            "hazard_type": hazard_type,
            "reason": f"DEM 加载异常：{type(exc).__name__}",
            "point": center,
            "is_mock": False,
            "requested_features": sorted(required),
            "unavailable": unavailable,
        }

    stats = _build_base(sub)
    if stats.get("elevation_m") is None:
        return {
            "available": False,
            "region": region,
            "hazard_type": hazard_type,
            "reason": "裁切范围内没有有效高程格点（全部为空洞）",
            "point": center,
            "dem": _dem_meta(sub, center),
            "is_mock": False,
            "requested_features": sorted(required),
            "unavailable": unavailable,
        }

    slopes = aspects = None
    if required & {"slope", "aspect", "cliff", "high_altitude", "movement", "runout", "sliding"}:
        slopes, aspects, slope_stats = ta.slope_aspect(sub)
    else:
        slope_stats = None

    terrain_features: dict[str, object] = {}
    hydrological_features: dict[str, object] = {}
    data_quality = {
        "missing_ratio": stats.get("missing_ratio"),
        "valid_cells": stats.get("valid_cells"),
        "elevation_plausible": (
            stats["elevation_m"]["min"] > -500 and stats["elevation_m"]["max"] < 9000 if stats.get("elevation_m") else False
        ),
        "hydrology": "not_requested",
    }

    if "slope" in required and slope_stats is not None:
        terrain_features["slope"] = {
            **slope_stats,
            "bands": ta.slope_bands(slopes or []),
            "method": "Horn 3×3 on SRTM",
        }
    if "aspect" in required:
        terrain_features["aspect"] = ta.aspect_distribution(aspects or [])
    if "ruggedness" in required:
        terrain_features["ruggedness"] = ta.ruggedness(sub)
    if "curvature" in required:
        terrain_features["curvature"] = ta.curvature(sub)
    if "hypsometry" in required:
        terrain_features["hypsometry"] = ta.hypsometry(sub)
    extremes = ta.elevation_extremes(sub) if "elevation" in required else {}
    if "elevation" in required:
        terrain_features["extremes"] = extremes

    dx, dy = sub.cell_size_m()
    if "hillshade" in required or "slope" in required:
        terrain_features["hillshade"] = ta.hillshade_grid(
            sub, slopes or [None] * (sub.width * sub.height), aspects or [None] * (sub.width * sub.height)
        )

    if "sliding" in required:
        center_cell = _center_cell(sub, center)
        center_idx = center_cell[0] * sub.width + center_cell[1] if center_cell else None
        bearing = aspects[center_idx] if center_idx is not None and aspects and aspects[center_idx] is not None else 180.0
        terrain_features["sliding_context"] = {
            "downslope_bearing_deg": round(bearing, 1),
            "profile": ta.profile(sub, center["latitude"], center["longitude"], bearing, length_km=min(2 * (radius or radius_km()), 24.0)),
            "extremes": terrain_features.get("extremes") or ta.elevation_extremes(sub),
            "note": "坡向/剖面给出潜在下坡方向与坡体形态；没有岩性与结构面数据，不能据此判定滑动面。",
        }

    if "cliff" in required:
        bands = ta.slope_bands(slopes or [])
        terrain_features["cliff"] = {
            "steep_ratio_ge45": (bands.get("ratios") or {}).get("ge45") if bands.get("ratios") else None,
            "steep_ratio_30_45": (bands.get("ratios") or {}).get("30_45") if bands.get("ratios") else None,
            "max_slope_deg": bands.get("max_deg"),
            "height_diff_m": extremes.get("height_diff_m"),
            "talus_proxy_ratio_lt15": (bands.get("ratios") or {}).get("lt15") if bands.get("ratios") else None,
            "note": "陡崖=坡度≥45°的格点占比；坡脚堆积区只用低坡度占比作代理，未接入堆积体调查。",
        }

    if "movement" in required:
        terrain_features["movement_path"] = ta.descent_path(sub)

    if "high_altitude" in required:
        terrain_features["high_altitude"] = {**ta.high_altitude_metrics(sub, slopes or []), "glacier_extent": "unavailable"}

    if "runout" in required:
        terrain_features["runout_terrain"] = {
            "low_slope_ratio_lt15": (ta.slope_bands(slopes or []).get("ratios") or {}).get("lt15"),
            "note": "只给出低坡度堆积地形占比；没有雪崩动力学与雪深数据，不能计算抛程。",
        }

    if "downstream" in required:
        base = extremes.get("base") or {}
        start_cell = _center_cell(sub, base) if base else None
        path = ta.descent_path(sub, *(start_cell or (None, None)))
        terrain_features["downstream"] = {
            "descent": path,
            "profile": ta.profile(
                sub,
                path.get("start", {}).get("latitude", center["latitude"]),
                path.get("start", {}).get("longitude", center["longitude"]),
                _bearing_of(path),
                length_km=min(2 * (radius or radius_km()), 24.0),
            )
            if path.get("available")
            else {"available": False, "reason": path.get("reason", "")},
            "note": "下游河谷只按地形下坡路径与剖面描述；没有河流/冰湖/坝体矢量，不能确定实际洪水传播范围。",
        }

    if "lake_context" in required:
        terrain_features["lake_context"] = {
            "lake_polygon_metrics": "unavailable",
            "dam_geometry": "unavailable",
            "lake_glacier_relation": "unavailable",
            "note": "冰湖相关地形只能给所在位置的高程/坡度/下游降坡；湖面、坝高、坝体稳定性无法从 SRTM 得出。",
        }

    if "hydrology" in required:
        hydrology = ta.hydrology(sub)
        if hydrology.get("available"):
            hydrological_features = hydrology
            data_quality["hydrology"] = "computed"
            if slopes:
                data_quality["basin_outlet"] = (hydrology.get("basin") or {}).get("outlet")
        else:
            data_quality["hydrology"] = "unavailable"
            unavailable.append({"feature": "hydrology", "reason": hydrology.get("reason", "")})

    coverage = {
        "requested_bbox": sub.requested_bbox,
        "actual_bbox": sub.actual_bbox,
        "clipped": sub.clipped,
        "coverage_ratio": sub.coverage,
        "mosaic": sub.mosaic,
        "tile": sub.info.name,
    }
    result = {
        "available": True,
        "region": region,
        "hazard_type": hazard_type,
        "source_name": SOURCE_NAME,
        "source_url": sub.info.source_url,
        "license": SOURCE_LICENSE,
        "fetched_at": sub.info.fetched_at,
        "processed_at": datetime.now(UTC).isoformat(),
        "crs": "EPSG:4326 (WGS84 geographic)",
        "spatial_resolution": {
            "nominal": "1 arc-second (~30 m)",
            "meters_east_west": round(dx, 1),
            "meters_north_south": round(dy, 1),
        },
        "coverage": coverage,
        "elevation_statistics": stats,
        "terrain_features": terrain_features,
        "hydrological_features": hydrological_features,
        "processing_method": {
            "slope_aspect": "Horn 3×3 finite difference",
            "curvature": "discrete Laplacian (1/m)",
            "ruggedness": "TRI (mean absolute difference to 8 neighbours)",
            "hydrology": "priority-flood depression fill + D8 + unit-contribution accumulation",
            "profile": "nearest-cell sampling along bearing",
            "movement_path": "D8 steepest descent (terrain proxy)",
        },
        "processing_parameters": {
            "radius_km": radius or radius_km(),
            "channel_threshold_fraction": 0.02,
            "hillshade_azimuth_deg": 315,
            "hillshade_altitude_deg": 45,
            "high_altitude_threshold_m": 4500,
        },
        "requested_features": sorted(required),
        "intent_adjustments": intent_notes,
        "data_quality": data_quality,
        "unavailable": unavailable,
        "point": center,
        "dem": _dem_meta(sub, center),
        "is_mock": False,
        "elapsed_s": round((datetime.now(UTC) - started).total_seconds(), 2),
    }
    return result


def _center_cell(sub: SubGrid, point: dict) -> tuple[int, int] | None:
    row = round((sub.lat_north - point["latitude"]) / sub.step_deg)
    col = round((point["longitude"] - sub.lon_west) / sub.step_deg)
    if 0 <= row < sub.height and 0 <= col < sub.width:
        return row, col
    return None


def _bearing_of(path: dict) -> float:
    points = path.get("path") or []
    if len(points) < 2:
        return 180.0
    first, last = points[0], points[-1]
    dy = last["latitude"] - first["latitude"]
    dx = last["longitude"] - first["longitude"]
    return (270.0 - math.degrees(math.atan2(dy, dx))) % 360.0


def _dem_meta(sub: SubGrid, center: dict) -> dict:
    return {
        "tile": sub.info.name,
        "source_url": sub.info.source_url,
        "cache_hit": sub.info.cache_hit,
        "file_size_bytes": sub.info.size_bytes,
        "grid": f"{sub.width}×{sub.height}",
        "point_source": center.get("source_name", ""),
        "point_adcode": center.get("adcode", ""),
    }


__all__ = [
    "REQUIREMENTS",
    "build_terrain",
    "list_terrain_capabilities",
    "terrain_requirements",
]
