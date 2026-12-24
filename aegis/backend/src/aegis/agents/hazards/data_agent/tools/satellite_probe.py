"""Sentinel-2 L2A 光学遥感探针（阶段 8 接入，阶段 12 增加多时相变化量）。

【它做什么】
  按区域坐标点检索近期低云量 Sentinel-2 L2A 影像，按需读取窗口瓦片（自研 COG 读取器，
  HTTPS 由 Python 证书库校验），给出**无自造阈值**的遥感指标：
    · NDVI（植被）/ NDSI（雪）/ NDWI（水体）分布统计；
    · 产品自带 SCL 分类的像元占比（植被/裸地/水体/冰雪），云与云影被剔除；
    · 可选**多时相**：两期影像的统计量差值（只给差值，不做变化解释）。

【红线】
1. 这是**卫星光学反演**，不是气象站实测、不是预报：返回里 `data_kind` /
   `is_station_observation` / `is_forecast` 分开标注。
2. **不设任何自造阈值**：只给分布统计与产品自带分类占比；是否"有雪/有水"由使用方
   按专业判据解释，本模块不下结论（与阶段 0/4 的"无判据不判成立"一致）。
3. 多时相**只给两期统计量的差值**，不产出"湖面扩大/雪线上升"之类的解释或结论。
4. 无可用影像（云量过高/无覆盖/取数失败）→ 如实 `available=False` + 原因，**不编数**。
5. 只读公开数据，不落盘、不改文件；每次取数披露请求数与字节数。
6. 不写入 `environment.factors`（项目注册表未声明遥感字段）——结果放在
   `remote_sensing` 块里，由专业层按需引用。
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta

import numpy as np

from aegis.agents.hazards.data_agent.tools.satellite_cog import (
    CogError,
    HttpRangeReader,
    open_header,
    read_window,
)

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.satellite_probe")

STAC_URL = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-l2a"
USER_AGENT = "aegis-satellite/1.0"
PROVIDER = "Element84 Earth Search · Sentinel-2 L2A (COG)"
LICENSE = "Copernicus Sentinel-2 数据：免费开放使用，需注明出处"

#: 读取的波段（资产键 → 说明）。10 m 与 20 m 分辨率混合，指数在 20 m 网格上计算。
BANDS = {
    "red": "红光 B04（10 m）",
    "nir": "近红外 B08（10 m）",
    "green": "绿光 B03（10 m）",
    "swir16": "短波红外 B11（20 m）",
    "scl": "场景分类 SCL（20 m）",
}

#: SCL 类别（产品自带分类，不是我方阈值）。
SCL_CLASSES = {
    0: "no_data",
    1: "saturated_or_defective",
    2: "dark_area_pixels",
    3: "cloud_shadow",
    4: "vegetation",
    5: "not_vegetated",
    6: "water",
    7: "unclassified",
    8: "cloud_medium_probability",
    9: "cloud_high_probability",
    10: "thin_cirrus",
    11: "snow_or_ice",
}
#: 参与指数统计的类别（剔除无数据/饱和/云影/云/卷云）。
_VALID_SCL = {2, 4, 5, 6, 7, 11}

#: 多时相两期之间的最小间隔（天）：间隔太短时差值没有意义。
MIN_CHANGE_SPAN_DAYS = 15.0


class SatelliteError(Exception):
    """遥感取数失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def fetch_json(url: str, payload: dict | None = None, *, timeout: float = 30.0) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise SatelliteError(f"STAC HTTP {exc.code}：{exc.reason}") from exc
    except TimeoutError as exc:
        raise SatelliteError(f"STAC 请求超时（>{timeout:.0f}s）") from exc
    except urllib.error.URLError as exc:
        raise SatelliteError(f"STAC 网络错误：{exc.reason}") from exc
    except OSError as exc:
        raise SatelliteError(f"STAC 请求失败：{type(exc).__name__}") from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise SatelliteError("STAC 返回不是合法 JSON") from exc


