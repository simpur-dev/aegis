"""共享 DEM 取数（AWS Terrain Tiles / Skadi，1 角秒）。

设计约束（与项目现状一致）：
- 运行环境没有 numpy/rasterio/GDAL，本模块**只用标准库**解析 SRTM `.hgt.gz`；
- 数据源必须真实可访问：`elevation-tiles-prod` 的 S3 桶匿名可读（已实测 HTTP 200/206）；
- 不允许模拟高程：下载失败、瓦片不覆盖、空洞过多，都返回明确错误而不是造数；
- 同一瓦片落盘缓存，重复调用不重复下载（可被多次分析复用）。

SRTM HGT 规格：3601×3601 个 big-endian int16，行优先，从瓦片西北角开始；
1°×1° 瓦片，采样间隔 1/3600°（约 30 m），空洞值为 -32768。
"""

from __future__ import annotations

import array
import gzip
import hashlib
import io
import logging
import math
import os
import sys
import threading
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.terrain_dem")

SRTM_SIZE = 3601
SRTM_STEP_DEG = 1.0 / (SRTM_SIZE - 1)
VOID = -32768
#: 低于该值的高程一律视为空洞（SRTM 只有 -32768 一个空洞哨兵，这里留出余量）。
VOID_THRESHOLD = -1000
BASE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
SOURCE_NAME = "Mapzen Terrain Tiles / Skadi · AWS Open Data · 1 arc-second"
SOURCE_LICENSE = "Mapzen terrain attribution: https://github.com/tilezen/joerd/blob/master/docs/attribution.md"
USER_AGENT = "aegis-hazard-terrain/1.0"


