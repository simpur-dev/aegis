"""ESA WorldCover 土地覆盖探针（阶段：土地覆盖接入）。

【它做什么】
  按区域坐标点读取 ESA WorldCover 2021 v200（10 m，CC BY 4.0，公开 COG）窗口，
  给出**类别占比**（树/灌/草/耕地/建成区/裸地/冰雪/水体/湿地/红树林/苔藓）。

【红线】
1. 这是**卫星土地覆盖产品**（2021 年），不是地面实测、也不是当前地表状态：
   `data_kind` / `is_station_observation` / `product_year` 分开标注。
2. 只给类别占比，**不设阈值、不做风险判断**（不据此判断滑坡/泥石流易发性）。
3. 无瓦片/读取失败 → 如实 `available=False` + 原因，不编数。
4. 只读公开数据，不落盘；披露请求数与字节数。

【与遥感探针的区别】
  遥感探针给的是指数分布（NDVI/NDSI/NDWI）与产品分类占比；
  本模块给的是**独立土地覆盖产品**的类别占比，两者互为佐证、互不替代。
"""

from __future__ import annotations

import logging
import math
import os

import numpy as np

from aegis.agents.hazards.data_agent.tools.satellite_cog import (
    CogError,
    HttpRangeReader,
    open_header,
    read_window,
)

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.landcover_probe")

BASE_URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
PROVIDER = "ESA WorldCover 2021 v200（10 m）"
LICENSE = "CC BY 4.0"
DOI = "10.5281/zenodo.7254221"
PRODUCT_YEAR = 2021
USER_AGENT = "aegis-landcover/1.0"

#: WorldCover v200 类别码 → 名称（产品文档口径）。
CLASSES = {
    10: "tree_cover",
    20: "shrubland",
    30: "grassland",
    40: "cropland",
    50: "built_up",
    60: "bare_or_sparse_vegetation",
    70: "snow_and_ice",
    80: "permanent_water_bodies",
    90: "herbaceous_wetland",
    95: "mangroves",
    100: "moss_and_lichen",
}
NODATA = 0

#: 每公里对应的经纬度（用于 4326 栅格的窗口换算）。
_METERS_PER_DEGREE_LAT = 111_320.0


class LandCoverError(Exception):
    """土地覆盖取数失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def tile_name(latitude: float, longitude: float) -> str:
    """WorldCover 3°×3° 瓦片名：按**左下角**取整到 3 的倍数（如 N27E093）。"""
    lat_ll = math.floor(latitude / 3.0) * 3
    lon_ll = math.floor(longitude / 3.0) * 3
    ns = "N" if lat_ll >= 0 else "S"
    ew = "E" if lon_ll >= 0 else "W"
    return f"{ns}{abs(int(lat_ll)):02d}{ew}{abs(int(lon_ll)):03d}"


def tile_url(tile: str) -> str:
    return BASE_URL.format(tile=tile)


def probe_land_cover(
    region: str,
    *,
    radius_km: float = 1.0,
    reader_factory=HttpRangeReader,
    point_resolver=None,
) -> dict:
    """读取区域窗口的土地覆盖类别占比；不可用时如实返回原因。"""
    if _env("AEGIS_LANDCOVER_ENABLED", "1").lower() in ("0", "false", "off", "no"):
        return {"name": "land_cover", "available": False, "reason": "未启用土地覆盖取数（AEGIS_LANDCOVER_ENABLED=0）"}

    if point_resolver is None:
        from aegis.agents.hazards.data_agent.tools.live_precipitation import resolve_point

        point_resolver = resolve_point
    try:
        point = point_resolver(region)
    except Exception as exc:
        return {"name": "land_cover", "available": False, "reason": f"坐标不可追溯：{exc}"}

    latitude, longitude = float(point["latitude"]), float(point["longitude"])
    tile = tile_name(latitude, longitude)
    url = tile_url(tile)
    reader = reader_factory(url, timeout=_env_float("AEGIS_LANDCOVER_TIMEOUT", 60.0))

    try:
        header = open_header(reader)
        scale_x, scale_y = header.pixel_scale or (0.0, 0.0)
        if scale_x <= 0 or scale_y <= 0:
            raise LandCoverError("瓦片缺少有效分辨率")
        # 4326 栅格：把米换算成度（经度方向按纬度收缩）
        half_rows = max(1, int(radius_km * 1000.0 / (scale_y * _METERS_PER_DEGREE_LAT)))
        half_cols = max(
            1,
            int(radius_km * 1000.0 / (scale_x * _METERS_PER_DEGREE_LAT * max(0.2, math.cos(math.radians(latitude))))),
        )
        col, row = header.pixel_of(longitude, latitude)
        if not (0 <= col < header.width and 0 <= row < header.height):
            raise LandCoverError("坐标点落在瓦片范围外")
        window = read_window(reader, header, col - half_cols, row - half_rows, half_cols * 2, half_rows * 2)
    except (LandCoverError, CogError, OSError) as exc:
        return {"name": "land_cover", "available": False, "reason": f"土地覆盖读取失败：{exc}", "point": point}

    values = window.astype("int32")
    total = int(values.size) or 1
    nodata = int((values == NODATA).sum())
    valid_ratio = round((total - nodata) / total, 4)
    counts = {name: int((values == code).sum()) for code, name in CLASSES.items()}
    fractions = {name: round(count / total, 4) for name, count in counts.items() if count}
    unknown_codes = sorted({int(v) for v in np.unique(values)} - set(CLASSES) - {NODATA})

    block = {
        "provider": PROVIDER,
        "license": LICENSE,
        "doi": DOI,
        "url": url,
        "tile": tile,
        "product_year": PRODUCT_YEAR,
        "data_kind": "satellite_land_cover_product",
        "is_station_observation": False,
        "is_forecast": False,
        "is_mock": False,
        "crs_epsg": header.epsg,
        "resolution_m": round(scale_y * _METERS_PER_DEGREE_LAT, 1),
        "window_radius_m": radius_km * 1000.0,
        "valid_pixel_ratio": valid_ratio,
        "class_fractions": fractions,
        "class_counts": {name: count for name, count in counts.items() if count},
        "unknown_class_codes": unknown_codes,
        "requests": reader.requests,
        "bytes_fetched": reader.bytes_fetched,
        "point": point,
        "limitations": [
            f"{PRODUCT_YEAR} 年产品，不代表当前地表覆盖",
            "只给类别占比，不设阈值、不构成滑坡/泥石流等风险判断",
            "窗口为行政中心点周边固定半径，不代表整个县域",
        ],
    }
    return {
        "name": "land_cover",
        "available": valid_ratio > 0.0,
        "reason": "" if valid_ratio > 0.0 else "窗口内没有有效地类像元（全部为 nodata）",
        "land_cover": block,
    }


__all__ = [
    "CLASSES",
    "DOI",
    "LICENSE",
    "PRODUCT_YEAR",
    "LandCoverError",
    "probe_land_cover",
    "tile_name",
    "tile_url",
]
