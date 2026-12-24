"""空间数据能力清单（本阶段实际可用 / 未接入 / 不可用）。

只记录**经过核对**的结论：
- `verified_available`：本仓库已经实际下载/读取并用于识别；
- `catalog_available`：数据已在仓库内，但只有目录点/统计，不含完整矢量；
- `not_ingested`：公开可获取，但本阶段未接入（文件过大、需要选择子集或解析栈）；
- `unavailable`：没有确认可用的公开数据源，或需要授权。

禁止把 `not_ingested` 当成"已使用"。识别结果里的 `evidence_sources` 只引用真实用到的条目。
"""

from __future__ import annotations


def spatial_data_registry() -> list[dict]:
    return [
        {
            "name": "NASA SRTM 1 arc-second DEM",
            "kind": "raster",
            "status": "verified_available",
            "url": "https://s3.amazonaws.com/elevation-tiles-prod/skadi/",
            "coverage": "全球 60°N–56°S（含西藏）",
            "resolution": "1 arc-second（约 30 m）",
            "crs": "EPSG:4326",
            "used_for": ["高程", "坡度", "坡向", "曲率", "起伏度", "汇流", "沟道"],
        },
        {
            "name": "NASA Global Landslide Catalog（本地目录）",
            "kind": "point_catalog",
            "status": "verified_available",
            "url": "https://gpm.nasa.gov/landslides/",
            "coverage": "全球事件点（含西藏）",
            "resolution": "事件点",
            "crs": "EPSG:4326",
            "used_for": ["历史灾害点", "时间/触发/规模"],
        },
        {
            "name": "GLOF Database V3.1（本地目录）",
            "kind": "point_catalog",
            "status": "verified_available",
            "url": "https://glofs.geo.uni-potsdam.de/",
            "coverage": "全球冰湖溃决事件点",
            "resolution": "事件点（无湖面/坝体几何）",
            "crs": "EPSG:4326",
            "used_for": ["历史溃决点"],
        },
        {
            "name": "DataV GeoAtlas 行政区划边界",
            "kind": "vector",
            "status": "verified_available",
            "url": "https://geo.datav.aliyun.com/areas_v3/bound/540400_full.json",
            "coverage": "西藏 3 个地市 36 个县域",
            "resolution": "行政边界矢量",
            "crs": "数据未声明；本仓库按 WGS84 使用（叠加 DEM 前应复核基准）",
            "used_for": ["区域名 → 行政中心点", "县域名"],
        },
        {
            "name": "Open-Meteo 逐小时气象（气温/新雪/雪深/风/零度层）",
            "kind": "model_reanalysis",
            "status": "verified_available",
            "url": "https://api.open-meteo.com/v1/forecast",
            "coverage": "全球（按坐标点）",
            "resolution": "1h / 1-11 km（供应商口径）",
            "crs": "经纬度点",
            "used_for": ["气温", "24h 新雪", "雪深", "风速", "零度层高度"],
            "note": "past_days 近期回算/分析场：不是气象站实测、也不是预报；"
            "只把注册表已声明的 air_temp_c / snow_depth_cm / new_snow_24h_cm 计入环境因子。",
        },
        {
            "name": "Sentinel-2 L2A 光学影像（Element84 Earth Search STAC + COG）",
            "kind": "raster",
            "status": "verified_available",
            "url": "https://earth-search.aws.element84.com/v1",
            "coverage": "全球（按坐标点检索近 90 天低云量影像）",
            "resolution": "10 m（红/近红外/绿）、20 m（短波红外/SCL）",
            "crs": "影像自带 UTM（按 GeoKey 解析 EPSG）",
            "used_for": ["NDVI 植被指数", "NDSI 雪指数", "NDWI 水体指数", "产品自带 SCL 分类占比"],
            "note": "卫星光学反演，**不是地面实测**；云/云影/饱和像元按产品 SCL 剔除；"
            "指数仅在两波段反射率均为正的像元上计算（数值有效性条件），被排除比例随结果披露；"
            "只给分布统计与产品分类占比，不设自造阈值、不下灾害结论。"
            "读取用自研 COG 窗口读取器（HTTPS 由 Python 证书库校验），不落盘。"
            "可选多时相（AEGIS_SATELLITE_MULTITEMPORAL=1）：给两期统计量差值，"
            "**只给差值，不做变化解释**；默认关闭（耗时与流量翻倍）。",
        },
        {
            "name": "冰湖分布矢量（如 ICIMOD/HMA 冰湖编目）",
            "kind": "vector",
            "status": "unavailable",
            "url": "",
            "coverage": "未确认可匿名获取的固定下载入口",
            "resolution": "",
            "crs": "",
            "used_for": [],
            "note": "没有可靠、可复现的公开下载源；不得用 DEM 低洼区代替冰湖。",
        },
        {
            "name": "居民点/道路/桥梁承灾体",
            "kind": "vector",
            "status": "unavailable",
            "url": "",
            "coverage": "未接入",
            "resolution": "",
            "crs": "",
            "used_for": [],
            "note": "OSM/国土调查数据未接入；exposure_evidence 一律标记不可用。",
        },
        {
            "name": "地质/岩性图",
            "kind": "vector",
            "status": "unavailable",
            "url": "",
            "coverage": "未接入",
            "resolution": "",
            "crs": "",
            "used_for": [],
            "note": "没有确认可用的全国/西藏公开矢量入口；不猜测岩性。",
        },
        {
            "name": "ESA WorldCover 2021 v200 土地覆盖（10 m）",
            "kind": "raster",
            "status": "verified_available",
            "url": "https://registry.opendata.aws/esa-worldcover-vito/",
            "download_url": "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/",
            "version": "v200（2021 年产品）",
            "license": "CC BY 4.0",
            "citation": "ESA WorldCover 2021 v200. DOI: 10.5281/zenodo.7254221",
            "coverage": "全球 3°×3° 瓦片（按左下角命名，如 N27E093）",
            "resolution": "10 m（1/12000°）",
            "crs": "EPSG:4326",
            "used_for": ["窗口内土地覆盖类别占比（树/灌/草/耕地/建成区/裸地/冰雪/水体/湿地）"],
            "note": "卫星土地覆盖产品（2021 年），不是地面实测、也不代表当前地表；"
            "只给类别占比，不设阈值、不做风险判断。由自研 COG 读取器按窗口读取，不落盘。",
        },
        {
            "name": "全球岩性图 GLiM（Hartmann & Moosdorf 2012）",
            "kind": "vector",
            "status": "unavailable",
            "url": "https://www.geo.uni-hamburg.de/geologie/forschung/aquatische-geochemie/glim.html",
            "coverage": "全球（1,235,400 个多边形）",
            "resolution": "约 1:3,750,000（面积加权）",
            "crs": "EPSG:4326",
            "used_for": [],
            "note": "完整矢量需经 CCGM 获取并受许可协议限制（镜像注明仅限个人研究、"
            "再分发或商用需书面许可）；PANGAEA 仅有 0.5° 栅格版（CC BY 3.0），"
            "粒度不足以支撑场地级地质条件判据。故本阶段不接入，地质条件保持 unknown。",
        },
        *_vector_registry_entries(),
    ]


