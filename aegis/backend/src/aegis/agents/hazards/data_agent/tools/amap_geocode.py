"""高德地图 Web 服务：区域名 → 行政中心坐标（geocode/geo）。

【为什么需要它】
  `county_points.json`（DataV 行政中心点）只覆盖西藏 3 个地市 36 个县域；区域一旦超出
  这张表，`live_precipitation.resolve_point` 就报"该区域没有可追溯的坐标点"，于是降雨、
  地形、重点区域整条环境链都取不到数。本模块提供**可追溯的补充来源**。

【红线】
1. **Key 只从环境变量读**（`AEGIS_AMAP_KEY`），不写进源码、不写进配置文件、不随请求外泄；
   未配置就如实失败，不做假实现。
2. 默认**关闭**（`AEGIS_AMAP_GEOCODE_ENABLED` 缺省 0）：引入外部依赖与配额消耗必须是显式选择。
3. 高德返回的是 **GCJ-02** 坐标，而本项目的 DEM/历史目录/降水网格都是 WGS84：
   必须换算，且换算事实随结果一起给出（`converted` / `gcj02_*` 字段）。
4. 只做"区域名 → 坐标"的解析，**不抓取 POI / 承灾体**（服务条款与本阶段范围）。
5. 失败一律抛 `AmapError`，由调用方如实记为不可用——不猜坐标。
"""

from __future__ import annotations

import json
import logging
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.amap_geocode")

GEOCODE_URL = "https://restapi.amap.com/v3/geocode/geo"
USER_AGENT = "aegis-hazard-amap-geocode/1.0"
SOURCE_NAME = "高德地图 Web 服务（geocode/geo）"

# ---------------------------------------------------------------- GCJ-02 ↔ WGS-84
# 公开的国测局偏移换算（ Krasovsky 1940 椭球参数）。只在中国大陆范围内有意义，
# 范围外不做换算并如实标注。
_A = 6378245.0
_EE = 0.00669342162296594323
_CHINA_BBOX = (73.0, 3.0, 136.0, 54.0)  # lon_min, lat_min, lon_max, lat_max（粗略）


