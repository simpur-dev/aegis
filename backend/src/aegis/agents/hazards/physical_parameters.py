"""物理参数接入（阶段 14）。

【本模块只做三件事】
1. 接入**能真正取到**的参数：OpenLandMap SoilDB 的质地与容重（30 m COG，CC BY 4.0）；
2. 登记**取不到**的参数并写明原因（不拿文献默认值冒充数据）；
3. 给强度类参数提供"声明区间 + 敏感性分析"的入口——没有现场试验时，只能声明区间。

【红线】
1. 不编造参数值；取不到就返回 `available=False` + 具体原因。
2. 每个参数都带来源、单位、空间尺度、适用范围与不确定性。
3. 单位以**元数据原文**为准；元数据自相矛盾时如实标 `unit_conflict`，不替它选一个。
4. 强度参数（c′、φ′ 等）没有试验数据时只能给区间，不得伪装成实测值。
"""

from __future__ import annotations

import logging
import math
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from aegis.agents.hazards.data_agent.tools import soil_cog
from aegis.agents.hazards.data_agent.tools.satellite_cog import CogError, open_header, read_window
from aegis.agents.hazards.data_agent.tools.soil_cog import SoilRangeReader

# 两层任务使用不同的有界线程池，等待网络分段时不会占满分段工作线程。
_LAYERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="soil-layer")

log = logging.getLogger("aegis.agents.hazards.physical_parameters")

OPENLANDMAP_STAC = "https://stac.opengeohub.org/v1/cat/openlandmap"
BULK_DENSITY_COLLECTION = "bd.core_iso.11272.2017.g.cm3_g_go"
USER_AGENT = "aegis-physical-parameters/1.0"

#: 糙率来源登记。
#:
#: 【为什么只有一张"软件默认表"进了 ROUGHNESS_TABLE】
#:   · USGS WSP 2339 是权威指南，但数值表在 PDF 里，本环境没有 PDF 解析工具，无法核验；
#:   · HEC-RAS 手册在本机 SSL 握手失败；
#:   · 唯一按 **ESA WorldCover 全部 11 类**给出数值、且可核验的是 MRRpy 的默认查表（MIT）。
#:     它是**软件文档默认值，不是同行评议的糙率表**，因此每一项都标 `is_default_table=True`，
#:     并附 NRCS Kansas 2016 的允许区间供敏感性分析（区间映射 WorldCover→NLCD 是本项目自己的映射，
#:     必须可审阅）。
ROUGHNESS_SOURCES: tuple[dict, ...] = (
    {
        "source_id": "mrrpy_worldcover_table",
        "name": "MRRpy 文档 5.4.3 Land-cover tables（ESA WorldCover 查表）",
        "provider": "MRRpy（开源软件文档）",
        "url": "https://mrrpy.readthedocs.io/en/stable/manual/roughness/",
        "license": "MIT",
        "status": "ingested",
        "reason": "按 WorldCover 11 类给出 n；软件默认值，非同行评议表",
    },
    {
        "source_id": "nrcs_kansas_2016",
        "name": "NRCS Kansas：Manning's n Values for Various Land Covers（2016）",
        "provider": "USDA NRCS Kansas",
        "url": "https://rashms.com/wp-content/uploads/2021/01/Mannings-n-values-NLCD-NRCS.pdf",
        "license": "美国政府作品（第三方镜像；nrcs.usda.gov 返回 403）",
        "status": "ingested_as_ranges",
        "reason": "按 NLCD 给出正常值与允许区间；用于敏感性分析，映射到 WorldCover 需审阅",
    },
    {
        "source_id": "usgs_wsp_2339",
        "name": "Guide for Selecting Manning's Roughness Coefficients for Natural Channels and Flood Plains",
        "provider": "USGS（Arcement & Schneider 1989，Water-Supply Paper 2339）",
        "url": "https://pubs.usgs.gov/wsp/2339/report.pdf",
        "license": "美国政府公有领域",
        "status": "not_ingested",
        "reason": "数值表在 PDF 里，本环境没有 PDF 解析工具，未核验任何数值",
    },
    {
        "source_id": "hec_ras_hydraulic_reference",
        "name": "HEC-RAS Hydraulic Reference Manual（糙率表）",
        "provider": "USACE HEC",
        "url": "https://www.hec.usace.army.mil/confluence/rasdocs/ras1dtechref/latest",
        "license": "美国政府公有领域",
        "status": "not_ingested",
        "reason": "本机访问该域名 SSL 握手失败，未能核验数值",
    },
)