def search_items(
    latitude: float,
    longitude: float,
    *,
    now: datetime | None = None,
    lookback_days: int = 90,
    max_cloud: float = 30.0,
    limit: int = 5,
    fetcher=fetch_json,
) -> list[dict]:
    """检索覆盖该点、近期且云量低于阈值的影像（按时间倒序）。"""
    end = (now or datetime.now(UTC)).astimezone(UTC)
    start = end - timedelta(days=max(1, int(lookback_days)))
    payload = {
        "collections": [COLLECTION],
        "intersects": {"type": "Point", "coordinates": [longitude, latitude]},
        "datetime": f"{start.strftime('%Y-%m-%dT%H:%M:%SZ')}/{end.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "query": {"eo:cloud_cover": {"lt": float(max_cloud)}},
        "limit": max(1, int(limit)),
    }
    data = fetcher(STAC_URL, payload)
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise SatelliteError("STAC 响应缺少 features")
    return [item for item in features if isinstance(item, dict)]


def _projected_xy(latitude: float, longitude: float, epsg: int | None) -> tuple[float, float]:
    """WGS84 → 影像坐标系（纯 PROJ 计算，不读文件）。"""
    if not epsg:
        raise SatelliteError("影像缺少 EPSG，无法定位窗口")
    from rasterio.warp import transform as warp_transform

    xs, ys = warp_transform("EPSG:4326", f"EPSG:{epsg}", [longitude], [latitude])
    return float(xs[0]), float(ys[0])


def _read_band(asset: dict, latitude: float, longitude: float, radius_m: float, *, reader_factory=HttpRangeReader):
    """读一个波段的窗口，返回 (原始窗口, 分辨率 m, 头部, reader, scale, offset)。"""
    href = str(asset.get("href") or "")
    if not href:
        raise SatelliteError("资产缺少 href")
    reader = reader_factory(href, timeout=_env_float("AEGIS_SATELLITE_TIMEOUT", 30.0))
    header = open_header(reader)
    x, y = _projected_xy(latitude, longitude, header.epsg)
    col, row = header.pixel_of(x, y)
    if not (0 <= col < header.width and 0 <= row < header.height):
        raise SatelliteError("坐标点落在影像范围外")
    scale = float(header.pixel_scale[0]) if header.pixel_scale else 0.0
    if scale <= 0:
        raise SatelliteError("影像缺少有效分辨率")
    half_px = max(1, int(radius_m / scale))
    window = read_window(reader, header, col - half_px, row - half_px, half_px * 2, half_px * 2)
    bands = asset.get("raster:bands") or [{}]
    band_meta = bands[0] if isinstance(bands[0], dict) else {}
    scale_factor = float(band_meta.get("scale", 1.0) or 1.0)
    offset = float(band_meta.get("offset", 0.0) or 0.0)
    return window, scale, header, reader, scale_factor, offset


