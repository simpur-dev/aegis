"""五类灾害的重点危险区域识别（共享空间基础设施 + 灾种独立逻辑）。

识别结果分三类，绝不混写：
- `historical`：历史灾害确实发生过的位置（事件点聚集）；
- `terrain_focus`：由 DEM/水文条件筛出的**重点关注地形片区**（不是已确认灾害）；
- `potential_impact`：有专业模型/承灾体数据支撑的潜在影响区（本阶段基本不可用）。

红线：
1. 不用 DEM 低洼区当冰湖，不生成不存在的湖名/沟名；
2. 历史事件离 DEM 窗口太远时，只给历史点，不硬套地形证据；
3. 每个区域都带识别方法、证据、来源、完整度、局限；缺数据就写 unavailable；
4. 所有阈值都是**筛选参数**（用于圈候选片区），不是风险等级阈值，也不是规范判据。
"""

from __future__ import annotations

import math
import os
from collections import Counter, deque
from datetime import UTC, datetime

from aegis.agents.hazards.data_agent.tools import terrain_analysis as ta
from aegis.agents.hazards.data_agent.tools.spatial_data_registry import spatial_data_summary
from aegis.agents.hazards.data_agent.tools.terrain_dem import DemError, SubGrid, fetch_dem, radius_km

LANDSLIDE = "landslide"
ROCKFALL = "rockfall"
DEBRIS_FLOW = "debris_flow"
AVALANCHE = "avalanche"
LAKE_OUTBURST = "lake_outburst"

_PREFIX = {LANDSLIDE: "LS", ROCKFALL: "RF", DEBRIS_FLOW: "DF", AVALANCHE: "AV", LAKE_OUTBURST: "GL"}
_CLUSTER_KM = 5.0
_MIN_COMPONENT_CELLS = 15
_MAX_ZONES = 8

_COMMON_LIMITATIONS = {
    LANDSLIDE: [
        "DEM 只能描述地形，不能确认坡体是否已经失稳，也不能确定滑坡边界。",
        "没有岩性/构造/软弱面/土地覆盖数据，坡体物质条件未知。",
    ],
    ROCKFALL: [
        "坡度达到阈值不等于存在危岩；没有节理/结构面/岩体强度调查数据。",
        "运动路径是 D8 地形下坡代理，不是落石动力学模型。",
    ],
    DEBRIS_FLOW: [
        "DEM 自动提取的沟道不等于经现场确认的泥石流沟。",
        "没有松散物源/崩滑堆积体调查数据，汇流指标只反映地形。",
    ],
    AVALANCHE: [
        "缺少冰体/雪体/岩体稳定性与雪深数据，无法区分冰崩、雪崩、岩崩或复合型。",
        "运动路径/堆积范围是地形代理，不是雪崩动力学模型。",
    ],
    LAKE_OUTBURST: [
        "没有冰湖面、冰碛坝几何与冰川边界数据，不能识别潜在危险冰湖。",
        "不得把 DEM 低洼区当作冰湖；本阶段只保留历史溃决点及其地形关联。",
    ],
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _hull(points: list[tuple[float, float]]) -> list[list[float]] | None:
    pts = sorted(set(points))
    if len(pts) < 3:
        return None

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    ring = lower[:-1] + upper[:-1]
    if len(ring) < 3:
        return None
    ring.append(ring[0])
    return [[round(lon, 6), round(lat, 6)] for lon, lat in ring]


def _geometry(points: list[tuple[float, float]]) -> dict:
    uniq = sorted(set(points))
    if len(uniq) == 1:
        lon, lat = uniq[0]
        return {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)], "crs": "EPSG:4326"}
    ring = _hull(uniq)
    if ring:
        return {"type": "Polygon", "coordinates": [ring], "crs": "EPSG:4326"}
    return {"type": "LineString", "coordinates": [[round(lon, 6), round(lat, 6)] for lon, lat in uniq], "crs": "EPSG:4326"}


def _valid_events(events: list) -> list[dict]:
    out = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        lat, lon = event.get("latitude"), event.get("longitude")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        out.append(event)
    return out


