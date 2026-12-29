"""共享地形指标计算（纯标准库，基于裁剪后的 SRTM 子网格）。

实现边界（诚实标注）：
- 坡度/坡向用 Horn 3×3 差分；坡向定义为**下坡方向**（0=北，90=东）。
- 曲率是离散拉普拉斯（1/m，正=局部低洼/凹，负=局部凸起），只作相对比较。
- 起伏度用窗口内 max-min；粗糙度用 TRI（与 8 邻域高差绝对值的均值）。
- 水文用 priority-flood 填洼 + D8 + 汇流累积；汇流累积按"每格 1 个单位"计，
  未做降雨权重/部分汇流；平坦区处理是近似的，结果标注方法学限制。
- 所有派生量在空洞（-32768）上返回 None，**不补 0**。
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Sequence

from aegis.agents.hazards.data_agent.tools.terrain_dem import SubGrid

#: 8 邻域：(-1,-1) 西北 … 顺时针；(dr, dc, 对角?)
NEIGHBORS = (
    (-1, -1, True),
    (-1, 0, False),
    (-1, 1, True),
    (0, 1, False),
    (1, 1, True),
    (1, 0, False),
    (1, -1, True),
    (0, -1, False),
)


def _percentile(sorted_values: Sequence[float], q: float, *, decimals: int | None = None) -> float | None:
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, round((len(sorted_values) - 1) * q)))
    value = sorted_values[index]
    return value if decimals is None else round(value, decimals)


def base_stats(sub: SubGrid) -> dict:
    """高程统计 + 空洞统计（缺失不填 0）。"""
    valid = [v for v in sub.values if sub.valid(v)]
    missing = len(sub.values) - len(valid)
    if not valid:
        return {
            "valid_cells": 0,
            "missing_cells": missing,
            "missing_ratio": 1.0,
            "elevation_m": None,
        }
    ordered = sorted(valid)
    mean = math.fsum(ordered) / len(ordered)
    variance = math.fsum((v - mean) ** 2 for v in ordered) / len(ordered)
    return {
        "valid_cells": len(valid),
        "missing_cells": missing,
        "missing_ratio": round(missing / len(sub.values), 4),
        "elevation_m": {
            "min": ordered[0],
            "max": ordered[-1],
            "mean": round(mean, 1),
            "median": _percentile(ordered, 0.5),
            "p10": _percentile(ordered, 0.1),
            "p90": _percentile(ordered, 0.9),
            "std": round(math.sqrt(variance), 1),
            "relief_m": ordered[-1] - ordered[0],
        },
    }


def hypsometry(sub: SubGrid, bands: tuple[tuple[float, float | None, str], ...] | None = None) -> dict:
    """按高程带统计面积占比（只统计有效格）。"""
    bands = bands or (
        (-math.inf, 3000.0, "below_3000m"),
        (3000.0, 4000.0, "3000_4000m"),
        (4000.0, 5000.0, "4000_5000m"),
        (5000.0, math.inf, "above_5000m"),
    )
    counts = {label: 0 for _, _, label in bands}
    valid = 0
    for value in sub.values:
        if not sub.valid(value):
            continue
        valid += 1
        for low, high, label in bands:
            if low <= value and (high is None or value < high):
                counts[label] += 1
                break
    return {
        "valid_cells": valid,
        "bands": {label: round(count / valid, 4) if valid else None for label, count in counts.items()},
    }


def slope_aspect(sub: SubGrid) -> tuple[list[float | None], list[float | None], dict]:
    """Horn 3×3 求坡度（度）与下坡坡向（度，0=北）。边界/含空洞邻域返回 None。"""
    w, h = sub.width, sub.height
    dx, dy = sub.cell_size_m()
    z = sub.values
    slope: list[float | None] = [None] * (w * h)
    aspect: list[float | None] = [None] * (w * h)
    valid_slopes: list[float] = []
    for r in range(1, h - 1):
        row = r * w
        for c in range(1, w - 1):
            i = row + c
            z0 = z[i]
            if not sub.valid(z0):
                continue
            z_nw, z_n, z_ne = z[i - w - 1], z[i - w], z[i - w + 1]
            z_w, z_e = z[i - 1], z[i + 1]
            z_sw, z_s, z_se = z[i + w - 1], z[i + w], z[i + w + 1]
            if not (
                sub.valid(z_nw)
                and sub.valid(z_n)
                and sub.valid(z_ne)
                and sub.valid(z_w)
                and sub.valid(z_e)
                and sub.valid(z_sw)
                and sub.valid(z_s)
                and sub.valid(z_se)
            ):
                continue
            dz_dx = ((z_ne + 2 * z_e + z_se) - (z_nw + 2 * z_w + z_sw)) / (8 * dx)
            dz_dy = ((z_nw + 2 * z_n + z_ne) - (z_sw + 2 * z_s + z_se)) / (8 * dy)
            grad = math.hypot(dz_dx, dz_dy)
            slope_deg = math.degrees(math.atan(grad))
            slope[i] = slope_deg
            # 下坡方向：(-dz_dx, -dz_dy) 的方位角（从北顺时针）
            bearing = (math.degrees(math.atan2(-dz_dx, -dz_dy)) + 360.0) % 360.0
            aspect[i] = bearing
            valid_slopes.append(slope_deg)
    ordered = sorted(valid_slopes)
    stats = {
        "valid_cells": len(ordered),
        "mean_deg": round(math.fsum(ordered) / len(ordered), 2) if ordered else None,
        "median_deg": _percentile(ordered, 0.5, decimals=2),
        "max_deg": round(ordered[-1], 2) if ordered else None,
        "p90_deg": _percentile(ordered, 0.9, decimals=2),
    }
    return slope, aspect, stats


def aspect_distribution(aspects: list[float | None]) -> dict:
    """8 方位面积占比（下坡方向）。"""
    labels = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    counts = dict.fromkeys(labels, 0)
    total = 0
    for value in aspects:
        if value is None:
            continue
        total += 1
        index = int(((value + 22.5) % 360.0) // 45.0)
        counts[labels[index]] += 1
    return {
        "valid_cells": total,
        "sectors": {label: round(count / total, 4) if total else None for label, count in counts.items()},
        "dominant": max(counts, key=counts.__getitem__) if total else None,
    }


def slope_bands(slopes: list[float | None]) -> dict:
    valid = [s for s in slopes if s is not None]
    total = len(valid)
    if not total:
        return {"valid_cells": 0, "ratios": None}
    return {
        "valid_cells": total,
        "ratios": {
            "lt15": round(sum(1 for s in valid if s < 15) / total, 4),
            "15_30": round(sum(1 for s in valid if 15 <= s < 30) / total, 4),
            "30_45": round(sum(1 for s in valid if 30 <= s < 45) / total, 4),
            "ge45": round(sum(1 for s in valid if s >= 45) / total, 4),
        },
        "max_deg": round(max(valid), 2),
    }


def ruggedness(sub: SubGrid) -> dict:
    """TRI：与 8 邻域高差绝对值的均值（m）。"""
    w, h = sub.width, sub.height
    z = sub.values
    values: list[float] = []
    for r in range(1, h - 1):
        for c in range(1, w - 1):
            i = r * w + c
            if not sub.valid(z[i]):
                continue
            diffs = []
            ok = True
            for dr, dc, _ in NEIGHBORS:
                nv = z[(r + dr) * w + (c + dc)]
                if not sub.valid(nv):
                    ok = False
                    break
                diffs.append(abs(z[i] - nv))
            if ok:
                values.append(math.fsum(diffs) / len(diffs))
    if not values:
        return {"valid_cells": 0, "mean_m": None, "p90_m": None}
    ordered = sorted(values)
    return {
        "valid_cells": len(values),
        "mean_m": round(math.fsum(ordered) / len(ordered), 2),
        "p90_m": _percentile(ordered, 0.9, decimals=2),
    }


def curvature(sub: SubGrid) -> dict:
    """离散拉普拉斯曲率（1/m）；正值=局部凹（低洼），负值=局部凸。"""
    w, h = sub.width, sub.height
    dx, dy = sub.cell_size_m()
    z = sub.values
    values: list[float] = []
    for r in range(1, h - 1):
        for c in range(1, w - 1):
            i = r * w + c
            if not sub.valid(z[i]):
                continue
            z_n, z_s, z_w, z_e = z[i - w], z[i + w], z[i - 1], z[i + 1]
            if not (sub.valid(z_n) and sub.valid(z_s) and sub.valid(z_w) and sub.valid(z_e)):
                continue
            values.append((z_n + z_s + z_w + z_e - 4 * z[i]) / (dx * dy))
    if not values:
        return {"valid_cells": 0, "mean_per_m": None, "concave_ratio": None, "convex_ratio": None}
    mean = math.fsum(values) / len(values)
    return {
        "valid_cells": len(values),
        "mean_per_m": round(mean, 8),
        "concave_ratio": round(sum(1 for v in values if v > 0) / len(values), 4),
        "convex_ratio": round(sum(1 for v in values if v < 0) / len(values), 4),
    }


def hillshade_grid(sub: SubGrid, slopes: list[float | None], aspects: list[float | None], max_cells: int = 48) -> dict:
    """下采样地形阴影（0–255），供前端/报告做可视化，不参与数值定级。"""
    w, h = sub.width, sub.height
    block = max(1, math.ceil(max(w, h) / max_cells))
    out_w, out_h = math.ceil(w / block), math.ceil(h / block)
    azimuth = math.radians(315.0)
    zenith = math.radians(45.0)
    values: list[int] = []
    for br in range(out_h):
        for bc in range(out_w):
            shades = []
            for r in range(br * block, min((br + 1) * block, h)):
                for c in range(bc * block, min((bc + 1) * block, w)):
                    i = r * w + c
                    slope_deg, aspect_deg = slopes[i], aspects[i]
                    if slope_deg is None or aspect_deg is None:
                        continue
                    aspect = math.radians(aspect_deg)
                    slope_rad = math.radians(slope_deg)
                    shade = 255.0 * (
                        math.cos(zenith) * math.cos(slope_rad) + math.sin(zenith) * math.sin(slope_rad) * math.cos(azimuth - aspect)
                    )
                    shades.append(max(0.0, min(255.0, shade)))
            values.append(round(math.fsum(shades) / len(shades)) if shades else -1)
    return {
        "width": out_w,
        "height": out_h,
        "block_cells": block,
        "values": values,
        "azimuth_deg": 315,
        "altitude_deg": 45,
        "nodata": -1,
    }


def elevation_extremes(sub: SubGrid) -> dict:
    """最高/最低点（局部坡顶/坡脚的可计算代理，非地貌单元划分）。"""
    best = None
    worst = None
    for r in range(sub.height):
        for c in range(sub.width):
            value = sub.value(r, c)
            if not sub.valid(value):
                continue
            if best is None or value > best[0]:
                best = (value, r, c)
            if worst is None or value < worst[0]:
                worst = (value, r, c)
    if best is None or worst is None:
        return {"summit": None, "base": None, "height_diff_m": None}
    lat1, lon1 = sub.lat_lon(best[1], best[2])
    lat2, lon2 = sub.lat_lon(worst[1], worst[2])
    return {
        "summit": {"elevation_m": best[0], "latitude": round(lat1, 6), "longitude": round(lon1, 6)},
        "base": {"elevation_m": worst[0], "latitude": round(lat2, 6), "longitude": round(lon2, 6)},
        "height_diff_m": best[0] - worst[0],
    }


def _sample_cell(sub: SubGrid, lat: float, lon: float) -> tuple[int, int] | None:
    row = round((sub.lat_north - lat) / sub.step_deg)
    col = round((lon - sub.lon_west) / sub.step_deg)
    if 0 <= row < sub.height and 0 <= col < sub.width:
        return row, col
    return None


def profile(
    sub: SubGrid,
    center_lat: float,
    center_lon: float,
    bearing_deg: float,
    length_km: float,
    samples: int = 64,
) -> dict:
    """沿指定方位过中心点的地形剖面。"""
    bearing = math.radians(bearing_deg)
    east, north = math.sin(bearing), math.cos(bearing)
    # 每步大致 1 个像元，避免重复取同一格
    _, dy = sub.cell_size_m()
    step_km = max(0.03, dy / 1000.0)
    half = length_km / 2
    points: list[dict] = []
    distance = -half
    while distance <= half + 1e-9 and len(points) < samples * 4:
        lat = center_lat + north * distance / 111.0
        lon = center_lon + east * distance / (111.0 * max(0.2, math.cos(math.radians(center_lat))))
        cell = _sample_cell(sub, lat, lon)
        value = sub.value(*cell) if cell else None
        points.append(
            {
                "distance_km": round(distance, 3),
                "latitude": round(lat, 6),
                "longitude": round(lon, 6),
                "elevation_m": value if value is not None and sub.valid(value) else None,
            }
        )
        distance += step_km
    if len(points) > samples:
        stride = max(1, len(points) // samples)
        points = points[::stride][:samples]
    valid = [p["elevation_m"] for p in points if p["elevation_m"] is not None]
    return {
        "bearing_deg": round(bearing_deg, 1),
        "length_km": round(length_km, 2),
        "samples": points,
        "min_m": min(valid) if valid else None,
        "max_m": max(valid) if valid else None,
        "missing_points": sum(1 for p in points if p["elevation_m"] is None),
    }


def descent_path(sub: SubGrid, start_row: int | None = None, start_col: int | None = None, max_steps: int = 256) -> dict:
    """从起点沿最陡下坡走（D8，未填洼）：地形运动路径代理，不是物理模型。"""
    w, h = sub.width, sub.height
    if start_row is None or start_col is None:
        best = None
        for r in range(h):
            for c in range(w):
                value = sub.value(r, c)
                if sub.valid(value) and (best is None or value > best[0]):
                    best = (value, r, c)
        if best is None:
            return {"available": False, "reason": "没有有效高程格点"}
        row, col = best[1], best[2]
    else:
        row, col = start_row, start_col
    dx, dy = sub.cell_size_m()
    start_lat, start_lon = sub.lat_lon(row, col)
    path = []
    length_m = 0.0
    start_elev = sub.value(row, col)
    for step in range(max_steps):
        elev = sub.value(row, col)
        if not sub.valid(elev):
            break
        lat, lon = sub.lat_lon(row, col)
        if step % max(1, max_steps // 32) == 0 or step == 0:
            path.append(
                {"latitude": round(lat, 6), "longitude": round(lon, 6), "elevation_m": elev, "distance_km": round(length_m / 1000, 3)}
            )
        steepest = None
        for dr, dc, diagonal in NEIGHBORS:
            nr, nc = row + dr, col + dc
            if not (0 <= nr < h and 0 <= nc < w):
                continue
            nv = sub.value(nr, nc)
            if not sub.valid(nv):
                continue
            step_drop = elev - nv
            if step_drop <= 0:
                continue
            dist = math.hypot(dx, dy) if diagonal else (dx if dc else dy)
            slope = step_drop / dist
            if steepest is None or slope > steepest[0]:
                steepest = (slope, nr, nc, dist, nv)
        if steepest is None:
            break
        _, row, col, dist, _ = steepest
        length_m += dist
    end_elev = sub.value(row, col)
    drop = start_elev - end_elev if sub.valid(end_elev) else None
    return {
        "available": True,
        "start": {"latitude": round(start_lat, 6), "longitude": round(start_lon, 6), "elevation_m": start_elev},
        "path": path,
        "length_km": round(length_m / 1000, 3),
        "drop_m": drop,
        "mean_gradient_deg": round(math.degrees(math.atan(drop / length_m)), 2) if drop is not None and length_m > 0 else None,
        "end": {
            "latitude": round(sub.lat_lon(row, col)[0], 6),
            "longitude": round(sub.lat_lon(row, col)[1], 6),
            "elevation_m": end_elev if sub.valid(end_elev) else None,
        },
        "method": "D8 steepest-descent on raw SRTM (no depression filling)",
        "note": "地形路径代理：未考虑冰川/雪崩动力学、植被与障碍物，不能当作运动距离预测。",
    }


def hydrology(sub: SubGrid, channel_fraction: float = 0.02) -> dict:
    """priority-flood 填洼 + D8 + 汇流累积 + 主沟道。"""
    w, h = sub.width, sub.height
    n = w * h
    z = sub.values
    valid = [sub.valid(v) for v in z]
    missing = sum(1 for ok in valid if not ok)
    if missing / n > 0.05:
        return {"available": False, "reason": f"空洞比例 {missing / n:.1%} 过高，跳过水文计算（不插值）"}

    filled = list(z)
    visited = bytearray(n)
    heap: list[tuple[int, int]] = []
    for c in range(w):
        for r in (0, h - 1):
            i = r * w + c
            if valid[i]:
                visited[i] = 1
                heapq.heappush(heap, (filled[i], i))
    for r in range(1, h - 1):
        for c in (0, w - 1):
            i = r * w + c
            if valid[i]:
                visited[i] = 1
                heapq.heappush(heap, (filled[i], i))
    while heap:
        elev, i = heapq.heappop(heap)
        r, c = divmod(i, w)
        for dr, dc, _ in NEIGHBORS:
            nr, nc = r + dr, c + dc
            if not (0 <= nr < h and 0 <= nc < w):
                continue
            j = nr * w + nc
            if not valid[j] or visited[j]:
                continue
            visited[j] = 1
            filled[j] = max(z[j], elev)
            heapq.heappush(heap, (filled[j], j))

    dx, dy = sub.cell_size_m()
    downstream = [-1] * n
    downstream_dist = [0.0] * n
    for r in range(1, h - 1):
        for c in range(1, w - 1):
            i = r * w + c
            if not valid[i]:
                continue
            best = None
            for dr, dc, diagonal in NEIGHBORS:
                nr, nc = r + dr, c + dc
                j = nr * w + nc
                if not valid[j]:
                    continue
                drop = filled[i] - filled[j]
                if drop <= 0:
                    continue
                dist = math.hypot(dx, dy) if diagonal else (dx if dc else dy)
                slope = drop / dist
                if best is None or slope > best[0]:
                    best = (slope, j, dist)
            if best is not None:
                downstream[i] = best[1]
                downstream_dist[i] = best[2]

    order = sorted((i for i in range(n) if valid[i]), key=lambda i: filled[i], reverse=True)
    acc = [0.0] * n
    for i in order:
        acc[i] += 1.0
        j = downstream[i]
        if j >= 0:
            acc[j] += acc[i]

    boundary = []
    for c in range(w):
        for r in (0, h - 1):
            i = r * w + c
            if valid[i]:
                boundary.append(i)
    for r in range(1, h - 1):
        for c in (0, w - 1):
            i = r * w + c
            if valid[i]:
                boundary.append(i)
    if not boundary:
        return {"available": False, "reason": "没有有效的边界出水口"}
    outlet = max(boundary, key=lambda i: acc[i])
    cell_area_km2 = (dx * dy) / 1_000_000.0
    basin_cells = round(acc[outlet])
    basin_area_km2 = basin_cells * cell_area_km2

    upstream: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        j = downstream[i]
        if j >= 0:
            upstream[j].append(i)
    basin = set()
    stack = [outlet]
    while stack:
        i = stack.pop()
        if i in basin:
            continue
        basin.add(i)
        stack.extend(upstream[i])

    threshold = max(20.0, basin_cells * channel_fraction)
    channel = [i for i in basin if acc[i] >= threshold]
    channel_length_m = 0.0
    channel_profile = []
    gradient = None
    if channel:
        start = max(channel, key=lambda i: filled[i])
        path = [start]
        seen = set()
        cur = start
        while downstream[cur] >= 0 and cur not in seen and len(path) < n:
            seen.add(cur)
            nxt = downstream[cur]
            channel_length_m += downstream_dist[cur]
            path.append(nxt)
            cur = nxt
        step = max(1, len(path) // 32)
        channel_profile = [
            {
                "distance_km": round(sum(downstream_dist[p] for p in path[:k]) / 1000, 3),
                "elevation_m": filled[path[k]],
                "latitude": round(sub.lat_lon(*divmod(path[k], w))[0], 6),
                "longitude": round(sub.lat_lon(*divmod(path[k], w))[1], 6),
            }
            for k in range(0, len(path), step)
        ]
        drop = filled[start] - filled[outlet]
        if channel_length_m > 0:
            gradient = {
                "drop_m": drop,
                "length_km": round(channel_length_m / 1000, 3),
                "mean_gradient_deg": round(math.degrees(math.atan(drop / channel_length_m)), 2),
                "m_per_km": round(drop / (channel_length_m / 1000), 1),
            }
    lat_o, lon_o = sub.lat_lon(*divmod(outlet, w))
    return {
        "available": True,
        "method": "priority-flood fill + D8 + unit-contribution accumulation",
        "basin": {
            "cell_count": basin_cells,
            "area_km2": round(basin_area_km2, 3),
            "outlet": {"latitude": round(lat_o, 6), "longitude": round(lon_o, 6), "elevation_m": z[outlet]},
            "min_elevation_m": min(filled[i] for i in basin),
            "max_elevation_m": max(filled[i] for i in basin),
        },
        "channel": {
            "threshold_cells": round(threshold, 1),
            "cell_count": len(channel),
            "main_length_km": round(channel_length_m / 1000, 3),
            "gradient": gradient,
            "profile": channel_profile,
        },
        "max_accumulation_cells": round(acc[outlet]),
        "cell_area_km2": round(cell_area_km2, 8),
        "caveats": [
            "汇流累积按每格 1 个单位计，未叠加降雨权重；",
            "填洼/平坦区按 D8 近似，沟道起始阈值是方法学参数，不是规范阈值；",
            "空洞不插值，比例过高时整体跳过。",
        ],
    }


def high_altitude_metrics(sub: SubGrid, slopes: list[float | None], threshold_m: float = 4500.0) -> dict:
    """高海拔面积占比与高海拔陡坡占比（供雪崩/冰湖）。"""
    high = 0
    high_steep = 0
    high_slopes = 0
    valid = 0
    for i, value in enumerate(sub.values):
        if not sub.valid(value):
            continue
        valid += 1
        if value >= threshold_m:
            high += 1
            slope = slopes[i]
            if slope is not None:
                high_slopes += 1
                if slope >= 30:
                    high_steep += 1
    return {
        "threshold_m": threshold_m,
        "high_altitude_ratio": round(high / valid, 4) if valid else None,
        "steep_ratio_in_high": round(high_steep / high_slopes, 4) if high_slopes else None,
    }


__all__ = [
    "aspect_distribution",
    "base_stats",
    "curvature",
    "descent_path",
    "elevation_extremes",
    "high_altitude_metrics",
    "hillshade_grid",
    "hydrology",
    "hypsometry",
    "profile",
    "ruggedness",
    "slope_aspect",
    "slope_bands",
]