class DemError(Exception):
    """DEM 获取/解析失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def cache_dir() -> Path:
    configured = _env("AEGIS_TERRAIN_CACHE_DIR")
    if configured:
        return Path(configured)
    return Path("data/terrain/dem_cache")


def radius_km() -> float:
    try:
        value = float(_env("AEGIS_TERRAIN_RADIUS_KM", "8"))
    except ValueError:
        value = 8.0
    return max(2.0, min(value, 20.0))


def tile_name(latitude: float, longitude: float) -> str:
    """经纬度 → SRTM 瓦片名（如 N29E095）。"""
    lat_floor = math.floor(latitude)
    lon_floor = math.floor(longitude)
    ns = "N" if lat_floor >= 0 else "S"
    ew = "E" if lon_floor >= 0 else "W"
    return f"{ns}{abs(lat_floor):02d}{ew}{abs(lon_floor):03d}"


def tile_url(name: str) -> str:
    return f"{BASE_URL}/{name[:3]}/{name}.hgt.gz"


@dataclass(frozen=True, slots=True)
class TileInfo:
    name: str
    path: Path
    source_url: str
    fetched_at: str
    cache_hit: bool
    size_bytes: int
    sha256: str = ""


def fetch_tile(latitude: float, longitude: float, timeout_s: float = 60.0) -> TileInfo:
    """下载/复用 SRTM 瓦片。文件级缓存按瓦片名；失败抛 DemError。"""
    name = tile_name(latitude, longitude)
    target_dir = cache_dir()
    target = target_dir / f"{name}.hgt.gz"
    if target.exists() and target.stat().st_size > 1024:
        stat = target.stat()
        return TileInfo(
            name=name,
            path=target,
            source_url=tile_url(name),
            fetched_at=datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            cache_hit=True,
            size_bytes=stat.st_size,
        )

    url = tile_url(name)
    target_dir.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".hgt.gz.part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise DemError(f"SRTM 瓦片 HTTP {status}：{name}")
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1 << 16)
                    if not chunk:
                        break
                    handle.write(chunk)
    except urllib.error.HTTPError as exc:
        partial.unlink(missing_ok=True)
        if exc.code == 404:
            raise DemError(f"SRTM 瓦片不存在：{name}（可能不在 SRTM 覆盖范围内）") from exc
        raise DemError(f"SRTM 瓦片 HTTP {exc.code}：{exc.reason}") from exc
    except TimeoutError as exc:
        partial.unlink(missing_ok=True)
        raise DemError(f"SRTM 下载超时（>{timeout_s:.0f}s）") from exc
    except urllib.error.URLError as exc:
        partial.unlink(missing_ok=True)
        raise DemError(f"SRTM 网络错误：{exc.reason}") from exc
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise DemError(f"SRTM 下载失败：{type(exc).__name__}") from exc

    if partial.stat().st_size <= 1024:
        partial.unlink(missing_ok=True)
        raise DemError(f"SRTM 瓦片下载为空：{name}")
    os.replace(partial, target)
    return TileInfo(
        name=name,
        path=target,
        source_url=url,
        fetched_at=datetime.now(UTC).isoformat(),
        cache_hit=False,
        size_bytes=target.stat().st_size,
    )


@dataclass
class DemGrid:
    """一块 SRTM 瓦片的高程网格（整数米，空洞保留 VOID）。"""

    size: int
    lat_north: float
    lon_west: float
    step_deg: float
    values: array.array
    info: TileInfo

    def cell(self, row: int, col: int) -> int:
        return self.values[row * self.size + col]

    def is_valid(self, value: int) -> bool:
        return value > VOID_THRESHOLD

    def lat_lon(self, row: int, col: int) -> tuple[float, float]:
        return self.lat_north - row * self.step_deg, self.lon_west + col * self.step_deg


_GRID_CACHE: dict[str, tuple[tuple, DemGrid]] = {}
_CACHE_LOCK = threading.RLock()


def load_grid(info: TileInfo) -> DemGrid:
    """Keep at most four decoded tiles, including all neighbours of a corner."""
    path = info.path.resolve()
    key = str(path)
    stat = path.stat()
    stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino, stat.st_size, info.sha256, info.name, SRTM_SIZE)
    with _CACHE_LOCK:
        cached = _GRID_CACHE.get(key)
        if cached and cached[0] == stamp:
            grid = cached[1]
            if grid.info != info:
                grid = replace(grid, info=info)
                _GRID_CACHE[key] = (stamp, grid)
            return grid

    expected = SRTM_SIZE * SRTM_SIZE * 2
    try:
        if stat.st_size > 32_000_000:
            raise DemError(f"高程文件过大：{info.name}")
        encoded = path.read_bytes()
        if info.sha256 and hashlib.sha256(encoded).hexdigest() != info.sha256:
            raise DemError(f"高程文件摘要不匹配：{info.name}")
        with gzip.GzipFile(fileobj=io.BytesIO(encoded)) as stream:
            raw = stream.read(expected + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise DemError(f"SRTM 瓦片解压失败：{type(exc).__name__}") from exc
    if len(raw) != expected:
        raise DemError(f"SRTM 瓦片尺寸异常：{len(raw)} 字节（应为 {expected}）")
    values = array.array("h")
    values.frombytes(raw)
    if sys.byteorder == "little":
        values.byteswap()
    lat_deg = int(info.name[1:3])
    lon_deg = int(info.name[4:7])
    # 瓦片名用 floor(lat)/floor(lon)：N29 覆盖 29–30°N（北边界 30），E095 覆盖 95–96°E（西边界 95）。
    lat_floor = lat_deg if info.name[0] == "N" else -lat_deg
    lon_floor = lon_deg if info.name[3] == "E" else -lon_deg
    lat_north = float(lat_floor + 1)
    lon_west = float(lon_floor)
    grid = DemGrid(
        size=SRTM_SIZE,
        lat_north=lat_north,
        lon_west=lon_west,
        step_deg=1.0 / (SRTM_SIZE - 1),
        values=values,
        info=info,
    )
    with _CACHE_LOCK:
        if key not in _GRID_CACHE and len(_GRID_CACHE) >= 4:
            del _GRID_CACHE[next(iter(_GRID_CACHE))]
        _GRID_CACHE[key] = (stamp, grid)
    return grid


@dataclass
class SubGrid:
    """裁剪后的子网格（北边界 lat_n，西边界 lon_w，像素步长同源）。"""

    width: int
    height: int
    lat_north: float
    lon_west: float
    step_deg: float
    values: list[int]
    info: TileInfo
    requested_bbox: dict
    actual_bbox: dict
    clipped: bool
    coverage: float
    mosaic: dict = field(default_factory=dict)

    def value(self, row: int, col: int) -> int:
        return self.values[row * self.width + col]

    def valid(self, value: int) -> bool:
        return value > VOID_THRESHOLD

    def cell_size_m(self) -> tuple[float, float]:
        lat_mid = self.lat_north - (self.height - 1) * self.step_deg / 2
        dy = 111_320.0 * self.step_deg
        dx = 111_320.0 * math.cos(math.radians(lat_mid)) * self.step_deg
        return dx, dy

    def lat_lon(self, row: int, col: int) -> tuple[float, float]:
        return self.lat_north - row * self.step_deg, self.lon_west + col * self.step_deg


def _bbox(latitude: float, longitude: float, radius_km: float) -> tuple[float, float, float, float]:
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(latitude))))
    return (latitude - dlat, latitude + dlat, longitude - dlon, longitude + dlon)


def crop(grid: DemGrid, latitude: float, longitude: float, radius: float) -> SubGrid:
    """按中心点/半径裁剪；越出瓦片则裁剪并如实标注 coverage。"""
    lat_min, lat_max, lon_min, lon_max = _bbox(latitude, longitude, radius)
    tile_lat_n = grid.lat_north
    tile_lat_s = grid.lat_north - 1.0
    tile_lon_w = grid.lon_west
    tile_lon_e = grid.lon_west + 1.0
    actual_lat_min, actual_lat_max = max(lat_min, tile_lat_s), min(lat_max, tile_lat_n)
    actual_lon_min, actual_lon_max = max(lon_min, tile_lon_w), min(lon_max, tile_lon_e)
    if actual_lat_min >= actual_lat_max or actual_lon_min >= actual_lon_max:
        raise DemError("请求范围与 SRTM 瓦片不重叠")
    row_top = round((tile_lat_n - actual_lat_max) / grid.step_deg)
    row_bottom = round((tile_lat_n - actual_lat_min) / grid.step_deg)
    col_left = round((actual_lon_min - tile_lon_w) / grid.step_deg)
    col_right = round((actual_lon_max - tile_lon_w) / grid.step_deg)
    row_top = max(0, min(row_top, grid.size - 1))
    row_bottom = max(row_top, min(row_bottom, grid.size - 1))
    col_left = max(0, min(col_left, grid.size - 1))
    col_right = max(col_left, min(col_right, grid.size - 1))
    height = row_bottom - row_top + 1
    width = col_right - col_left + 1
    values = [grid.values[(row_top + r) * grid.size + col_left + c] for r in range(height) for c in range(width)]
    requested_area = (lat_max - lat_min) * (lon_max - lon_min)
    actual_area = (actual_lat_max - actual_lat_min) * (actual_lon_max - actual_lon_min)
    return SubGrid(
        width=width,
        height=height,
        lat_north=grid.lat_north - row_top * grid.step_deg,
        lon_west=grid.lon_west + col_left * grid.step_deg,
        step_deg=grid.step_deg,
        values=values,
        info=grid.info,
        requested_bbox={
            "lat_min": round(lat_min, 6),
            "lat_max": round(lat_max, 6),
            "lon_min": round(lon_min, 6),
            "lon_max": round(lon_max, 6),
        },
        actual_bbox={
            "lat_min": round(actual_lat_min, 6),
            "lat_max": round(actual_lat_max, 6),
            "lon_min": round(actual_lon_min, 6),
            "lon_max": round(actual_lon_max, 6),
        },
        clipped=(actual_area < requested_area - 1e-12),
        coverage=round(actual_area / requested_area, 4) if requested_area > 0 else 0.0,
    )


def window_tiles(latitude: float, longitude: float, radius: float) -> dict[str, tuple[int, int]]:
    """Positive-area overlaps only. HGT tiles share their outer rows and columns."""
    if not (0 < radius <= 20 and -90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise DemError("地形中心或窗口半径超出支持范围（0–20 km）")
    south, north, west, east = _bbox(latitude, longitude, radius)
    if south < -90 or north > 90 or west < -180 or east > 180:
        raise DemError("当前地形窗口不能跨极点或日期变更线")
    return {tile_name(y, x): (y, x) for y in range(math.floor(south), math.ceil(north)) for x in range(math.floor(west), math.ceil(east))}


def mosaic(grids: Iterable[DemGrid], latitude: float, longitude: float, radius: float) -> SubGrid:
    """Align native posts on a global integer lattice. Never interpolate over gaps."""
    needed = window_tiles(latitude, longitude, radius)
    center = tile_name(latitude, longitude)
    south, north, west, east = _bbox(latitude, longitude, radius)
    scale = SRTM_SIZE - 1
    top, bottom, left, right = (round(v * scale) for v in (north, south, west, east))
    width, height = right - left + 1, top - bottom + 1
    count = width * height
    values = [VOID] * count
    seen = bytearray(count)
    overlaps = 0
    area = 0.0
    parts: dict[str, dict] = {}
    primary = None
    for grid in grids:
        info = grid.info
        name = info.name
        if name not in needed or name in parts:
            raise DemError(f"瓦片重复或不在研究窗口内：{name}")
        y, x = needed[name]
        if (grid.lat_north, grid.lon_west) != (y + 1, x) or grid.size != SRTM_SIZE or grid.step_deg != 1 / scale:
            raise DemError(f"高程网格的坐标或分辨率不一致：{name}")
        if name == center:
            primary = info
        area += (min(north, y + 1) - max(south, y)) * (min(east, x + 1) - max(west, x))
        first_row = max(0, top - (y + 1) * scale)
        last_row = min(height - 1, top - y * scale)
        first_col = max(0, x * scale - left)
        last_col = min(width - 1, (x + 1) * scale - left)
        n = last_col - first_col + 1
        missing = 0
        for row in range(first_row, last_row + 1):
            dest = row * width + first_col
            src = ((y + 1) * scale - top + row) * grid.size + left + first_col - x * scale
            line = grid.values[src : src + n].tolist()
            if len(line) != n:
                raise DemError(f"高程数据行不完整：{name}")
            missing += line.count(VOID)
            if 1 in seen[dest : dest + n]:
                for i, v in enumerate(line):
                    if not seen[dest + i]:
                        continue
                    overlaps += 1
                    old = values[dest + i]
                    if v == VOID:
                        line[i] = old
                    elif old != VOID and old != v:
                        raise DemError(f"高程瓦片接缝冲突：{name}，行 {row} 列 {first_col + i}")
            seen[dest : dest + n] = b"\x01" * n
            values[dest : dest + n] = line
        parts[name] = {"cells": n * (last_row - first_row + 1), "void": missing, "sha256": info.sha256, "url": info.source_url}
    if primary is None:
        raise DemError(f"研究中心缺少高程瓦片 {center}")
    absent = sorted(needed.keys() - parts.keys())
    valid = sum(v > VOID_THRESHOLD for v in values)
    if not valid:
        raise DemError("地形窗口没有有效高程样本")
    box = {"lat_min": round(south, 6), "lat_max": round(north, 6), "lon_min": round(west, 6), "lon_max": round(east, 6)}
    bounds = {k: [needed[t][k] for t in parts] for k in (0, 1)}
    actual = {
        "lat_min": round(max(south, min(bounds[0])), 6),
        "lat_max": round(min(north, max(bounds[0]) + 1), 6),
        "lon_min": round(max(west, min(bounds[1])), 6),
        "lon_max": round(min(east, max(bounds[1]) + 1), 6),
    }
    ratio = area / ((north - south) * (east - west))
    return SubGrid(
        width,
        height,
        top / scale,
        left / scale,
        1 / scale,
        values,
        primary,
        box,
        actual,
        bool(absent),
        round(ratio, 8) if absent else 1.0,
        {
            "tiles": parts,
            "missing_tiles": absent,
            "duplicate_posts": overlaps,
            "cells": count,
            "valid": valid,
            "uncovered": seen.count(0),
            "void": count - valid - seen.count(0),
            "width": width,
            "height": height,
            "radius_km": radius,
            "requested_bbox": box,
            "coverage_ratio": round(ratio, 8) if absent else 1.0,
        },
    )


def fetch_dem(latitude: float, longitude: float, radius: float | None = None, *, timeout_s: float | None = None) -> SubGrid:
    """Public tile loader. Offline studies use their own pinned, network-free loader."""
    size = radius if radius is not None else radius_km()
    tiles = window_tiles(latitude, longitude, size)
    timeout = timeout_s or float(_env("AEGIS_TERRAIN_TIMEOUT", "60"))
    grids = (load_grid(fetch_tile(y, x, timeout_s=timeout)) for y, x in tiles.values())
    return mosaic(grids, latitude, longitude, size)


__all__ = [
    "DemError",
    "DemGrid",
    "SubGrid",
    "fetch_dem",
    "fetch_tile",
    "load_grid",
    "tile_name",
    "tile_url",
]