#: WorldCover 类别 → 糙率默认值（MRRpy 查表）+ NRCS 允许区间（敏感性分析用）。
#:
#: `manning_n` 是**软件默认值**；`nrcs_range` 来自 NRCS Kansas 2016 的"允许区间"，
#: 区间是按 NLCD 类别给的，WorldCover→NLCD 的对应是本项目自己的映射（写在 `nlcd_analogue`），
#: 使用前必须审阅——两个来源对林地的取值相差可达 5 倍。
ROUGHNESS_TABLE: dict[str, dict] = {
    "tree_cover": {
        "manning_n": 0.15,
        "nlcd_analogue": "41/42/43 森林",
        "nrcs_normal": 0.16,
        "nrcs_range": [0.10, 0.16],
        "caveat": "MRRpy 0.15 与 NRCS 0.16 接近，但 HydroMT-Wflow 的运动波路由表给 0.5——口径不同不可混用",
    },
    "shrubland": {"manning_n": 0.10, "nlcd_analogue": "52 灌丛", "nrcs_normal": 0.10, "nrcs_range": [0.07, 0.16]},
    "grassland": {"manning_n": 0.04, "nlcd_analogue": "71 草地", "nrcs_normal": 0.035, "nrcs_range": [0.025, 0.05]},
    "cropland": {"manning_n": 0.06, "nlcd_analogue": "82 耕地", "nrcs_normal": 0.035, "nrcs_range": [0.025, 0.05]},
    "built_up": {
        "manning_n": 0.015,
        "nlcd_analogue": "22/23/24 建成区",
        "nrcs_normal": 0.10,
        "nrcs_range": [0.06, 0.20],
        "caveat": "建成区糙率随不透水率变化极大，必须按不透水率分级",
    },
    "bare_or_sparse_vegetation": {"manning_n": 0.03, "nlcd_analogue": "31 裸地", "nrcs_normal": 0.025, "nrcs_range": [0.023, 0.030]},
    "snow_and_ice": {
        "manning_n": 0.05,
        "nlcd_analogue": "无 NLCD 对应类",
        "nrcs_normal": None,
        "nrcs_range": None,
        "caveat": "NRCS 表没有冰雪类；只有软件默认表给出数值",
    },
    "permanent_water_bodies": {"manning_n": 0.03, "nlcd_analogue": "11 开放水面", "nrcs_normal": 0.040, "nrcs_range": [0.025, 0.05]},
    "herbaceous_wetland": {"manning_n": 0.05, "nlcd_analogue": "95 草本湿地", "nrcs_normal": 0.070, "nrcs_range": [0.050, 0.085]},
    "mangroves": {
        "manning_n": 0.07,
        "nlcd_analogue": "无 NLCD 对应类",
        "nrcs_normal": None,
        "nrcs_range": None,
        "caveat": "只有软件默认表给出数值",
    },
    "moss_and_lichen": {
        "manning_n": 0.04,
        "nlcd_analogue": "无 NLCD 对应类",
        "nrcs_normal": None,
        "nrcs_range": None,
        "caveat": "只有软件默认表给出数值",
    },
}