def _cluster_events(events: list[dict], threshold_km: float = _CLUSTER_KM) -> list[list[dict]]:
    n = len(events)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(n):
        for j in range(i + 1, n):
            if _haversine_km(events[i]["latitude"], events[i]["longitude"], events[j]["latitude"], events[j]["longitude"]) <= threshold_km:
                union(i, j)
    groups: dict[int, list[dict]] = {}
    for i, event in enumerate(events):
        groups.setdefault(find(i), []).append(event)
    return list(groups.values())


def _cell_index(sub: SubGrid, lat: float, lon: float) -> int | None:
    row = round((sub.lat_north - lat) / sub.step_deg)
    col = round((lon - sub.lon_west) / sub.step_deg)
    if 0 <= row < sub.height and 0 <= col < sub.width:
        return row * sub.width + col
    return None


def _cell_terrain(sub: SubGrid, lat: float, lon: float, slopes, aspects) -> dict:
    idx = _cell_index(sub, lat, lon)
    if idx is None:
        return {}
    value = sub.values[idx]
    if not sub.valid(value):
        return {"inside_dem": True, "cell_valid": False}
    out = {
        "inside_dem": True,
        "cell_valid": True,
        "elevation_m": value,
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
    }
    if slopes is not None and slopes[idx] is not None:
        out["slope_deg"] = round(slopes[idx], 2)
    if aspects is not None and aspects[idx] is not None:
        out["aspect_deg"] = round(aspects[idx], 1)
    return out


def _curvature_array(sub: SubGrid) -> list[float | None]:
    w, h = sub.width, sub.height
    dx, dy = sub.cell_size_m()
    z = sub.values
    out: list[float | None] = [None] * (w * h)
    for r in range(1, h - 1):
        for c in range(1, w - 1):
            i = r * w + c
            if not sub.valid(z[i]):
                continue
            zn, zs, zw, ze = z[i - w], z[i + w], z[i - 1], z[i + 1]
            if not (sub.valid(zn) and sub.valid(zs) and sub.valid(zw) and sub.valid(ze)):
                continue
            out[i] = (zn + zs + zw + ze - 4 * z[i]) / (dx * dy)
    return out


def _components(sub: SubGrid, qualifies: bytearray, min_cells: int) -> list[list[int]]:
    w, h = sub.width, sub.height
    n = w * h
    visited = bytearray(n)
    comps: list[list[int]] = []
    for start in range(n):
        if not qualifies[start] or visited[start]:
            continue
        visited[start] = 1
        queue = deque([start])
        cells: list[int] = []
        while queue:
            i = queue.popleft()
            cells.append(i)
            r, c = divmod(i, w)
            for dr in (-1, 0, 1):
                nr = r + dr
                if nr < 0 or nr >= h:
                    continue
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nc = c + dc
                    if nc < 0 or nc >= w:
                        continue
                    j = nr * w + nc
                    if qualifies[j] and not visited[j]:
                        visited[j] = 1
                        queue.append(j)
        if len(cells) >= min_cells:
            comps.append(cells)
    comps.sort(key=len, reverse=True)
    return comps