class AmapError(Exception):
    """高德取数/解析失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _out_of_china(longitude: float, latitude: float) -> bool:
    lon_min, lat_min, lon_max, lat_max = _CHINA_BBOX
    return not (lon_min <= longitude <= lon_max and lat_min <= latitude <= lat_max)


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(latitude: float, longitude: float) -> tuple[float, float]:
    """WGS-84 → GCJ-02（范围外原样返回）。"""
    if _out_of_china(longitude, latitude):
        return latitude, longitude
    dlat = _transform_lat(longitude - 105.0, latitude - 35.0)
    dlon = _transform_lon(longitude - 105.0, latitude - 35.0)
    radlat = latitude / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (_A / sqrtmagic * math.cos(radlat) * math.pi)
    return latitude + dlat, longitude + dlon


def gcj02_to_wgs84(latitude: float, longitude: float) -> tuple[float, float]:
    """GCJ-02 → WGS-84（不动点迭代三次；范围外原样返回）。"""
    if _out_of_china(longitude, latitude):
        return latitude, longitude
    w_lat, w_lon = latitude, longitude
    for _ in range(3):
        g_lat, g_lon = wgs84_to_gcj02(w_lat, w_lon)
        w_lat = latitude - (g_lat - w_lat)
        w_lon = longitude - (g_lon - w_lon)
    return w_lat, w_lon


# ---------------------------------------------------------------- 取数


def fetch_payload(url: str, timeout: float) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        raise AmapError(f"高德 HTTP {exc.code}：{exc.reason}") from exc
    except TimeoutError as exc:
        raise AmapError(f"高德请求超时（>{timeout:.0f}s）") from exc
    except urllib.error.URLError as exc:
        raise AmapError(f"高德网络错误：{exc.reason}") from exc
    except OSError as exc:
        raise AmapError(f"高德请求失败：{type(exc).__name__}") from exc
    if status != 200:
        raise AmapError(f"高德 HTTP {status}")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise AmapError("高德返回不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise AmapError("高德返回结构异常")
    return payload


def geocode_region(region: str, *, fetcher=fetch_payload) -> dict:
    """区域名 → 行政中心坐标（WGS84），失败抛 `AmapError`。

    返回字段与 `live_precipitation.resolve_point` 对齐，并额外带 GCJ-02 原值与换算标记。
    """
    text = str(region or "").strip()
    if not text:
        raise AmapError("未提供区域，无法解析坐标")
    key = _env("AEGIS_AMAP_KEY")
    if not key:
        raise AmapError("未配置 AEGIS_AMAP_KEY（高德 Web 服务 key 只从环境变量读）")

    url = f"{GEOCODE_URL}?address={urllib.parse.quote(text)}&key={urllib.parse.quote(key)}"
    timeout = _env_float("AEGIS_AMAP_TIMEOUT", 8.0)
    payload = fetcher(url, timeout)

    if str(payload.get("status")) != "1":
        raise AmapError(f"高德返回失败：status={payload.get('status')} infocode={payload.get('infocode')} info={payload.get('info')}")
    geocodes = payload.get("geocodes") or []
    if not geocodes:
        raise AmapError(f"高德未命中该区域：{text}")
    geo = geocodes[0] if isinstance(geocodes[0], dict) else {}
    location = str(geo.get("location") or "")
    if "," not in location:
        raise AmapError("高德返回缺少 location 坐标")
    try:
        gcj_lon, gcj_lat = (float(part) for part in location.split(",", 1))
    except ValueError as exc:
        raise AmapError(f"高德 location 无法解析：{location}") from exc

    wgs_lat, wgs_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
    converted = not _out_of_china(gcj_lon, gcj_lat)

    return {
        "region_input": text,
        "matched_name": str(geo.get("formatted_address") or text),
        "matched_alias": text,
        "adcode": str(geo.get("adcode") or ""),
        "prefecture": str(geo.get("city") or geo.get("province") or ""),
        "latitude": round(wgs_lat, 6),
        "longitude": round(wgs_lon, 6),
        "gcj02_latitude": round(gcj_lat, 6),
        "gcj02_longitude": round(gcj_lon, 6),
        "converted": converted,
        "conversion_note": (
            "高德返回 GCJ-02，已换算为 WGS84（与 SRTM/历史目录/降水网格同基准）"
            if converted
            else "坐标在中国大陆范围外，未做 GCJ-02→WGS84 换算"
        ),
        "point_kind": "administrative_center",
        "representativeness": (
            "高德地理编码返回的行政中心点坐标，不是县域面积中心或面平均；"
            "山区降水/地形空间差异大，结论只代表该点附近。"
        ),
        "level": str(geo.get("level") or ""),
        "province": str(geo.get("province") or ""),
        "city": str(geo.get("city") or ""),
        "district": str(geo.get("district") or ""),
        "source_name": SOURCE_NAME,
        "source_url": "https://lbs.amap.com/api/webservice/guide/api/georegeo",
        "fetched_at": datetime.now(UTC).isoformat(),
    }


STATIC_MAP_URL = "https://restapi.amap.com/v3/staticmap"


def api_key() -> str:
    """高德 key（只从环境变量读；没有就是空——没有 key 就不出图，不造假）。"""
    return _env("AEGIS_AMAP_KEY")


def static_map_url(latitude: float, longitude: float, *, radius_km: float = 0.0, zoom: int | None = None, size: str = "640*400") -> str:
    """高德静态地图 URL（研究区中心 + 半径圈）。

    只在**配置了 key** 时返回 URL；没配 key 返回空串（调用方据此如实显示"未配置高德 key"）。
    坐标会从 WGS84 换算成 GCJ-02（高德口径），换算事实随 URL 一起给出。
    """
    key = api_key()
    if not key:
        return ""
    try:
        gcj_lat, gcj_lon = wgs84_to_gcj02(float(latitude), float(longitude))
    except Exception:  # 换算失败就不出图，不给错图
        return ""
    if zoom is None:
        # 粗略按半径选缩放级别（km → zoom），只用于取景，不参与任何研判
        zoom = 11 if radius_km <= 20 else 9 if radius_km <= 60 else 7 if radius_km <= 150 else 5
    params = {
        "key": key,
        "location": f"{gcj_lon:.6f},{gcj_lat:.6f}",
        "zoom": str(int(zoom)),
        "size": size,
        "markers": f"mid,0x2F6BFF,A:{gcj_lon:.6f},{gcj_lat:.6f}",
    }
    return f"{STATIC_MAP_URL}?{urllib.parse.urlencode(params)}"


def is_enabled() -> bool:
    """高德地理编码是否启用（默认关闭）。"""
    return _env("AEGIS_AMAP_GEOCODE_ENABLED", "0").lower() not in ("0", "false", "off", "no")


__all__ = [
    "AmapError",
    "SOURCE_NAME",
    "fetch_payload",
    "gcj02_to_wgs84",
    "geocode_region",
    "is_enabled",
    "wgs84_to_gcj02",
]