#: 土壤水力参数（θs/θr/α/Ksat）需要 ROSETTA 土壤传递函数；本环境没有可用实现。
SOIL_HYDRAULIC_STATUS = {
    "available": False,
    "reason": "换算需要 ROSETTA 土壤传递函数（PyPI `rosetta-soil`，USDA-ARS，CC0，仅依赖 numpy，"
    "权重随包分发、可离线运行）。已获授权并安装在项目隔离虚拟环境；"
    "若本环境未装，调用 soil_hydraulic_parameters(lat, lon) 会如实返回 unavailable",
    "what_is_available": "OpenLandMap SoilDB 容重与质地（见 fetch_bulk_density / fetch_soil_texture）",
    "note": "ISRIC SoilGrids REST API 在本机超时不可达，因此输入采用 OpenLandMap SoilDB",
}

#: 强度参数：没有现场试验，只能声明区间做敏感性分析。
STRENGTH_PARAMETER_RANGES: dict[str, dict] = {
    "cohesion_kpa": {
        "parameter": "有效黏聚力 c′",
        "unit": "kPa",
        "declared_range": [0.0, 45.0],
        "basis": "公开案例研究的实验室实测值区间（如贵州普安灰土 45.21 kPa、红壤 10.73 kPa）",
        "source_url": "https://www.mdpi.com/2073-4441/14/4/524",
        "is_measured": False,
        "note": "区间用于敏感性分析，**不得**当作场地实测值；无试验时不得据此出绝对安全系数",
    },
    "friction_angle_deg": {
        "parameter": "有效内摩擦角 φ′",
        "unit": "°",
        "declared_range": [12.0, 30.0],
        "basis": "公开案例研究的实验室实测值区间（红壤 12.6°、灰土 19.0°、Scilla 30°）",
        "source_url": "https://www.mdpi.com/2073-4441/14/4/524",
        "is_measured": False,
        "note": "安全系数对 φ′ 极敏感，必须做区间扫描",
    },
    "unit_weight_kn_m3": {
        "parameter": "土体容重 γ",
        "unit": "kN/m³",
        "declared_range": [16.0, 21.0],
        "basis": "由容重（g/cm³）×9.81 换算；容重可从 OpenLandMap SoilDB 读取（见 fetch_bulk_density）",
        "source_url": "https://www.mdpi.com/2073-4441/14/4/524",
        "is_measured": False,
        "note": "若已取到容重，应优先用实测栅格值而不是区间",
    },
}


def _get_json(url: str, timeout: float) -> dict:
    return soil_cog.catalog(url, timeout, USER_AGENT)


def _point(href: str, longitude: float, latitude: float, timeout: float) -> tuple[int | None, SoilRangeReader]:
    deadline = time.monotonic() + timeout
    with soil_cog.locked_source(href, deadline) as waited:
        for attempt in range(2):
            reader = SoilRangeReader(href, timeout=soil_cog.remaining(deadline), user_agent=USER_AGENT)
            reader.lock_wait_ms = waited
            reader.refresh = attempt > 0
            try:
                header = open_header(reader, head_bytes=8192)
                col, row = header.pixel_of(longitude, latitude)
                if not (0 <= col < header.width and 0 <= row < header.height):
                    return None, reader
                center = int(read_window(reader, header, col, row, 1, 1)[0, 0])
                break
            except soil_cog.VersionChanged:
                if attempt:
                    raise
        reader.commit()
        return center, reader


def _receipts(item: dict, readers: list[SoilRangeReader]) -> dict:
    return {
        "requests": sum(reader.requests for reader in readers),
        "lock_wait_ms": round(sum(reader.lock_wait_ms for reader in readers), 2),
        "download_ms": round(sum(reader.download_ms for reader in readers), 2),
        "bytes_fetched": sum(reader.bytes_fetched for reader in readers),
        "cache_hits": sum(reader.cache_hits for reader in readers),
        "catalog_cache_hit": item.get("_cache_hit", False),
        "fetched_at": datetime.fromtimestamp(max(reader.fetched for reader in readers), UTC).isoformat(),
    }