def _component_metrics(sub: SubGrid, cells: list[int], slopes, aspects) -> dict:
    valid = [sub.values[i] for i in cells if sub.valid(sub.values[i])]
    if not valid:
        return {}
    dx, dy = sub.cell_size_m()
    area_km2 = len(valid) * dx * dy / 1_000_000.0
    slope_values = [slopes[i] for i in cells if slopes is not None and slopes[i] is not None]
    aspect_values = [aspects[i] for i in cells if aspects is not None and aspects[i] is not None]
    dominant = None
    if aspect_values:
        labels = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
        counts = Counter(labels[int(((v + 22.5) % 360) // 45)] for v in aspect_values)
        dominant = counts.most_common(1)[0][0]
    return {
        "cell_count": len(cells),
        "area_km2": round(area_km2, 3),
        "elevation_min_m": min(valid),
        "elevation_max_m": max(valid),
        "mean_elevation_m": round(sum(valid) / len(valid), 1),
        "relief_m": max(valid) - min(valid),
        "slope_mean_deg": round(sum(slope_values) / len(slope_values), 2) if slope_values else None,
        "slope_max_deg": round(max(slope_values), 2) if slope_values else None,
        "aspect_dominant": dominant,
    }


def _component_points(sub: SubGrid, cells: list[int], limit: int = 400) -> list[tuple[float, float]]:
    stride = max(1, len(cells) // limit)
    points = []
    w = sub.width
    for i in cells[::stride]:
        r, c = divmod(i, w)
        lat, lon = sub.lat_lon(r, c)
        points.append((lon, lat))
    return points


def _center_of(points: list[tuple[float, float]]) -> dict:
    lon = sum(p[0] for p in points) / len(points)
    lat = sum(p[1] for p in points) / len(points)
    return {"latitude": round(lat, 6), "longitude": round(lon, 6)}


def _event_sources(events: list[dict]) -> list[dict]:
    out = []
    for event in events:
        name = str(event.get("source_name") or "").strip()
        link = str(event.get("source_link") or "").strip()
        if name or link:
            item = {"name": name or "历史事件目录", "url": link, "type": "historical_event_catalog"}
            if item not in out:
                out.append(item)
    return out


def _trigger_evidence(environment: dict | None) -> dict:
    precip = (environment or {}).get("precipitation") or {}
    if not precip:
        return {"available": False, "reason": "没有可用的近期降雨窗口（在线源不可用或未启用）"}
    return {
        "available": True,
        "rainfall_24h_mm": precip.get("sum_24h_mm"),
        "rainfall_window_mm": precip.get("sum_window_mm"),
        "window_hours": precip.get("window_hours"),
        "window_complete": precip.get("complete"),
        "data_kind": precip.get("data_kind"),
        "source": precip.get("source_name"),
        "source_url": precip.get("source_url"),
    }


def _exposure_evidence() -> dict:
    return {
        "available": False,
        "reason": "未接入居民点/道路/桥梁等承灾体数据，无法判断影响对象。",
    }


def _dedup_sources(sources: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in sources:
        key = (str(item.get("name") or ""), str(item.get("url") or ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _zone(
    *,
    hazard: str,
    region: str,
    area_id: str,
    category: str,
    method: str,
    geometry: dict,
    center: dict,
    historical_ids: list[str] | None = None,
    terrain: dict | None = None,
    spatial: dict | None = None,
    triggers: dict | None = None,
    sources: list[dict] | None = None,
    completeness: str = "partial",
    limitations: list[str] | None = None,
) -> dict:
    return {
        "hazard_type": hazard,
        "region": region,
        "area_id": area_id,
        "area_name": "",
        "area_label": {
            "historical": "历史灾害发生区",
            "terrain_focus": "地形重点关注区",
            "potential_impact": "潜在影响区",
        }.get(category, category),
        "category": category,
        "geometry": geometry,
        "center_coordinates": center,
        "identification_method": method,
        "historical_event_ids": historical_ids or [],
        "terrain_evidence": terrain or {},
        "spatial_evidence": spatial or {},
        "trigger_evidence": triggers or _trigger_evidence(None),
        "exposure_evidence": _exposure_evidence(),
        "evidence_sources": sources or [],
        "evidence_completeness": completeness,
        "limitations": limitations or [],
        "is_mock": False,
    }


def _historical_zones(
    hazard: str,
    region: str,
    events: list[dict],
    sub: SubGrid | None,
    slopes,
    aspects,
    *,
    method: str,
    limitations: list[str],
) -> list[dict]:
    zones: list[dict] = []
    for index, group in enumerate(_cluster_events(events), start=1):
        points = [(float(e["longitude"]), float(e["latitude"])) for e in group]
        center = _center_of(points)
        terrain = _cell_terrain(sub, center["latitude"], center["longitude"], slopes, aspects) if sub else {}
        years = sorted(str(e.get("time") or "")[:4] for e in group if e.get("time"))
        triggers = Counter(str(e.get("trigger") or "unknown") for e in group)
        spatial = {
            "event_count": len(group),
            "time_range": [years[0], years[-1]] if years else [],
            "triggers": dict(triggers),
            "cluster_radius_km": _CLUSTER_KM,
        }
        zones.append(
            _zone(
                hazard=hazard,
                region=region,
                area_id=f"{_PREFIX[hazard]}-H{index}",
                category="historical",
                method=method,
                geometry=_geometry(points),
                center=center,
                historical_ids=[str(e.get("event_id") or "") for e in group if e.get("event_id")],
                terrain=terrain,
                spatial=spatial,
                sources=_event_sources(group),
                completeness="partial" if terrain else "insufficient",
                limitations=limitations,
            )
        )
    return zones


def _trigger_of(event: dict) -> str:
    return str(event.get("trigger") or "").strip().lower()


def _avalanche_subtype(events: list[dict]) -> str:
    triggers = {_trigger_of(e) for e in events}
    if triggers & {"snowfall_snowmelt", "snowmelt", "snow"}:
        return "snow_avalanche"
    if triggers & {"ice", "ice_collapse", "glacier_collapse"}:
        return "ice_avalanche"
    if triggers & {"earthquake", "rockfall"}:
        return "rock_avalanche"
    return "undetermined"


def _build_landslide(region: str, events: list[dict], sub, slopes, aspects, environment) -> list[dict]:
    zones = _historical_zones(
        LANDSLIDE,
        region,
        events,
        sub,
        slopes,
        aspects,
        method="historical_landslide_cluster",
        limitations=_COMMON_LIMITATIONS[LANDSLIDE],
    )
    if sub is None or slopes is None:
        return zones
    curvature = _curvature_array(sub)
    qualifies = bytearray(sub.width * sub.height)
    for i, value in enumerate(sub.values):
        slope, bend = slopes[i], curvature[i]
        if not sub.valid(value) or slope is None or bend is None:
            continue
        if slope >= 25 and bend >= 0:
            qualifies[i] = 1
    comps = _components(sub, qualifies, min_cells=40)[:3]
    for index, cells in enumerate(comps, start=1):
        points = _component_points(sub, cells)
        zones.append(
            _zone(
                hazard=LANDSLIDE,
                region=region,
                area_id=f"LS-T{index}",
                category="terrain_focus",
                method="slope_curvature_screening",
                geometry=_geometry(points),
                center=_center_of(points),
                terrain=_component_metrics(sub, cells, slopes, aspects),
                spatial={
                    "screening_rule": "slope>=25° and Laplacian curvature>=0 (concave) and contiguous",
                    "note": "筛选参数只用于圈定候选坡体地形，不是风险阈值。",
                },
                sources=[{"name": "NASA SRTM", "url": sub.info.source_url, "type": "dem"}],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[LANDSLIDE],
            )
        )
    # 历史事件附近相似地形（只在事件落入 DEM 窗口时计算，避免跨区硬套）
    similar = 0
    for event in events:
        if similar >= 2:
            break
        idx = _cell_index(sub, event["latitude"], event["longitude"])
        if idx is None or slopes[idx] is None or aspects[idx] is None:
            continue
        center_slope, center_aspect = slopes[idx], aspects[idx]
        center_elev = sub.values[idx]
        w, h = sub.width, sub.height
        row, col = divmod(idx, w)
        span = max(2, round(2.0 / (sub.step_deg * 111.0)))
        matched: list[int] = []
        for r in range(max(0, row - span), min(h, row + span + 1)):
            for c in range(max(0, col - span), min(w, col + span + 1)):
                j = r * w + c
                if not sub.valid(sub.values[j]) or slopes[j] is None or aspects[j] is None:
                    continue
                if abs(slopes[j] - center_slope) > 10:
                    continue
                if abs(sub.values[j] - center_elev) > 300:
                    continue
                diff = abs(aspects[j] - center_aspect)
                if min(diff, 360 - diff) > 45:
                    continue
                matched.append(j)
        if len(matched) < 30:
            continue
        similar += 1
        points = _component_points(sub, matched)
        zones.append(
            _zone(
                hazard=LANDSLIDE,
                region=region,
                area_id=f"LS-S{similar}",
                category="terrain_focus",
                method="terrain_similarity_to_historical_event",
                geometry=_geometry(points),
                center=_center_of(points),
                historical_ids=[str(event.get("event_id") or "")],
                terrain=_component_metrics(sub, matched, slopes, aspects),
                spatial={
                    "similarity_rule": "elevation±300m, slope±10°, aspect±45°, within ~2km of event",
                    "reference_event": {
                        "event_id": event.get("event_id"),
                        "latitude": event.get("latitude"),
                        "longitude": event.get("longitude"),
                    },
                },
                sources=[{"name": "NASA SRTM", "url": sub.info.source_url, "type": "dem"}, *_event_sources([event])],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[LANDSLIDE],
            )
        )
    return zones


def _build_rockfall(region: str, events: list[dict], sub, slopes, aspects) -> list[dict]:
    zones = _historical_zones(
        ROCKFALL,
        region,
        events,
        sub,
        slopes,
        aspects,
        method="historical_rockfall_cluster",
        limitations=_COMMON_LIMITATIONS[ROCKFALL],
    )
    if sub is None or slopes is None:
        return zones
    qualifies = bytearray(sub.width * sub.height)
    for i, value in enumerate(sub.values):
        if sub.valid(value) and slopes[i] is not None and slopes[i] >= 45:
            qualifies[i] = 1
    comps = _components(sub, qualifies, min_cells=10)[:3]
    for index, cells in enumerate(comps, start=1):
        points = _component_points(sub, cells)
        metrics = _component_metrics(sub, cells, slopes, aspects)
        start = max(cells, key=lambda i: sub.values[i] if sub.valid(sub.values[i]) else -9999)
        r, c = divmod(start, sub.width)
        path = ta.descent_path(sub, r, c, max_steps=128)
        zones.append(
            _zone(
                hazard=ROCKFALL,
                region=region,
                area_id=f"RF-T{index}",
                category="terrain_focus",
                method="steep_slope_component",
                geometry=_geometry(points),
                center=_center_of(points),
                terrain=metrics,
                spatial={
                    "screening_rule": "slope>=45° contiguous cells",
                    "steep_cell_count": len(cells),
                    "movement_path": {
                        "available": path.get("available"),
                        "length_km": path.get("length_km"),
                        "drop_m": path.get("drop_m"),
                        "end": path.get("end"),
                    },
                    "note": "陡崖地形不等于危岩；路径为地形代理。",
                },
                sources=[{"name": "NASA SRTM", "url": sub.info.source_url, "type": "dem"}],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[ROCKFALL],
            )
        )
    return zones


def _build_debris_flow(region: str, events: list[dict], sub, slopes, aspects, terrain: dict | None) -> list[dict]:
    zones = _historical_zones(
        DEBRIS_FLOW,
        region,
        events,
        sub,
        slopes,
        aspects,
        method="historical_debris_flow_cluster",
        limitations=_COMMON_LIMITATIONS[DEBRIS_FLOW],
    )
    hydrology = (terrain or {}).get("hydrological_features") or {}
    if not hydrology.get("available") and sub is not None:
        hydrology = ta.hydrology(sub)
    if not hydrology.get("available"):
        return zones
    channel = hydrology.get("channel") or {}
    profile = channel.get("profile") or []
    if len(profile) >= 2:
        coords = [(float(p["longitude"]), float(p["latitude"])) for p in profile]
        zones.append(
            _zone(
                hazard=DEBRIS_FLOW,
                region=region,
                area_id="DF-T1",
                category="terrain_focus",
                method="dem_channel_gradient",
                geometry={"type": "LineString", "coordinates": [[round(lon, 6), round(lat, 6)] for lon, lat in coords], "crs": "EPSG:4326"},
                center=_center_of(coords),
                terrain={
                    "channel_start_elevation_m": profile[0].get("elevation_m"),
                    "channel_end_elevation_m": profile[-1].get("elevation_m"),
                },
                spatial={
                    "basin_area_km2": (hydrology.get("basin") or {}).get("area_km2"),
                    "channel_length_km": channel.get("main_length_km"),
                    "channel_gradient": channel.get("gradient"),
                    "cell_area_km2": hydrology.get("cell_area_km2"),
                    "screening_rule": "Hydrology from DEM: priority-flood + D8 + accumulation; channel threshold 2% of basin",
                    "note": "DEM 提取沟道不是现场确认的泥石流沟。",
                },
                sources=[{"name": "NASA SRTM", "url": (sub.info.source_url if sub else ""), "type": "dem"}],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[DEBRIS_FLOW],
            )
        )
    outlet = (hydrology.get("basin") or {}).get("outlet") or {}
    if outlet.get("latitude") is not None:
        zones.append(
            _zone(
                hazard=DEBRIS_FLOW,
                region=region,
                area_id="DF-T2",
                category="terrain_focus",
                method="dem_basin_outlet",
                geometry={"type": "Point", "coordinates": [outlet["longitude"], outlet["latitude"]], "crs": "EPSG:4326"},
                center={"latitude": outlet["latitude"], "longitude": outlet["longitude"]},
                terrain={"outlet_elevation_m": outlet.get("elevation_m")},
                spatial={
                    "basin_area_km2": (hydrology.get("basin") or {}).get("area_km2"),
                    "note": "沟口/出口为 DEM 汇流出口，不是调查确认的沟口位置。",
                },
                sources=[{"name": "NASA SRTM", "url": (sub.info.source_url if sub else ""), "type": "dem"}],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[DEBRIS_FLOW],
            )
        )
    return zones


def _build_avalanche(region: str, events: list[dict], sub, slopes, aspects) -> list[dict]:
    zones = _historical_zones(
        AVALANCHE,
        region,
        events,
        sub,
        slopes,
        aspects,
        method="historical_avalanche_cluster",
        limitations=_COMMON_LIMITATIONS[AVALANCHE],
    )
    for zone in zones:
        ids = zone["historical_event_ids"]
        group = [e for e in events if str(e.get("event_id") or "") in ids]
        zone["spatial_evidence"]["subtype"] = _avalanche_subtype(group)
        zone["spatial_evidence"]["subtype_basis"] = "trigger field only; no ice/snow/rock stability data"
        zone["limitations"] = [*list(zone["limitations"]), "历史事件的冰/雪/岩亚型只能按触发字段粗分，可能误分。"]
    if sub is None or slopes is None:
        return zones
    qualifies = bytearray(sub.width * sub.height)
    for i, value in enumerate(sub.values):
        if sub.valid(value) and value >= 4500 and slopes[i] is not None and 30 <= slopes[i] <= 45:
            qualifies[i] = 1
    comps = _components(sub, qualifies, min_cells=10)[:3]
    for index, cells in enumerate(comps, start=1):
        points = _component_points(sub, cells)
        metrics = _component_metrics(sub, cells, slopes, aspects)
        start = max(cells, key=lambda i: sub.values[i])
        r, c = divmod(start, sub.width)
        path = ta.descent_path(sub, r, c, max_steps=160)
        zones.append(
            _zone(
                hazard=AVALANCHE,
                region=region,
                area_id=f"AV-T{index}",
                category="terrain_focus",
                method="high_altitude_steep_slope",
                geometry=_geometry(points),
                center=_center_of(points),
                terrain=metrics,
                spatial={
                    "screening_rule": "elevation>=4500m and 30°<=slope<=45° contiguous",
                    "subtype": "undetermined",
                    "subtype_basis": "terrain only; ice/snow/rock stability unavailable",
                    "movement_path": {
                        "available": path.get("available"),
                        "length_km": path.get("length_km"),
                        "drop_m": path.get("drop_m"),
                        "end": path.get("end"),
                    },
                },
                sources=[{"name": "NASA SRTM", "url": sub.info.source_url, "type": "dem"}],
                completeness="partial",
                limitations=_COMMON_LIMITATIONS[AVALANCHE],
            )
        )
    return zones


def _build_lake_outburst(region: str, events: list[dict], sub, slopes, aspects) -> list[dict]:
    zones = _historical_zones(
        LAKE_OUTBURST,
        region,
        events,
        sub,
        slopes,
        aspects,
        method="historical_glof_cluster",
        limitations=_COMMON_LIMITATIONS[LAKE_OUTBURST],
    )
    for zone in zones:
        zone["spatial_evidence"]["subtype"] = "glof_historical"
        zone["spatial_evidence"]["potential_lake"] = "not_derived"
        zone["spatial_evidence"]["reason_no_potential_lake"] = "无冰湖面/坝体/冰川矢量，DEM 低洼区不能当作冰湖。"
        ids = set(zone["historical_event_ids"])
        names = sorted(
            {
                str(e.get("lake_name") or "").strip()
                for e in events
                if str(e.get("event_id") or "") in ids and str(e.get("lake_name") or "").strip()
            }
        )
        zone["spatial_evidence"]["lake_names"] = names
        if len(names) == 1:
            zone["area_name"] = names[0]
            zone["spatial_evidence"]["area_name_basis"] = "GLOF 历史目录 lake_name 字段（仅历史事件名，不代表当前湖体范围）"
    return zones


def identify_danger_zones(
    hazard_type: str,
    region: str,
    events: list,
    terrain: dict | None = None,
    environment: dict | None = None,
    *,
    loader=fetch_dem,
    radius: float | None = None,
    max_event_distance_km: float | None = None,
) -> dict:
    """按灾种识别重点区域；失败/缺数据返回原因，不生成假区域。

    【阶段 18 修正】
    1. 事件必须落在研究区中心点的一定距离内才算本地证据——现状审计发现远在尼泊尔、四川的
       事件曾被标成「本区域历史灾害发生区」；
    2. 截断到 `_MAX_ZONES` 时按证据完整度排序，**不再让历史簇把地形筛查结果挤掉**；
    3. 全部区域证据都不足时 `available=False`（不再出现"有区域但全都不可信"却标可用）。
    """
    events = _valid_events(events)
    terrain = terrain or {}
    point = terrain.get("point") or {}
    center = None
    if point.get("latitude") is not None:
        center = {"latitude": point["latitude"], "longitude": point["longitude"]}
    else:
        try:
            from aegis.agents.hazards.data_agent.tools.live_precipitation import PrecipError, resolve_point

            center = resolve_point(region)
        except PrecipError:
            center = None

    # 距离门限：默认取地形半径的 4 倍且不小于 60 km；调用方可传研究区半径
    gate_km = max_event_distance_km if max_event_distance_km and max_event_distance_km > 0 else max(radius_km() * 4.0, 60.0)
    dropped_far_events = 0
    if center is not None:
        from aegis.agents.hazards.data_agent.tools.request_area import distance_km

        kept = []
        for event in events:
            latitude, longitude = event.get("latitude"), event.get("longitude")
            if latitude is None or longitude is None:
                kept.append(event)
                continue
            try:
                if distance_km(center["latitude"], center["longitude"], float(latitude), float(longitude)) > gate_km:
                    dropped_far_events += 1
                    continue
            except (TypeError, ValueError):
                kept.append(event)
                continue
            kept.append(event)
        events = kept

    sub: SubGrid | None = None
    dem_reason = ""
    terrain_disabled = os.environ.get("AEGIS_TERRAIN_ENABLED", "1").strip().lower() in ("0", "false", "off", "no")
    if center is not None and not terrain_disabled:
        try:
            sub = loader(center["latitude"], center["longitude"], radius if radius is not None else radius_km())
        except DemError as exc:
            dem_reason = str(exc)
        except Exception as exc:  # 防御：不把未知异常伪装成数据
            dem_reason = f"DEM 加载异常：{type(exc).__name__}"
    elif terrain_disabled:
        dem_reason = "地形取数已关闭（AEGIS_TERRAIN_ENABLED=0）"

    slopes = aspects = None
    if sub is not None:
        slopes, aspects, _ = ta.slope_aspect(sub)

    if hazard_type == LANDSLIDE:
        zones = _build_landslide(region, events, sub, slopes, aspects, environment)
    elif hazard_type == ROCKFALL:
        zones = _build_rockfall(region, events, sub, slopes, aspects)
    elif hazard_type == DEBRIS_FLOW:
        zones = _build_debris_flow(region, events, sub, slopes, aspects, terrain)
    elif hazard_type == AVALANCHE:
        zones = _build_avalanche(region, events, sub, slopes, aspects)
    elif hazard_type == LAKE_OUTBURST:
        zones = _build_lake_outburst(region, events, sub, slopes, aspects)
    else:
        zones = []

    for zone in zones:
        zone["trigger_evidence"] = _trigger_evidence(environment)
        if sub is not None and zone.get("terrain_evidence"):
            zone["evidence_sources"] = _dedup_sources(
                [
                    {"name": "NASA SRTM", "url": sub.info.source_url, "type": "dem", "fetched_at": sub.info.fetched_at},
                    *zone.get("evidence_sources", []),
                ]
            )

    # 先按证据完整度、再按"是否有地形证据"排序，避免历史簇挤掉地形筛查结果
    _completeness_rank = {"complete": 0, "partial": 1, "insufficient": 2}
    zones.sort(
        key=lambda zone: (
            _completeness_rank.get(str(zone.get("evidence_completeness") or ""), 3),
            0 if zone.get("terrain_evidence") else 1,
        )
    )
    truncated_zones = max(0, len(zones) - _MAX_ZONES)
    zones = zones[:_MAX_ZONES]
    counts = Counter(zone["category"] for zone in zones)
    unavailable = []
    if hazard_type == LAKE_OUTBURST:
        unavailable.extend(
            [
                {"feature": "lake_polygon", "reason": "没有可靠的冰湖分布矢量；不能用 DEM 低洼区代替冰湖。"},
                {"feature": "moraine_dam_geometry", "reason": "没有坝体几何/坝高/材料数据，无法评估坝体稳定性。"},
                {"feature": "glacier_extent", "reason": "没有冰川边界数据，无法计算冰湖-冰川空间关系。"},
            ]
        )
    if sub is None:
        unavailable.append({"feature": "dem", "reason": dem_reason or "没有可用的 DEM 覆盖该区域"})
    if hazard_type == DEBRIS_FLOW and not any(
        zone["identification_method"] in {"dem_channel_gradient", "dem_basin_outlet"} for zone in zones
    ):
        unavailable.append({"feature": "hydrology", "reason": "DEM 水文不可用，无法提取沟道/沟口。"})
    unavailable.append({"feature": "exposure", "reason": "未接入居民点/道路/桥梁数据，无法识别受影响对象。"})

    capabilities = spatial_data_summary()
    # 全部区域证据都不足时不能标"可用"（现状审计：8 个区域全是 insufficient 却 available=True）
    all_insufficient = bool(zones) and all(str(zone.get("evidence_completeness") or "") == "insufficient" for zone in zones)
    return {
        "available": bool(zones) and not all_insufficient,
        "all_zones_insufficient": all_insufficient,
        "event_distance_gate_km": gate_km,
        "dropped_far_events": dropped_far_events,
        "truncated_zones": truncated_zones,
        "hazard_type": hazard_type,
        "region": region,
        "zones": zones,
        "zone_counts": {
            "historical": counts.get("historical", 0),
            "terrain_focus": counts.get("terrain_focus", 0),
            "potential_impact": counts.get("potential_impact", 0),
            "total": len(zones),
        },
        "unavailable": unavailable,
        "data_capabilities": {
            "verified": capabilities["verified"],
            "not_ingested": capabilities["not_ingested"],
            "unavailable": capabilities["unavailable"],
        },
        "is_mock": False,
        "generated_at": datetime.now(UTC).isoformat(),
        "method_note": ("历史区=事件点空间聚集；地形关注区=DEM/水文筛选；潜在影响区需专业模型与承灾体数据，本阶段未生成。"),
    }


__all__ = ["identify_danger_zones"]
