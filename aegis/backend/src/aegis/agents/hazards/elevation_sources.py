"""高分辨率 DEM 来源登记与可达性核验（阶段 14）。

【本模块做什么】
1. 登记**核验过**的 DEM 来源：覆盖范围、分辨率、精度、时相、许可、机器可达性；
2. 提供 `probe_sources()`：逐个**实测**可达性（HTTP 状态），把"文档说能下"变成"本机刚试过"；
3. 明确登记**取不到**的情况（例如青藏高原没有免费 ≤10 m DEM）。

【红线】
1. 不采购、不注册账号；只登记免费公开且可匿名访问的来源。
2. 许可以**核验到的原文**为准；STAC 字段与官方条款不一致时两者都写出来。
3. 达不到 ≤10 m 的来源如实标注分辨率，不拿 30 m 冒充。
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime

log = logging.getLogger("aegis.agents.hazards.elevation_sources")

USER_AGENT = "aegis-elevation-sources/1.0"

#: 来源登记。`probe_url` 用于实测可达性；`resolution_m` 为真实分辨率（不是宣传口径）。
ELEVATION_SOURCES: tuple[dict, ...] = (
    {
        "source_id": "swisstopo_swissalti3d",
        "name": "swissALTI3D",
        "provider": "swisstopo",
        "coverage": "瑞士 + 列支敦士登",
        "resolution_m": [0.5, 2.0],
        "accuracy": "1σ 三维 0.3 m（新一代 LiDAR）；0.5 m（旧 LiDAR，<2000 m）；1–3 m（>2000 m 立体匹配）",
        "acquisition": "6 年更新周期；STAC 时相 2019–2026",
        "license": "STAC 字段写 proprietary；swisstopo OGD 条款为免费使用、须注明来源"
        "（条款原文本轮未在本机复核）",
        "machine_access": "STAC API + COG 直链，匿名（本机实测 HTTP 200）",
        "crs": "EPSG:2056（LV95）",
        "probe_url": "https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissalti3d",
        "fits_tibet": False,
        "note": "覆盖达沃斯与 Brienz 两个同框场地；读取需要 WGS84→LV95 换算，本轮未做点位读取接入",
    },
    {
        "source_id": "copernicus_glo30",
        "name": "Copernicus DEM GLO-30 Public",
        "provider": "ESA / DLR / Airbus",
        "coverage": "全球陆地（部分国家瓦片被扣留；青藏高原 N27–N36 × E078–E098 瓦片齐全）",
        "resolution_m": [30.0],
        "accuracy": "LE90 约 1.5–1.8 m（按瓦片 XML，例：拉萨瓦片 1.761 m）",
        "acquisition": "TanDEM-X 2010–2015；AWS 副本为 2021 版",
        "license": "Copernicus DEM 许可：免费，可复制/分发/改编，须注明 "
        "© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018",
        "machine_access": "匿名 AWS S3 + Earth Search STAC（本机实测 HTTP 200）",
        "crs": "EPSG:4326，垂直基准 EGM2008",
        "probe_url": "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N29_00_E091_00_DEM/"
        "Copernicus_DSM_COG_10_N29_00_E091_00_DEM.tif",
        "fits_tibet": True,
        "note": "**不是 ≤10 m**；是西藏目前唯一免费且覆盖完整的公开 DEM",
    },
    {
        "source_id": "copernicus_eea10",
        "name": "Copernicus DEM EEA-10",
        "provider": "ESA",
        "coverage": "39 个欧洲国家",
        "resolution_m": [10.0],
        "accuracy": "未核验",
        "acquisition": "未核验",
        "license": "仅限公共机构/欧盟机构/Copernicus 服务/欧盟资助研究",
        "machine_access": "非公开",
        "crs": "未核验",
        "probe_url": "",
        "fits_tibet": False,
        "note": "受限访问，且不覆盖亚洲",
    },
    {
        "source_id": "tandemx_12m",
        "name": "TanDEM-X 12 m DEM",
        "provider": "DLR",
        "coverage": "全球",
        "resolution_m": [12.0],
        "accuracy": "相对高程 2 m（坡度 <20%）",
        "acquisition": "2010–2015（2020 版 2016–2022）",
        "license": "仅科研使用；需 Investigator 注册 + 提案评审 + 签署协议 + 身份证件，"
        "2016-12-07 之后提交的提案收服务费",
        "machine_access": "无匿名通道",
        "crs": "未核验",
        "probe_url": "",
        "fits_tibet": True,
        "note": "**不接入**：需注册与付费，本项目不采购",
    },
    {
        "source_id": "fabdem",
        "name": "FABDEM V1-2",
        "provider": "University of Bristol / Fathom",
        "coverage": "全球",
        "resolution_m": [30.0],
        "accuracy": "未核验",
        "acquisition": "约 2020 快照",
        "license": "CC BY-NC-SA 4.0（**仅非商业**）",
        "machine_access": "匿名 HTTPS",
        "crs": "EPSG:4326",
        "probe_url": "https://data.bris.ac.uk/datasets/s5hqmjcdj8yo2ibzi9b4ew3sn/",
        "fits_tibet": True,
        "note": "**不接入**：非商业许可，且仍是 30 m",
    },
    {
        "source_id": "nepal_dtm",
        "name": "NepalDTM v1.1 / v2.1",
        "provider": "Nepal Survey Department / Zenodo",
        "coverage": "尼泊尔全境",
        "resolution_m": [8.0],
        "accuracy": "未核验",
        "acquisition": "2026-11-23 发布",
        "license": "CC BY 4.0（Zenodo 核实）",
        "machine_access": "Zenodo 匿名下载",
        "crs": "未核验",
        "probe_url": "https://zenodo.org/api/records/24483831",
        "fits_tibet": False,
        "note": "喜马拉雅南坡可用；另有 1 m 的 NepalDTM-G 是**超分辨率合成**，不得当作实测地形",
    },
    {
        "source_id": "usgs_3dep_1m",
        "name": "USGS 3DEP 1 m",
        "provider": "USGS",
        "coverage": "美国本土 + 夏威夷 + 波多黎各（按项目拼接，非无缝）",
        "resolution_m": [1.0],
        "accuracy": "未核验",
        "acquisition": "2014–2026 各项目",
        "license": "美国政府作品（公有领域惯例；措辞未核验）",
        "machine_access": "匿名 S3",
        "crs": "未核验",
        "probe_url": "https://prd-tnm.s3.amazonaws.com/",
        "fits_tibet": False,
        "note": "无官方 STAC",
    },
    {
        "source_id": "austria_bev_als_dgm",
        "name": "BEV ALS-DGM（奥地利）",
        "provider": "BEV",
        "coverage": "奥地利（55 幅）",
        "resolution_m": [1.0],
        "accuracy": "未核验",
        "acquisition": "2021/2024/2025 版次",
        "license": "第三方页面称 CC BY 4.0；**BEV 官方许可原文未核验**",
        "machine_access": "匿名 HTTPS（本机实测 HTTP 200，单幅约 5.65 GB BigTIFF）",
        "crs": "EPSG:3035",
        "probe_url": "https://data.bev.gv.at/download/ALS/DTM/20210401/"
        "ALS_DTM_CRS3035RES50000mN2650000E4300000.tif",
        "fits_tibet": False,
        "note": "可覆盖 avaKleinerOetscherbach 事件，但单幅体积很大",
    },
    {
        "source_id": "italy_tinitaly",
        "name": "TINITALY 1.1",
        "provider": "INGV",
        "coverage": "意大利",
        "resolution_m": [10.0],
        "accuracy": "未核验",
        "acquisition": "v1.1（2023）",
        "license": "CC BY 4.0",
        "machine_access": "匿名下载",
        "crs": "未核验",
        "probe_url": "https://tinitaly.pi.ingv.it/Download_Area1_1.html",
        "fits_tibet": False,
        "note": "",
    },
    {
        "source_id": "france_ign_rge_alti",
        "name": "IGN RGE ALTI",
        "provider": "IGN France",
        "coverage": "法国本土 + 海外",
        "resolution_m": [1.0, 5.0],
        "accuracy": "未核验",
        "acquisition": "2019–2026 元数据版本",
        "license": "Licence Ouverte（兼容 ODC-BY / CC BY 2.0）",
        "machine_access": "无需 API key；高程 REST + WMS",
        "crs": "EPSG:2154",
        "probe_url": "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
        "?lon=2.35&lat=48.85&resource=ign_rge_alti_wld",
        "fits_tibet": False,
        "note": "",
    },
    {
        "source_id": "tibet_none",
        "name": "青藏高原免费 ≤10 m DEM",
        "provider": "—",
        "coverage": "青藏高原/喜马拉雅",
        "resolution_m": [],
        "accuracy": "—",
        "acquisition": "—",
        "license": "—",
        "machine_access": "**不存在**",
        "crs": "—",
        "probe_url": "",
        "fits_tibet": True,
        "note": "核验结论：没有免费公开的 ≤10 m DEM；中国高分辨率 DEM 未公开发布。"
        "当前唯一免费选择是 Copernicus GLO-30（30 m）",
    },
)


def probe_sources(timeout: float = 30.0) -> list[dict]:
    """逐个实测可达性（只发 HEAD/GET 头，不下载数据）。"""
    results = []
    for source in ELEVATION_SOURCES:
        url = source.get("probe_url") or ""
        entry = {
            "source_id": source["source_id"],
            "resolution_m": source["resolution_m"],
            "fits_tibet": source["fits_tibet"],
            "probe_url": url,
        }
        if not url:
            entry.update({"reachable": None, "note": "无公开探测地址（受限或不存在）"})
            results.append(entry)
            continue
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read(256)
                entry.update({"reachable": True, "status": getattr(response, "status", None)})
        except urllib.error.HTTPError as exc:
            entry.update({"reachable": False, "status": exc.code, "note": f"HTTP {exc.code}"})
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            entry.update({"reachable": False, "status": None, "note": f"{type(exc).__name__}: {str(exc)[:80]}"})
        results.append(entry)
    return results


def source_table() -> list[dict]:
    return [dict(source) for source in ELEVATION_SOURCES]


def best_available_for(latitude: float, longitude: float) -> dict:
    """给定经纬度，返回该点**实际可用**的最高分辨率来源（粗判：青藏高原范围走 Copernicus）。"""
    in_tibet = 26.0 <= latitude <= 40.0 and 73.0 <= longitude <= 105.0
    if in_tibet:
        return {
            "source_id": "copernicus_glo30",
            "resolution_m": 30.0,
            "meets_10m_target": False,
            "reason": "青藏高原没有免费公开的 ≤10 m DEM；Copernicus GLO-30（30 m）是唯一免费且覆盖完整的选择",
        }
    in_switzerland = 45.8 <= latitude <= 47.8 and 5.9 <= longitude <= 10.5
    if in_switzerland:
        return {
            "source_id": "swisstopo_swissalti3d",
            "resolution_m": 2.0,
            "meets_10m_target": True,
            "reason": "瑞士全境有 0.5 m / 2 m 的 swissALTI3D（匿名 COG）",
        }
    return {
        "source_id": None,
        "resolution_m": None,
        "meets_10m_target": False,
        "reason": "该区域未登记已核验的 ≤10 m 来源；需按国家逐一核验后再定",
    }


__all__ = [
    "ELEVATION_SOURCES",
    "best_available_for",
    "probe_sources",
    "resolution_statement",
    "source_table",
]


def resolution_statement(source_id: str, processed_resolution_m: float | None = None) -> dict:
    """分辨率声明：原始分辨率与处理后分辨率必须分开记，且不得把重采样说成更高分辨率。

    阶段 15 明确要求：西藏路线不得把 30 m 重采样结果宣称为 10 m 数据，
    也不得输出缺乏分辨率支撑的场地级危险性结论。
    """
    source = next((item for item in ELEVATION_SOURCES if item["source_id"] == source_id), None)
    if source is None:
        return {"source_id": source_id, "available": False, "reason": "来源未登记"}
    original = source.get("resolution_m") or []
    finest_original = min(original) if original else None
    statement = {
        "source_id": source_id,
        "name": source.get("name"),
        "original_resolution_m": original,
        "finest_original_resolution_m": finest_original,
        "processed_resolution_m": processed_resolution_m,
        "resampled": bool(processed_resolution_m and finest_original and processed_resolution_m != finest_original),
        "claims": [],
    }
    if processed_resolution_m and finest_original and processed_resolution_m < finest_original:
        statement["claims"].append(
            f"处理后 {processed_resolution_m} m 网格**不改变**原始 {finest_original} m 分辨率；"
            "不得把它宣称为更高分辨率数据"
        )
    if finest_original is not None and finest_original > 10.0:
        statement["claims"].append(
            f"原始分辨率 {finest_original} m 不满足 ≤10 m；"
            "不得据此输出场地级危险性结论"
        )
    statement["supports_site_level_hazard"] = bool(finest_original is not None and finest_original <= 10.0)
    statement["unresolved_constraint"] = (
        None if statement["supports_site_level_hazard"] else "高分辨率 DEM 仍是未解决的数据约束"
    )
    return statement