def _bulk_density_asset(item: dict, depth: str, resolution: str) -> tuple[str, dict]:
    wanted = f"bdcore_m_{resolution}_bg{depth}"
    for name, asset in (item.get("assets") or {}).items():
        if wanted in name:
            return name, asset
    return "", {}


def fetch_bulk_density(
    latitude: float,
    longitude: float,
    *,
    depth: str = "0..30cm",
    resolution: str = "30m",
    timeout: float = 180.0,
) -> dict:
    """读取 OpenLandMap SoilDB 容重（30 m COG，CC BY 4.0）。

    返回值里的单位**以元数据原文为准**：该数据集的 `cube:variables` 写 kg/m3、
    集合 id 写 g.cm3、资产表达式写 `data * 0.01`——三者并不一致，
    因此 `unit_conflict=True`，使用方必须先核实再换算。
    """
    try:
        deadline = time.monotonic() + timeout
        item = _get_json(f"{OPENLANDMAP_STAC}/collections/{BULK_DENSITY_COLLECTION}/items?limit=1", soil_cog.remaining(deadline))
        features = item.get("features") or []
        if not features:
            return {"parameter": "bulk_density", "available": False, "reason": "STAC 集合没有可用条目"}
        feature = features[0]
        asset_name, asset = _bulk_density_asset(feature, depth, resolution)
        if not asset:
            return {
                "parameter": "bulk_density",
                "available": False,
                "reason": f"集合里没有 {resolution} / {depth} 的资产",
            }
        href = str(asset.get("href") or "")
        bands = (asset.get("bands") or [{}])[0]
        scale = float(bands.get("raster:scale") or 1.0)
        offset = float(bands.get("raster:offset") or 0.0)
        nodata = bands.get("nodata")
        cube_unit = ((asset.get("cube:variables") or {}).get("data") or {}).get("unit", "")
        expression = asset.get("expression", "")

        center, reader = _point(href, longitude, latitude, soil_cog.remaining(deadline))
        if center is None:
            return {"parameter": "bulk_density", "available": False, "reason": "坐标点落在栅格范围外"}
        if nodata is not None and center == int(nodata):
            return {
                "parameter": "bulk_density",
                "available": False,
                "reason": f"该点为 nodata（{nodata}）",
                "source": {"asset_href": href},
            }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, CogError, KeyError, IndexError) as exc:
        return {
            "parameter": "bulk_density",
            "available": False,
            "reason": f"读取失败：{type(exc).__name__}: {str(exc)[:160]}",
        }

    return {
        "parameter": "bulk_density",
        "available": True,
        "value_raw": center,
        "value_scaled": round(center * scale + offset, 4),
        "scale": scale,
        "offset": offset,
        "nodata": nodata,
        "declared_unit": cube_unit,
        "collection_id": BULK_DENSITY_COLLECTION,
        "collection_unit_hint": "g.cm3（集合 id 中的单位提示）",
        "asset_expression": expression,
        "unit_conflict": True,
        "unit_note": "元数据自相矛盾：cube:variables 写 kg/m3、集合 id 写 g.cm3、资产表达式为 data*0.01；"
        "使用前必须核实真实单位，本模块不代为换算",
        "spatial_scale": f"{resolution} 栅格像元（坐标所在像元）",
        "depth": depth,
        "is_measured": False,
        "data_kind": "model_prediction_map",
        "uncertainty": "块预测（block prediction）产品，不是点位实测；像元值代表 30 m 网格平均",
        "source": {
            "provider": "OpenLandMap / OpenGeoHub（OLM-SoilDB）",
            "collection": BULK_DENSITY_COLLECTION,
            "asset": asset_name,
            "asset_href": href,
            "stac": f"{OPENLANDMAP_STAC}/collections/{BULK_DENSITY_COLLECTION}",
            "license": (feature.get("properties") or {}).get("license") or "CC-BY-4.0（集合元数据）",
            "time_range": [
                (feature.get("properties") or {}).get("start_datetime"),
                (feature.get("properties") or {}).get("end_datetime"),
            ],
        },
        "point": {"latitude": latitude, "longitude": longitude},
        **_receipts(item, [reader]),
    }


