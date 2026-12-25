"""河网与冰川矢量探针（阶段：矢量接入）。

【它做什么】
  读取本地已下载的 HydroRIVERS（河网）与 RGI 6.0（冰川边界）shapefile，按区域坐标点
  周边窗口做**空间检索**，只输出：
    · 数据是否可用、不可用原因；
    · 数据集覆盖范围（整体 bbox）与查询窗口；
    · 窗口内要素数量与数据自带的数量型属性合计（河段长度、冰川面积）；
    · 数据来源、版本、许可、坐标系、几何类型与校验状态。

【红线（本模块绝不做的事）】
1. **不做任何风险判断**：不根据河网判断泥石流风险，不根据冰川边界判断冰湖溃决风险；
   不产出"危险/高风险/威胁"之类的结论。
2. 不把 DEM 低洼区当冰湖；不生成未经验证的灾害结论。
3. 数据缺失/不可读 → 如实 `available=False` + 原因，**不编数、不用 Mock 顶替**。
4. 只读，不改数据文件；不执行数据目录里的任何代码。

【性能】
  百万级要素（HydroRIVERS 亚洲 143 万条）不能逐条解析几何。
  这里按 .shp 的记录头顺序扫描 bbox（纯二进制读取），命中后再用 pyshp 读完整几何与属性。
"""

from __future__ import annotations

import json
import logging
import os
import struct
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.vector_probe")

#: 矢量数据根目录（可用环境变量覆盖）。默认在运行目录的 data/vectors 下。
DEFAULT_VECTOR_DIR = "data/vectors"

#: 查询窗口半径（公里）。只用于"这一带有没有数据"，不是风险范围。
DEFAULT_RADIUS_KM = 10.0

#: 数据源静态元信息（来源/版本/许可/引用）。许可与引用均按数据方权威说明记录。
VECTOR_SOURCES: dict[str, dict] = {
    "hydrorivers": {
        "name": "HydroRIVERS v1.0（亚洲）",
        "url": "https://hydrosheds.org/products/hydrorivers",
        "download_url": "https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_as_shp.zip",
        "version": "v1.0",
        "license": "HydroSHEDS 许可协议（见 HydroSHEDS_TechDoc_v1_4.pdf）：可免费用于科研、教育与商业用途，需注明出处；"
        "部分第三方目录称其为 CC BY 4.0，以产品页与 TechDoc 为准。",
        "citation": "Lehner, B., & Grill, G. (2013). Global river hydrography and network routing. "
        "Hydrological Processes, 27(15), 2171-2186. https://doi.org/10.1002/hyp.9740",
        "crs": "EPSG:4326",
        "geometry": "POLYLINE（河段）",
        "expected_files": ["HydroRIVERS_v10_as_shp/HydroRIVERS_v10_as.shp"],
        "env_path": "AEGIS_HYDRO_RIVERS_SHP",
        "search_glob": "hydrorivers_raw/extracted/**/HydroRIVERS_v10_as.shp",
    },
    "rgi": {
        "name": "Randolph Glacier Inventory 6.0（区域文件）",
        "url": "https://www.glims.org/RGI/",
        "download_url": "https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/",
        "version": "RGI 6.0（2017-07-28 发布）",
        "license": "CC BY 4.0（NSIDC 数据页为权威说明）",
        "citation": "RGI Consortium (2017). Randolph Glacier Inventory – A Dataset of Global Glacier Outlines: "
        "Version 6.0: Technical Report, GLIMS, Boulder, Colorado, USA. DOI: https://doi.org/10.7265/N5-RGI-60",
        "crs": "EPSG:4326",
        "geometry": "POLYGON（冰川边界）",
        "expected_files": ["13_rgi60_CentralAsia.shp", "15_rgi60_SouthAsiaEast.shp"],
        "env_path": "AEGIS_RGI_SHP",
        "search_glob": "rgi*_raw/extracted/*.shp",
    },
}


class VectorError(Exception):
    """矢量读取失败：message 直接作为对用户的失败原因。"""


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def vector_dir() -> Path:
    return Path(_env("AEGIS_VECTOR_DATA_DIR", DEFAULT_VECTOR_DIR))


def status_cache_path() -> Path:
    return vector_dir() / "status.json"


def _resolve_shapefiles(source_key: str) -> list[Path]:
    """定位某数据源的 shapefile：环境变量优先（可用分号分隔多个），否则按约定目录搜索。"""
    meta = VECTOR_SOURCES[source_key]
    explicit = _env(meta["env_path"])
    if explicit:
        paths = [Path(part.strip()) for part in explicit.split(";") if part.strip()]
        return [p for p in paths if p.exists()]
    root = vector_dir()
    return sorted(root.glob(meta["search_glob"]))