def _downsample_to(array: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """把高分辨率数组按块平均到目标形状（NaN 感知：无效像元不参与块均值）。"""
    if array.shape == shape:
        return array
    factor_row = array.shape[0] // shape[0] if shape[0] else 0
    factor_col = array.shape[1] // shape[1] if shape[1] else 0
    if factor_row <= 0 or factor_col <= 0 or factor_row != factor_col:
        raise SatelliteError(f"分辨率无法整除对齐：{array.shape} → {shape}")
    trimmed = array[: shape[0] * factor_row, : shape[1] * factor_col]
    blocks = trimmed.reshape(shape[0], factor_row, shape[1], factor_col)
    with np.errstate(invalid="ignore"):
        return np.nanmean(blocks, axis=(1, 3))


def _stats(values: np.ndarray) -> dict:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return {"count": 0, "mean": None, "median": None, "p10": None, "p90": None}
    return {
        "count": int(finite.size),
        "mean": round(float(finite.mean()), 4),
        "median": round(float(np.median(finite)), 4),
        "p10": round(float(np.percentile(finite, 10)), 4),
        "p90": round(float(np.percentile(finite, 90)), 4),
    }


def _scene_metrics(item: dict, latitude: float, longitude: float, radius_m: float, *, reader_factory=HttpRangeReader) -> dict:
    """读一期影像的窗口并算出指标（不含任何结论）。"""
    assets = item.get("assets") or {}
    properties = item.get("properties") or {}
    requests = 0
    bytes_fetched = 0
    crs_epsg: int | None = None
    arrays: dict[str, np.ndarray] = {}
    resolutions: dict[str, float] = {}

    for key in BANDS:
        asset = assets.get(key)
        if not isinstance(asset, dict):
            raise SatelliteError(f"影像缺少波段资产 {key}")
        window, scale, header, reader, scale_factor, offset = _read_band(
            asset, latitude, longitude, radius_m, reader_factory=reader_factory
        )
        requests += reader.requests
        bytes_fetched += reader.bytes_fetched
        resolutions[key] = scale
        crs_epsg = crs_epsg or header.epsg
        if key == "scl":
            arrays[key] = window
            continue
        band_meta = (asset.get("raster:bands") or [{}])[0]
        nodata = band_meta.get("nodata", 0) if isinstance(band_meta, dict) else 0
        scaled = window.astype("float32") * scale_factor + offset
        # nodata 像元不参与统计（置 NaN，不补 0）
        arrays[key] = np.where(window == nodata, np.nan, scaled)

    # 统一到最粗分辨率网格（SCL / SWIR 为 20 m）
    target_shape = arrays["scl"].shape
    red = _downsample_to(arrays["red"], target_shape)
    nir = _downsample_to(arrays["nir"], target_shape)
    green = _downsample_to(arrays["green"], target_shape)
    swir = arrays["swir16"]
    if swir.shape != target_shape:
        swir = _downsample_to(swir, target_shape)
    scl = arrays["scl"].astype("int32")

    valid = np.isin(scl, list(_VALID_SCL))
    valid_ratio = float(valid.sum() / scl.size) if scl.size else 0.0
    class_counts = {name: int((scl == code).sum()) for code, name in SCL_CLASSES.items()}
    total = int(scl.size) or 1
    class_fractions = {name: round(count / total, 4) for name, count in class_counts.items()}

    # 归一化差值指数要求两波段反射率均为正：PB≥04 的 -0.1 偏移会让暗像元反射率为负，
    # 分母趋零时指数无意义（实测未加此约束时 NDVI 均值出现 -4545）。
    # 这是**数值有效性条件**，不是领域阈值；被排除比例随结果如实披露。
    def _index(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, float]:
        usable = valid & np.isfinite(a) & np.isfinite(b) & (a > 0) & (b > 0)
        excluded = float((valid & ~usable).sum() / max(1, int(valid.sum())))
        out = np.full(a.shape, np.nan, dtype="float32")
        out[usable] = ((a[usable] - b[usable]) / (a[usable] + b[usable])).astype("float32")
        return out, round(excluded, 4)

    ndvi, ndvi_excluded = _index(nir, red)
    ndsi, ndsi_excluded = _index(green, swir)
    ndwi, ndwi_excluded = _index(green, nir)

    return {
        "item_id": str(item.get("id") or ""),
        "acquisition_time": str(properties.get("datetime") or ""),
        "cloud_cover": properties.get("eo:cloud_cover"),
        "processing_baseline": properties.get("s2:processing_baseline"),
        "crs_epsg": crs_epsg,
        "resolution_m": {key: round(value, 2) for key, value in resolutions.items()},
        "valid_pixel_ratio": round(valid_ratio, 4),
        "scl_class_fractions": class_fractions,
        "ndvi": {**_stats(ndvi), "excluded_ratio": ndvi_excluded},
        "ndsi": {**_stats(ndsi), "excluded_ratio": ndsi_excluded},
        "ndwi": {**_stats(ndwi), "excluded_ratio": ndwi_excluded},
        "requests": requests,
        "bytes_fetched": bytes_fetched,
    }


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _pick_earlier_item(items: list[dict], primary_time: datetime | None, min_span_days: float) -> dict | None:
    """在候选里挑一期与主影像间隔不小于阈值的**更早**影像（取间隔最大的那期）。"""
    if primary_time is None:
        return None
    best: dict | None = None
    best_span = 0.0
    for candidate in items[1:]:
        candidate_time = _parse_time(((candidate.get("properties") or {}).get("datetime")) or "")
        if candidate_time is None:
            continue
        span = (primary_time - candidate_time).total_seconds() / 86400.0
        if span >= min_span_days and span > best_span:
            best, best_span = candidate, span
    return best


def _change_block(
    items: list[dict],
    primary: dict,
    latitude: float,
    longitude: float,
    radius_m: float,
    *,
    reader_factory=HttpRangeReader,
) -> dict:
    """两期影像的统计量差值（**只给差值，不做变化解释**）。"""
    primary_time = _parse_time(primary.get("acquisition_time") or "")
    earlier_item = _pick_earlier_item(items, primary_time, MIN_CHANGE_SPAN_DAYS)
    if earlier_item is None:
        return {
            "available": False,
            "reason": f"没有与主影像间隔 ≥ {MIN_CHANGE_SPAN_DAYS:.0f} 天的第二期可用影像",
        }
    try:
        earlier = _scene_metrics(earlier_item, latitude, longitude, radius_m, reader_factory=reader_factory)
    except (SatelliteError, CogError) as exc:
        return {"available": False, "reason": f"第二期影像读取失败：{exc}"}

    earlier_time = _parse_time(earlier.get("acquisition_time") or "")
    span_days = (
        round((primary_time - earlier_time).total_seconds() / 86400.0, 2)
        if primary_time and earlier_time
        else None
    )

    def _delta(name: str) -> dict:
        later_stats = primary.get(name) or {}
        earlier_stats = earlier.get(name) or {}
        out = {}
        for key in ("mean", "median"):
            a, b = later_stats.get(key), earlier_stats.get(key)
            out[key] = round(float(a) - float(b), 4) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
        return out

    class_delta = {}
    later_classes = primary.get("scl_class_fractions") or {}
    earlier_classes = earlier.get("scl_class_fractions") or {}
    for name, later_value in later_classes.items():
        earlier_value = earlier_classes.get(name, 0)
        class_delta[name] = round(float(later_value) - float(earlier_value), 4)

    return {
        "available": True,
        "reason": "",
        "earlier": {
            "item_id": earlier["item_id"],
            "acquisition_time": earlier["acquisition_time"],
            "cloud_cover": earlier.get("cloud_cover"),
            "valid_pixel_ratio": earlier["valid_pixel_ratio"],
            "scl_class_fractions": earlier["scl_class_fractions"],
            "ndvi": earlier["ndvi"],
            "ndsi": earlier["ndsi"],
            "ndwi": earlier["ndwi"],
        },
        "later": {
            "item_id": primary["item_id"],
            "acquisition_time": primary["acquisition_time"],
            "cloud_cover": primary.get("cloud_cover"),
            "valid_pixel_ratio": primary["valid_pixel_ratio"],
            "scl_class_fractions": primary["scl_class_fractions"],
            "ndvi": primary["ndvi"],
            "ndsi": primary["ndsi"],
            "ndwi": primary["ndwi"],
        },
        "span_days": span_days,
        "delta": {
            "ndvi": _delta("ndvi"),
            "ndsi": _delta("ndsi"),
            "ndwi": _delta("ndwi"),
            "scl_class_fractions": class_delta,
        },
        "requests": earlier["requests"],
        "bytes_fetched": earlier["bytes_fetched"],
        "note": "只给两期统计量的差值（后期 − 前期）；不构成变化解释、趋势判断或灾害结论。",
    }


def probe_satellite(
    region: str,
    *,
    radius_km: float = 1.0,
    now: datetime | None = None,
    search_fn=search_items,
    reader_factory=HttpRangeReader,
    point_resolver=None,
    multi_temporal: bool | None = None,
) -> dict:
    """探测区域近期光学遥感指标；不可用时如实返回原因。

    `multi_temporal` 为 None 时读 `AEGIS_SATELLITE_MULTITEMPORAL`（默认关：
    多读一期影像会让这条腿的耗时与流量翻倍，必须是显式选择）。
    """
    if _env("AEGIS_SATELLITE_ENABLED", "1").lower() in ("0", "false", "off", "no"):
        return {"name": "satellite_optical", "available": False, "reason": "未启用遥感取数（AEGIS_SATELLITE_ENABLED=0）"}

    if point_resolver is None:
        from aegis.agents.hazards.data_agent.tools.live_precipitation import resolve_point

        point_resolver = resolve_point
    try:
        point = point_resolver(region)
    except Exception as exc:  # 坐标不可追溯 → 如实失败
        return {"name": "satellite_optical", "available": False, "reason": f"坐标不可追溯：{exc}"}

    latitude, longitude = float(point["latitude"]), float(point["longitude"])
    lookback = int(_env_float("AEGIS_SATELLITE_LOOKBACK_DAYS", 90))
    max_cloud = _env_float("AEGIS_SATELLITE_MAX_CLOUD", 30.0)
    try:
        items = search_fn(latitude, longitude, now=now, lookback_days=lookback, max_cloud=max_cloud)
    except SatelliteError as exc:
        return {"name": "satellite_optical", "available": False, "reason": str(exc)}
    if not items:
        return {
            "name": "satellite_optical",
            "available": False,
            "reason": f"近 {lookback} 天内没有云量 < {max_cloud:.0f}% 的 Sentinel-2 影像覆盖该点",
            "point": point,
        }

    radius_m = max(100.0, float(radius_km) * 1000.0)
    try:
        primary = _scene_metrics(items[0], latitude, longitude, radius_m, reader_factory=reader_factory)
    except (SatelliteError, CogError) as exc:
        return {"name": "satellite_optical", "available": False, "reason": f"影像读取失败：{exc}", "point": point}

    want_change = (
        _env("AEGIS_SATELLITE_MULTITEMPORAL", "0").lower() not in ("0", "false", "off", "no")
        if multi_temporal is None
        else bool(multi_temporal)
    )
    change = (
        _change_block(items, primary, latitude, longitude, radius_m, reader_factory=reader_factory)
        if want_change
        else {"available": False, "reason": "未启用多时相（AEGIS_SATELLITE_MULTITEMPORAL=0）"}
    )

    block = {
        "provider": PROVIDER,
        "license": LICENSE,
        **primary,
        "data_kind": "satellite_l2a_surface_reflectance",
        "is_station_observation": False,
        "is_forecast": False,
        "is_mock": False,
        "window_radius_m": radius_m,
        "index_validity_note": "指数仅在两波段反射率均为正的像元上计算；excluded_ratio 为被该数值有效性条件排除的比例",
        "requests": primary["requests"] + int(change.get("requests") or 0),
        "bytes_fetched": primary["bytes_fetched"] + int(change.get("bytes_fetched") or 0),
        "point": point,
        "change": change,
        "limitations": [
            "卫星光学反演，不是地面实测；云/云影/饱和像元已按产品 SCL 剔除",
            "只给分布统计与产品自带分类占比，不设自造阈值、不下灾害结论",
            "窗口为行政中心点周边固定半径，不代表整个县域",
            "多时相只给两期统计量的差值，不构成变化解释或趋势判断",
        ],
    }

    return {
        "name": "satellite_optical",
        "available": primary["valid_pixel_ratio"] > 0.0,
        "reason": "" if primary["valid_pixel_ratio"] > 0.0 else "窗口内没有有效像元（全部为云/云影/无数据）",
        "remote_sensing": block,
    }


__all__ = [
    "BANDS",
    "COLLECTION",
    "MIN_CHANGE_SPAN_DAYS",
    "SCL_CLASSES",
    "SatelliteError",
    "fetch_json",
    "probe_satellite",
    "search_items",
]