def assign_roughness(worldcover_class: str) -> dict:
    """按土地覆盖类别给糙率。

    【口径】返回的 `manning_n` 是**软件默认表**（MRRpy），不是实测糙率；
    `nrcs_range` 来自 NRCS Kansas 2016 的允许区间，用于敏感性分析。
    任何使用都必须先做敏感性分析，不得把默认值当实测值。
    """
    entry = ROUGHNESS_TABLE.get(str(worldcover_class or ""))
    if entry is None:
        return {
            "parameter": "manning_n",
            "available": False,
            "worldcover_class": worldcover_class,
            "reason": "该类别不在已接入的糙率表里（见 ROUGHNESS_SOURCES）",
            "sources": list(ROUGHNESS_SOURCES),
        }
    return {
        "parameter": "manning_n",
        "available": True,
        "worldcover_class": worldcover_class,
        "is_default_table": True,
        "is_measured": False,
        "calibration_required": True,
        "source_id": "mrrpy_worldcover_table",
        "source_url": "https://mrrpy.readthedocs.io/en/stable/manual/roughness/",
        "range_source_id": "nrcs_kansas_2016",
        "unit": "s/m^(1/3)",
        "spatial_scale": "按 WorldCover 10 m 类别赋值",
        "applicability": "坡面漫流；渠道糙率另查（MRRpy 5.4.2 渠道表）",
        "uncertainty": "不同来源对同一类别可差 3–10 倍（如林地 0.15 vs 0.5），必须做区间扫描",
        **entry,
    }


SOIL_TEXTURE_COLLECTION = "soil_texture_go"


def _queued_point(href: str, longitude: float, latitude: float, deadline: float) -> tuple[int | None, SoilRangeReader]:
    return _point(href, longitude, latitude, soil_cog.remaining(deadline))


def fetch_soil_texture(
    latitude: float,
    longitude: float,
    *,
    depth: str = "0..30cm",
    resolution: str = "30m",
    timeout: float = 180.0,
) -> dict:
    """读取 OpenLandMap SoilDB 质地（黏粒/粉粒/砂粒，百分比；uint8，nodata=255，无缩放）。"""
    try:
        deadline = time.monotonic() + timeout
        item = _get_json(f"{OPENLANDMAP_STAC}/collections/{SOIL_TEXTURE_COLLECTION}/items?limit=1", soil_cog.remaining(deadline))
        features = item.get("features") or []
        if not features:
            return {"parameter": "soil_texture", "available": False, "reason": "STAC 集合没有可用条目"}
        feature = features[0]
        values: dict = {}
        hrefs: dict = {}
        readers = []
        jobs = {}
        for fraction in ("clay", "sand", "silt"):
            wanted = f"soildbtxt_{fraction}_m_{resolution}_bg{depth}"
            asset = (feature.get("assets") or {}).get(wanted)
            if not asset:
                continue
            href = str(asset.get("href") or "")
            nodata = (asset.get("bands") or [{}])[0].get("nodata")
            jobs[fraction] = (nodata, _LAYERS.submit(_queued_point, href, longitude, latitude, deadline))
        for fraction, (nodata, job) in jobs.items():
            center, reader = job.result(timeout=soil_cog.remaining(deadline))
            if center is None:
                continue
            readers.append(reader)
            values[fraction] = None if (nodata is not None and center == int(nodata)) else center
            hrefs[fraction] = reader.url
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, CogError, KeyError, IndexError) as exc:
        return {
            "parameter": "soil_texture",
            "available": False,
            "reason": f"读取失败：{type(exc).__name__}: {str(exc)[:160]}",
        }

    if not values or all(value is None for value in values.values()):
        return {
            "parameter": "soil_texture",
            "available": False,
            "reason": "该点质地全部为 nodata",
            "values": values,
        }

    return {
        "parameter": "soil_texture",
        "available": True,
        "values_percent": values,
        "unit": "%（质量百分比）",
        "depth": depth,
        "spatial_scale": f"{resolution} 栅格像元（坐标所在像元）",
        "is_measured": False,
        "data_kind": "model_prediction_map",
        "uncertainty": "块预测产品，不是点位实测",
        "source": {
            "provider": "OpenLandMap / OpenGeoHub（OLM-SoilDB）",
            "collection": SOIL_TEXTURE_COLLECTION,
            "asset_hrefs": hrefs,
            "stac": f"{OPENLANDMAP_STAC}/collections/{SOIL_TEXTURE_COLLECTION}",
            "time_range": [
                (feature.get("properties") or {}).get("start_datetime"),
                (feature.get("properties") or {}).get("end_datetime"),
            ],
        },
        "point": {"latitude": latitude, "longitude": longitude},
        **_receipts(item, readers),
    }