def _iter_record_bboxes(shp_path: Path):
    """顺序扫描 .shp 的记录头，只取 bbox（不解析几何）。

    .shp 结构：100 字节文件头 → 记录（8 字节大端记录头 + 内容）。
    内容开头是 4 字节小端 shape type，随后按类型带 X/Y 或 Xmin/Ymin/Xmax/Ymax。
    """
    with shp_path.open("rb") as handle:
        handle.seek(100)
        index = 0
        while True:
            header = handle.read(8)
            if len(header) < 8:
                return
            _record_number, content_length_words = struct.unpack(">ii", header)
            content_length = content_length_words * 2
            start = handle.tell()
            type_bytes = handle.read(4)
            if len(type_bytes) < 4:
                return
            shape_type = struct.unpack("<i", type_bytes)[0]
            if shape_type == 0:  # Null shape
                bbox = None
            elif shape_type in (1, 11, 21):  # Point / PointZ / PointM
                xy = handle.read(16)
                if len(xy) < 16:
                    return
                x, y = struct.unpack("<2d", xy)
                bbox = (x, y, x, y)
            else:
                raw = handle.read(32)
                if len(raw) < 32:
                    return
                bbox = struct.unpack("<4d", raw)
            handle.seek(start + content_length)
            yield index, shape_type, bbox
            index += 1


def _bbox_intersects(candidate, query) -> bool:
    if candidate is None:
        return False
    return not (candidate[2] < query[0] or candidate[0] > query[2] or candidate[3] < query[1] or candidate[1] > query[3])


def _query_bbox(latitude: float, longitude: float, radius_km: float) -> tuple[float, float, float, float]:
    import math

    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(latitude))))
    return (longitude - dlon, latitude - dlat, longitude + dlon, latitude + dlat)


def _geometry_valid(shape) -> bool:
    """几何有效性：坐标有限且在经纬度合理范围内（本模块只读 WGS84 数据）。"""
    try:
        bbox = shape.bbox
    except Exception:
        return False
    if not bbox or len(bbox) != 4:
        return False
    return all(-180.0 <= value <= 180.0 for value in (bbox[0], bbox[2])) and all(-90.0 <= value <= 90.0 for value in (bbox[1], bbox[3]))


def _probe_shapefile(path: Path, query_bbox, *, max_features: int = 5000) -> dict:
    """对单个 shapefile 做窗口检索；返回数量与数据自带属性合计（不做任何判断）。"""
    import shapefile

    total = 0
    hits: list[int] = []
    invalid_headers = 0
    for index, _shape_type, bbox in _iter_record_bboxes(path):
        total += 1
        if bbox is None:
            continue
        if not all(abs(value) <= 1e9 for value in bbox):
            invalid_headers += 1
            continue
        if _bbox_intersects(bbox, query_bbox):
            hits.append(index)
            if len(hits) >= max_features:
                break

    reader = shapefile.Reader(str(path))
    try:
        shape_type_name = reader.shapeTypeName
        dataset_bbox = [round(value, 4) for value in reader.bbox] if reader.bbox else []
        field_names = [field[0] for field in reader.fields[1:]]
        prj_path = path.with_suffix(".prj")
        prj = prj_path.read_text(encoding="utf-8", errors="replace")[:200] if prj_path.exists() else ""

        invalid_geometry = 0
        length_km_total = 0.0
        area_km2_total = 0.0
        attribute_samples: list[dict] = []
        for index in hits:
            try:
                shape = reader.shape(index)
                record = reader.record(index)
            except Exception as exc:  # 单条读取失败不影响整体，如实计数
                invalid_geometry += 1
                log.warning("[VectorProbe] %s 记录 %s 读取失败: %s", path.name, index, exc)
                continue
            if not _geometry_valid(shape):
                invalid_geometry += 1
                continue
            row = dict(zip(field_names, list(record), strict=False))
            if isinstance(row.get("LENGTH_KM"), (int, float)):
                length_km_total += float(row["LENGTH_KM"])
            if isinstance(row.get("Area"), (int, float)):
                area_km2_total += float(row["Area"])
            if len(attribute_samples) < 3:
                attribute_samples.append(
                    {
                        key: row.get(key)
                        for key in ("HYRIV_ID", "RGIId", "LENGTH_KM", "CATCH_SKM", "DIS_AV_CMS", "Area", "BgnDate", "EndDate")
                        if key in row
                    }
                )
    finally:
        reader.close()

    return {
        "file": path.name,
        "shape_type": shape_type_name,
        "crs_prj": prj,
        "dataset_bbox": dataset_bbox,
        "feature_count_total": total,
        "feature_count_in_window": len(hits),
        "window_truncated": len(hits) >= max_features,
        "invalid_geometry_count": invalid_geometry,
        "invalid_header_bbox_count": invalid_headers,
        "attributes": {
            "length_km_total": round(length_km_total, 3) if length_km_total else None,
            "area_km2_total": round(area_km2_total, 3) if area_km2_total else None,
            "samples": attribute_samples,
        },
        "fields": field_names[:20],
    }