def _vector_registry_entries() -> list[dict]:
    """河网/冰川矢量的**动态**登记（读上次探测缓存，廉价；不触发扫描）。

    记录：数据源与原始链接、版本与获取/检查时间、覆盖范围、坐标参考系、
    要素数量、读取与校验状态、不可用原因与缺失信息。
    """
    try:
        from aegis.agents.hazards.data_agent.tools.vector_probe import VECTOR_SOURCES, load_vector_status
    except Exception:  # 矢量模块不可用时不影响其余登记
        return []

    status = load_vector_status()
    checked_at = status.get("checked_at")
    entries: list[dict] = []
    for key, meta in VECTOR_SOURCES.items():
        source = (status.get("sources") or {}).get(key) or {}
        available = bool(source.get("available"))
        entries.append(
            {
                "name": meta["name"],
                "kind": "vector",
                "status": "verified_available" if available else "not_ingested",
                "url": meta["url"],
                "download_url": meta["download_url"],
                "version": meta["version"],
                "license": meta["license"],
                "citation": meta["citation"],
                "coverage": (source.get("coverage") or {}).get("dataset_bbox"),
                "resolution": meta["geometry"],
                "crs": meta["crs"],
                "feature_count_total": source.get("feature_count_total"),
                "feature_count_in_window": source.get("feature_count_in_window"),
                "read_status": source.get("read_status") or "not_checked",
                "validation": source.get("validation") or {},
                "checked_at": checked_at,
                "files": source.get("files") or [],
                "used_for": ["数据可用性与覆盖核对", "要素数量统计"],
                "note": source.get("reason")
                or "只提供数据可用性/覆盖/数量/质量信息；不据此判断泥石流或冰湖溃决风险。",
            }
        )
    return entries


def spatial_data_summary() -> dict:
    items = spatial_data_registry()
    return {
        "verified": [item["name"] for item in items if item["status"] == "verified_available"],
        "catalog_only": [item["name"] for item in items if item["status"] == "catalog_available"],
        "not_ingested": [item["name"] for item in items if item["status"] == "not_ingested"],
        "unavailable": [item["name"] for item in items if item["status"] == "unavailable"],
        "items": items,
    }


__all__ = ["spatial_data_registry", "spatial_data_summary"]