def soil_hydraulic_parameters(latitude: float | None = None, longitude: float | None = None, **kwargs) -> dict:
    """土壤水力参数（θr/θs/α/n/Ksat）。

    输入（质地 + 容重）现在**真的能取到**；换算需要 ROSETTA。
    ROSETTA 不可用时如实返回 unavailable，并把已取到的输入一并给出。
    """
    if latitude is None or longitude is None:
        return {"parameter": "soil_hydraulic", **SOIL_HYDRAULIC_STATUS}

    deadline = time.monotonic() + kwargs.get("timeout", 180.0)
    density_kwargs = {key: value for key, value in kwargs.items() if key in ("depth", "resolution", "timeout")}
    density_job = _LAYERS.submit(fetch_bulk_density, latitude, longitude, **density_kwargs)
    texture = fetch_soil_texture(latitude, longitude, **kwargs)
    try:
        density = density_job.result(timeout=max(0.0, deadline - time.monotonic()))
    except TimeoutError:
        density_job.cancel()
        density = {"parameter": "bulk_density", "available": False, "reason": "土壤读取超出总时限"}
    inputs = {"texture": texture, "bulk_density": density}

    try:
        from rosetta import rosetta as rosetta_predict
    except ImportError:
        return {
            "parameter": "soil_hydraulic",
            "available": False,
            "reason": "ROSETTA 土壤传递函数不可用（本环境未安装 rosetta-soil）；未换算 θr/θs/α/n/Ksat，质地与容重的可用性见各项输入",
            "inputs": inputs,
        }

    values = (texture.get("values_percent") or {}) if texture.get("available") else {}
    if not values or density.get("available") is not True:
        return {
            "parameter": "soil_hydraulic",
            "available": False,
            "reason": "质地或容重取不到，无法运行 ROSETTA",
            "inputs": inputs,
        }
    fractions = [
        value
        for key in ("sand", "silt", "clay")
        if isinstance(value := values.get(key), (float, int)) and not isinstance(value, bool) and 0 <= value <= 100
    ]
    if len(fractions) != 3 or not sum(fractions):
        return {"parameter": "soil_hydraulic", "available": False, "reason": "砂粒、粉粒或黏粒缺测或无效", "inputs": inputs}
    # ROSETTA v3 支持单用质地的模型 2。元数据单位冲突时保留原件，但不猜测容重单位。
    texture_only = bool(density.get("unit_conflict"))
    record = [fractions if texture_only else [*fractions, density.get("value_scaled")]]
    try:
        mean, stdev, codes = rosetta_predict(3, record)
        if int(codes[0]) != (2 if texture_only else 3) or not all(math.isfinite(v) for v in (*mean[0], *stdev[0])):
            raise ValueError("未得到与输入匹配的有效水力参数")
    except Exception as exc:  # ROSETTA 运行失败如实返回
        return {
            "parameter": "soil_hydraulic",
            "available": False,
            "reason": f"ROSETTA 运行失败：{type(exc).__name__}: {str(exc)[:120]}",
            "inputs": inputs,
        }
    names = ("theta_r", "theta_s", "alpha_1_per_cm", "n", "ksat_cm_per_day", "k0_cm_per_day", "l")
    return {
        "parameter": "soil_hydraulic",
        "available": True,
        "model": "ROSETTA v3 model 2（仅 SSC）" if texture_only else "ROSETTA v3 model 3（SSC + 容重）",
        "used_inputs": ["texture"] if texture_only else ["texture", "bulk_density"],
        "estimation_method": "pedotransfer（土壤传递函数，神经网络统计模型）",
        "is_measured": False,
        "is_calibrated": False,
        "calibration_note": "ROSETTA 输出是**估算值**，不是实测参数，更不是已标定参数；"
        "任何定量使用前必须按 stdev 做敏感性分析，并在报告中写明这是 pedotransfer 估算",
        "values": dict(zip(names, [float(value) for value in mean[0]], strict=True)),
        "stdev": dict(zip(names, [float(value) for value in stdev[0]], strict=True)),
        "codes": [str(code) for code in codes],
        "units": {
            "theta_r": "cm3/cm3",
            "theta_s": "cm3/cm3",
            "alpha_1_per_cm": "1/cm",
            "n": "-",
            "ksat_cm_per_day": "cm/day",
            "k0_cm_per_day": "cm/day",
            "l": "-",
        },
        "applicability": "适用于矿质土壤的参数估算；不适用于有机土、砾石含量高的土、冻土或强烈结构化土体",
        "uncertainty": "ROSETTA 自带标准差（stdev）即为估算不确定度；输入为栅格的块预测值，误差会叠加",
        "inputs": inputs,
        "input_source_note": (
            "OpenLandMap SoilDB 容重单位存在冲突，仅读取质地参与估算。" if texture_only else "使用 OpenLandMap SoilDB 的质地与容重估算。"
        ),
        "source": {
            "package": "rosetta-soil",
            "version": "0.3.2（PyPI，本项目隔离虚拟环境安装）",
            "license": "CC0 1.0",
            "citations": [
                "Schaap, Leij & van Genuchten 2001, J. Hydrol. 251:163-176（v1）",
                "Schaap, Nemes & van Genuchten 2004, Vadose Zone J. 3:1455-1463（v2）",
                "Zhang & Schaap 2017, J. Hydrol. 547:39-53（v3）",
            ],
        },
    }