def probe_vectors(region: str = "", *, radius_km: float = DEFAULT_RADIUS_KM, point_resolver=None) -> dict:
    """探测河网与冰川矢量数据；只报可用性/覆盖/数量/质量，不做风险判断。"""
    if _env("AEGIS_VECTOR_ENABLED", "0").lower() in ("0", "false", "off", "no"):
        return {"name": "vectors", "available": False, "reason": "未启用矢量取数（AEGIS_VECTOR_ENABLED=0）"}

    point = None
    if region:
        if point_resolver is None:
            from aegis.agents.hazards.data_agent.tools.live_precipitation import resolve_point

            point_resolver = resolve_point
        try:
            point = point_resolver(region)
        except Exception as exc:
            return {"name": "vectors", "available": False, "reason": f"坐标不可追溯：{exc}"}

    query_bbox = _query_bbox(float(point["latitude"]), float(point["longitude"]), radius_km) if point else None

    sources: dict[str, dict] = {}
    any_available = False
    for key, meta in VECTOR_SOURCES.items():
        paths = _resolve_shapefiles(key)
        entry = {
            "name": meta["name"],
            "url": meta["url"],
            "download_url": meta["download_url"],
            "version": meta["version"],
            "license": meta["license"],
            "citation": meta["citation"],
            "crs": meta["crs"],
            "geometry": meta["geometry"],
            "expected_files": meta["expected_files"],
            "files": [str(path) for path in paths],
        }
        if not paths:
            entry.update(
                {
                    "available": False,
                    "reason": f"本地没有数据文件（期望：{meta['expected_files']}；"
                    f"可从 {meta['download_url']} 下载，或用 {meta['env_path']} 指定路径）",
                    "feature_count_total": None,
                    "feature_count_in_window": None,
                }
            )
            sources[key] = entry
            continue

        files: list[dict] = []
        error = ""
        for path in paths:
            try:
                files.append(_probe_shapefile(path, query_bbox) if query_bbox else _probe_shapefile(path, (-180, -90, 180, 90)))
            except (VectorError, OSError, struct.error) as exc:
                error = f"{path.name} 读取失败：{type(exc).__name__}: {exc}"
                log.warning("[VectorProbe] %s", error)
        if not files:
            entry.update({"available": False, "reason": error or "数据文件读取失败", "feature_count_total": None})
            sources[key] = entry
            continue

        entry.update(
            {
                "available": True,
                "reason": "",
                "feature_count_total": sum(item["feature_count_total"] for item in files),
                "feature_count_in_window": sum(item["feature_count_in_window"] for item in files),
                "coverage": {
                    "dataset_bbox": files[0]["dataset_bbox"],
                    "query_bbox": [round(value, 4) for value in query_bbox] if query_bbox else None,
                    "radius_km": radius_km if point else None,
                },
                "read_status": "ok",
                "validation": {
                    "invalid_geometry_count": sum(item["invalid_geometry_count"] for item in files),
                    "invalid_header_bbox_count": sum(item["invalid_header_bbox_count"] for item in files),
                    "window_truncated": any(item["window_truncated"] for item in files),
                },
                "files": files,
            }
        )
        any_available = True
        sources[key] = entry

    result = {
        "name": "vectors",
        "available": any_available,
        "reason": "" if any_available else "河网与冰川矢量数据均不可用（详见各数据源原因）",
        "checked_at": datetime.now(UTC).isoformat(),
        "query": {"region": region, "radius_km": radius_km, "point": point},
        "sources": sources,
        "semantics_note": "本模块只提供数据可用性、覆盖范围、要素数量与质量信息；不据此判断泥石流或冰湖溃决风险，也不产出任何灾害结论。",
    }
    try:
        cache = status_cache_path()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # 缓存写不进去不影响本次结果
        log.warning("[VectorProbe] 状态缓存写入失败: %s", exc)
    return result


def load_vector_status() -> dict:
    """读取上次探测缓存（廉价，供注册表与报告使用；不触发扫描）。"""
    path = status_cache_path()
    if not path.exists():
        return {"name": "vectors", "available": False, "reason": "尚未探测（无 status.json 缓存）", "sources": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"name": "vectors", "available": False, "reason": f"状态缓存不可读：{type(exc).__name__}", "sources": {}}


__all__ = [
    "DEFAULT_RADIUS_KM",
    "VECTOR_SOURCES",
    "VectorError",
    "load_vector_status",
    "probe_vectors",
    "vector_dir",
]