def _rosetta_available() -> bool:
    try:
        import rosetta  # noqa: F401
    except ImportError:
        return False
    return True


def parameter_status() -> dict:
    """参数接入现状总表。"""
    return {
        "bulk_density": "available（OpenLandMap SoilDB 30 m COG，CC BY 4.0；单位元数据自相矛盾，需核实）",
        "soil_texture": "available（OpenLandMap SoilDB 质地百分比，CC BY 4.0）",
        "manning_n": "available_as_default_table（MRRpy WorldCover 查表 + NRCS 允许区间；软件默认值，须做敏感性分析）",
        "soil_hydraulic": (
            "available_as_pedotransfer_estimate（ROSETTA v3 model 2/3；**估算值，非实测、非已标定**，必须按 stdev 做敏感性分析）"
            if _rosetta_available()
            else "not_available（未安装 rosetta-soil；质地与容重已可取到）"
        ),
        "strength_parameters": "declared_ranges_only（无现场试验，只能声明区间做敏感性分析）",
    }


__all__ = [
    "BULK_DENSITY_COLLECTION",
    "OPENLANDMAP_STAC",
    "ROUGHNESS_SOURCES",
    "ROUGHNESS_TABLE",
    "SOIL_HYDRAULIC_STATUS",
    "SOIL_TEXTURE_COLLECTION",
    "STRENGTH_PARAMETER_RANGES",
    "assign_roughness",
    "fetch_bulk_density",
    "fetch_soil_texture",
    "parameter_status",
    "soil_hydraulic_parameters",
]
