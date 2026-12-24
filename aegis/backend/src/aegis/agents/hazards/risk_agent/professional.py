"""专业评价方法与定量准入（五类灾害各自独立）。

本模块只做三件事：
1. 声明每类灾害的**专业依据**（仅收录已核实的标准/文献，注明适用范围）；
2. 盘点当前真实指标（降雨/地形/历史/重点区域/承灾体），给出覆盖率；
3. 判断是否满足定量评价条件。**不提供自拟权重、阈值或评分公式**。

结论口径：
- 没有经核实的定量方法/参数时，`quantitative.status` 必须是
  `method_unavailable` / `insufficient_data`，`professional.risk_level="undetermined"`；
- 定性部分给"关注程度"（attention），不冒充正式风险等级。
"""

from __future__ import annotations

from datetime import UTC, datetime

LANDSLIDE = "landslide"
ROCKFALL = "rockfall"
DEBRIS_FLOW = "debris_flow"
AVALANCHE = "avalanche"
LAKE_OUTBURST = "lake_outburst"

#: 已核实的标准/文献（只写能确认的要素；不确定的字段留空并说明）。
S_DZT_0438 = {
    "type": "industry_standard",
    "name": "地质灾害风险调查评价规范（1:50000）",
    "code": "DZ/T 0438-2023",
    "issuer": "中华人民共和国自然资源部",
    "published": "2023-04-19",
    "effective": "2023-08-01",
    "scope": "崩塌、滑坡、泥石流、地面塌陷、地裂缝、地面沉降的风险调查评价（1:50000）",
    "used_for": "灾害形成条件/易发性与风险调查的评价框架、专业指标分类",
    "not_for": "本项目没有获得可直接套用的西藏本地实时预警阈值表；不能把调查评价指标当作实时预警算法。",
}
S_GBT_40112 = {
    "type": "national_standard",
    "name": "地质灾害危险性评估规范",
    "code": "GB/T 40112-2021",
    "issuer": "国家市场监督管理总局、国家标准化管理委员会",
    "published": "2021-05-21",
    "effective": "2021-12-01",
    "scope": "地质灾害易发区内工程建设与规划的地质灾害危险性评估",
    "used_for": "危险性评估的术语、原则与评估范围界定",
    "not_for": "面向建设项目/规划，不是实时气象风险预警；本项目不将其分级表直接用作实时等级。",
}
S_DZT_0449 = {
    "type": "industry_standard",
    "name": "地质灾害气象风险预警规范",
    "code": "DZ/T 0449-2023",
    "issuer": "中华人民共和国自然资源部",
    "published": "2023",
    "effective": "2024-01-01",
    "scope": "地质灾害气象风险预警",
    "used_for": "确认降雨触发是气象风险预警的核心维度；作为评价框架依据",
    "not_for": "本项目未获取其阈值表/本地化参数，不能据此生成预警等级。",
}
S_DZT_0220 = {
    "type": "industry_standard",
    "name": "泥石流灾害防治工程勘查规范",
    "code": "DZ/T 0220-2006",
    "issuer": "中华人民共和国国土资源部",
    "published": "2006-06-05",
    "effective": "2006-09-01",
    "scope": "泥石流灾害调查与防治工程勘查",
    "used_for": "流域/沟道/物源等勘查指标的分类参考",
    "not_for": "勘查规范，不含可直接用于实时风险判定的权重与阈值。",
}
S_GLOF_RESEARCH = {
    "type": "peer_reviewed_research",
    "name": "冰碛湖溃决易发性的定量评价（余斌等，Earth Science）",
    "code": "doi:10.3799/dqkx.2021.161",
    "issuer": "",
    "published": "2021",
    "effective": "",
    "scope": "冰碛湖溃决易发性评价研究",
    "used_for": "说明冰湖溃决需要湖盆/坝体/冰川几何与物性参数",
    "not_for": "论文模型针对特定冰碛湖样本，不能直接迁移为西藏实时风险等级；本项目未实现。",
}
S_GLOF_SURVEY = {
    "type": "peer_reviewed_research",
    "name": "青藏高原冰湖溃决灾害隐患识别、发育规律及危险性评价（地质通报）",
    "code": "doi:10.12097/j.issn.1671-2552.2023.05.006",
    "issuer": "",
    "published": "2023",
    "effective": "",
    "scope": "青藏高原冰湖遥感解译与危险性评价",
    "used_for": "说明需要冰湖面/冰川/坝体空间数据",
    "not_for": "本项目没有冰湖/冰川/坝体矢量，无法执行该评价。",
}
S_AVALANCHE_NONE = {
    "type": "no_verified_standard",
    "name": "雪崩风险评价",
    "code": "",
    "issuer": "",
    "published": "",
    "effective": "",
    "scope": "",
    "used_for": "",
    "not_for": "未检索到可核实的国家/行业雪崩风险评价标准；项目现有综述参考文献不足以支撑定级。",
}
# ---- 阶段 4：已联网核验的国际框架/文献（2026-12-20）----
S_CAINE_1980 = {
    "type": "peer_reviewed_research",
    "name": "降雨强度—历时对浅层滑坡与泥石流的控制（Caine, 1980）",
    "code": "doi:10.1080/04353676.1980.11879996",
    "issuer": "Geografiska Annaler: Series A, Physical Geography 62(1-2), 23-27",
    "published": "1980",
    "effective": "",
    "scope": "浅层滑坡与泥石流的降雨强度—历时下限包络（全球 73 个事件）",
    "used_for": "降雨触发条件的**文献候选判据**（I = 14.82·D^-0.39，D 取 10 分钟–10 天），只用于提示需关注，不用于否定",
    "not_for": "全球下限包络、区域与场地依赖、不含前期土壤含水；不得作为本地阈值或预警定级依据。",
}
S_NHESS_2023 = {
    "type": "peer_reviewed_research",
    "name": "基于物理雪层模拟的自然干雪雪崩活动预测（NHESS 2023）",
    "code": "https://nhess.copernicus.org/articles/23/3445/2023",
    "issuer": "Natural Hazards and Earth System Sciences 23, 3445",
    "published": "2023",
    "effective": "",
    "scope": "区分有/无自然干雪雪崩日的 24h 新雪阈值（9–17 cm，中位 12 cm）",
    "used_for": "新增降雪加载条件的**文献候选判据**，只用于提示需关注",
    "not_for": "统计最优阈值、存在假阴性、区域差异明显；不是官方危险等级规则，不得据此定级。",
}
S_HUGGEL_2004 = {
    "type": "peer_reviewed_research",
    "name": "瑞士阿尔卑斯冰川灾害评估程序（Huggel et al., 2004）",
    "code": "doi:10.1139/t04-053",
    "issuer": "Canadian Geotechnical Journal 41(6), 1068-1083",
    "published": "2004",
    "effective": "",
    "scope": "冰碛坝溃决概率的定性指标（坝体类型、freeboard/坝高比、坝宽/坝高比、入湖涌浪、极端气象事件）",
    "used_for": "说明冰湖溃决危险性评估需要哪些指标；本项目缺湖面/坝体/冰川矢量，无法执行",
    "not_for": "指标为定性分级，未给出可直接套用的数值阈值；不得据此计算溃决概率。",
}
S_EAWS = {
    "type": "international_framework",
    "name": "European Avalanche Warning Services 危险等级与矩阵定义",
    "code": "https://www.avalanches.org/?p=144/",
    "issuer": "EAWS",
    "published": "2025",
    "effective": "",
    "scope": "雪崩危险等级由雪层稳定性、稳定性频率分布与雪崩规模综合判定",
    "used_for": "纠正性依据：危险等级不得仅凭新雪深度映射",
    "not_for": "等级适用于区域与时间段、非单坡；本项目缺雪层剖面与稳定性数据，无法据此定级。",
}

#: 每类灾害：专业指标、定量方法条件、缺失项说明、依据。
HAZARD_PROFILES: dict[str, dict] = {
    LANDSLIDE: {
        "hazard_cn": "滑坡",
        "sources": [S_DZT_0438, S_GBT_40112, S_CAINE_1980],
        "susceptibility_indicators": [
            ("slope_deg", "坡度", "terrain"),
            ("relief_m", "地形起伏度", "terrain"),
            ("curvature", "曲率", "terrain"),
            ("lithology", "岩性/地层", "geology"),
            ("structure", "构造/软弱面", "geology"),
            ("land_cover", "土地覆盖/植被", "landcover"),
        ],
        "trigger_indicators": [
            ("rainfall_mm_h", "短时降雨强度", "rainfall"),
            ("rainfall_window_mm", "累计降雨", "rainfall"),
            ("soil_moisture", "土壤含水率/前期有效降雨", "monitoring"),
            ("groundwater_depth_m", "地下水埋深", "monitoring"),
            ("displacement_mm_day", "地表位移", "monitoring"),
        ],
        "quantitative_method": {
            "name": "极限平衡/边坡稳定性定量分析",
            "requirements": ["geom_geometry", "shear_strength", "pore_pressure", "rainfall_infiltration"],
            "requirement_indicators": {
                "geom_geometry": ["slope_deg", "relief_m"],
                "shear_strength": [],
                "pore_pressure": [],
                "rainfall_infiltration": ["rainfall_window_mm", "antecedent_rainfall"],
            },
            "missing_reason": "缺少岩土力学参数（c、φ）、孔隙水压与入渗模型；仅有 DEM 地形不能计算稳定性系数。",
        },
        "limitations": [
            "坡度大不等于滑坡风险高；没有岩性/结构面/地下水，无法判定坡体稳定性。",
            "历史案例是经验证据，不是当前实时状态。",
        ],
    },
    ROCKFALL: {
        "hazard_cn": "崩塌危岩",
        "sources": [S_DZT_0438, S_GBT_40112],
        "susceptibility_indicators": [
            ("slope_deg", "坡度", "terrain"),
            ("relief_m", "高差", "terrain"),
            ("aspect", "坡向", "terrain"),
            ("joint_set", "节理/结构面", "geology"),
            ("rock_strength", "岩体强度", "geology"),
            ("block_size", "危岩体规模", "field_survey"),
        ],
        "trigger_indicators": [
            ("rainfall_mm_h", "降雨", "rainfall"),
            ("freeze_thaw", "冻融/温度变化", "monitoring"),
            ("vibration", "振动/地震", "monitoring"),
            ("displacement_mm_day", "裂缝/变形", "monitoring"),
        ],
        "quantitative_method": {
            "name": "危岩稳定性/落石运动学分析",
            "requirements": ["joint_geometry", "rock_strength", "block_geometry", "slope_profile"],
            "requirement_indicators": {
                "joint_geometry": [],
                "rock_strength": [],
                "block_geometry": [],
                "slope_profile": ["slope_deg", "relief_m", "aspect"],
            },
            "missing_reason": "缺少结构面产状、岩体强度、危岩体几何与现场裂缝监测；DEM 只能给地形，不能替代岩体结构调查。",
        },
        "limitations": [
            "坡度≥45°只是陡崖地形，不等于危岩；没有结构面数据不能判定失稳模式。",
            "运动路径是地形代理，不是落石动力学模型。",
        ],
    },
    DEBRIS_FLOW: {
        "hazard_cn": "泥石流",
        "sources": [S_DZT_0438, S_DZT_0220, S_DZT_0449, S_CAINE_1980],
        "susceptibility_indicators": [
            ("basin_area_km2", "汇水面积", "terrain"),
            ("channel_length_km", "沟道长度", "terrain"),
            ("channel_gradient", "沟道纵比降", "terrain"),
            ("relief_m", "流域高差", "terrain"),
            ("sediment_supply", "物源储量/分布", "field_survey"),
            ("channel_blockage", "沟道堵塞/堆积", "field_survey"),
        ],
        "trigger_indicators": [
            ("rainfall_mm_h", "短时降雨强度", "rainfall"),
            ("rainfall_window_mm", "累计降雨", "rainfall"),
            ("antecedent_rainfall", "前期有效降雨", "rainfall"),
            ("snowmelt", "融雪/冰雪融水", "monitoring"),
        ],
        "quantitative_method": {
            "name": "降雨阈值/发生概率模型",
            "requirements": ["local_rainfall_threshold", "rainfall_intensity_duration", "sediment_supply", "channel_conditions"],
            "requirement_indicators": {
                "local_rainfall_threshold": [],
                "rainfall_intensity_duration": ["rainfall_mm_h", "rainfall_window_mm", "antecedent_rainfall"],
                "sediment_supply": ["sediment_supply"],
                "channel_conditions": ["channel_blockage"],
            },
            "missing_reason": "未取得可追溯的西藏本地降雨阈值（DZ/T 0449-2023 的本地化阈值表未获取），且缺少物源/堵塞调查；不能自拟阈值计算概率。",
        },
        "limitations": [
            "流域面积、纵比降是孕灾条件，不等于当前会发生泥石流。",
            "历史事件数量不能当作频率概率（目录不完整、区域偏置未知）。",
        ],
    },
    AVALANCHE: {
        "hazard_cn": "冰岩雪崩",
        "sources": [S_DZT_0438, S_AVALANCHE_NONE, S_EAWS, S_NHESS_2023],
        "susceptibility_indicators": [
            ("elevation_m", "高程", "terrain"),
            ("slope_deg", "坡度", "terrain"),
            ("aspect", "坡向", "terrain"),
            ("glacier_extent", "冰川边界", "glacier"),
            ("snow_depth", "积雪深度", "monitoring"),
            ("ice_rock_stability", "冰/雪/岩体稳定性", "monitoring"),
        ],
        "trigger_indicators": [
            ("snowfall", "降雪", "monitoring"),
            ("temperature", "温度/冻融", "monitoring"),
            ("rainfall_mm_h", "降雨", "rainfall"),
            ("earthquake", "地震/冰崩扰动", "monitoring"),
        ],
        "quantitative_method": {
            "name": "雪崩/冰崩稳定性与运动模型",
            "requirements": ["snow_depth", "snow_stability_index", "ice_geometry", "terrain_profile"],
            "requirement_indicators": {
                "snow_depth": [],
                "snow_stability_index": [],
                "ice_geometry": [],
                "terrain_profile": ["slope_deg", "aspect", "elevation_m"],
            },
            "missing_reason": "缺少雪深、积雪稳定性、冰体几何与温度监测；无法区分冰崩/雪崩/岩崩，也不能计算发生概率。",
        },
        "limitations": [
            "高海拔+陡坡只是地形条件，不能据此判断雪崩发生概率。",
            "历史事件的亚型只能按触发字段粗分，可能误分。",
        ],
    },
    LAKE_OUTBURST: {
        "hazard_cn": "冰湖溃决",
        "sources": [S_DZT_0438, S_GLOF_RESEARCH, S_GLOF_SURVEY, S_HUGGEL_2004],
        "susceptibility_indicators": [
            ("lake_area", "冰湖面积", "lake_vector"),
            ("lake_level", "水位/水量", "monitoring"),
            ("dam_height", "坝高", "dam_survey"),
            ("dam_width", "坝宽", "dam_survey"),
            ("dam_slope", "坝体坡度", "dam_survey"),
            ("glacier_area", "母冰川面积", "glacier"),
            ("lake_glacier_distance", "冰湖-冰川关系", "glacier"),
        ],
        "trigger_indicators": [
            ("ice_avalanche_into_lake", "冰崩/雪崩入湖", "monitoring"),
            ("rapid_lake_level_rise", "水位快速上涨", "monitoring"),
            ("seepage", "渗漏/管涌", "monitoring"),
            ("earthquake", "地震扰动", "monitoring"),
        ],
        "quantitative_method": {
            "name": "冰碛坝稳定性/溃决洪水模型",
            "requirements": ["lake_polygon", "dam_geometry", "glacier_extent", "bathymetry", "downstream_geometry"],
            "requirement_indicators": {
                "lake_polygon": [],
                "dam_geometry": [],
                "glacier_extent": [],
                "bathymetry": [],
                "downstream_geometry": ["relief_m"],
            },
            "missing_reason": "没有冰湖面、冰碛坝几何、冰川边界与下游承灾体数据；不能把 DEM 低洼区当冰湖，也无法计算坝体稳定性/溃决洪水。",
        },
        "limitations": [
            "缺少湖面/坝体/冰川矢量，潜在危险冰湖无法识别。",
            "历史溃决点只能说明曾经发生过，不代表当前湖体状态。",
        ],
    },
}

#: 指标维度 → 当前可用的数据来源说明。
_DIMENSION_SOURCE = {
    "terrain": "SRTM DEM（NASA，约 30 m）",
    "rainfall": "Open-Meteo 近期逐小时降雨（模型近期回算，非雨量计实测）",
    "geology": "未接入",
    "landcover": "未接入",
    "monitoring": "未接入",
    "glacier": "未接入",
    "lake_vector": "未接入",
    "dam_survey": "未接入",
    "field_survey": "未接入",
}


def _observed_value(indicator: str, context: dict) -> tuple[object, str, str] | None:
    """从真实数据上下文取指标值。返回 (value, unit, source) 或 None。"""
    terrain = context.get("terrain") or {}
    features = terrain.get("terrain_features") or {}
    elevation = (terrain.get("elevation_statistics") or {}).get("elevation_m") or {}
    hydrology = terrain.get("hydrological_features") or {}
    precip = (context.get("environment") or {}).get("precipitation") or {}
    zones = context.get("danger_zones") or {}

    if indicator == "slope_deg":
        value = (features.get("slope") or {}).get("mean_deg")
        return (value, "°", "SRTM DEM · Horn 3×3") if value is not None else None
    if indicator == "relief_m":
        value = elevation.get("relief_m")
        return (value, "m", "SRTM DEM") if value is not None else None
    if indicator == "curvature":
        value = (features.get("curvature") or {}).get("mean_per_m")
        return (value, "1/m", "SRTM DEM · Laplacian") if value is not None else None
    if indicator == "aspect":
        value = (features.get("aspect") or {}).get("dominant")
        return (value, "", "SRTM DEM") if value is not None else None
    if indicator == "elevation_m":
        value = elevation.get("max")
        return (value, "m", "SRTM DEM") if value is not None else None
    if indicator == "basin_area_km2":
        value = (hydrology.get("basin") or {}).get("area_km2")
        return (value, "km²", "SRTM DEM · priority-flood/D8") if value is not None else None
    if indicator == "channel_length_km":
        value = (hydrology.get("channel") or {}).get("main_length_km")
        return (value, "km", "SRTM DEM · D8") if value is not None else None
    if indicator == "channel_gradient":
        value = ((hydrology.get("channel") or {}).get("gradient") or {}).get("m_per_km")
        return (value, "m/km", "SRTM DEM · main channel") if value is not None else None
    if indicator == "land_cover":
        # 阶段 8：遥感 NDVI（卫星光学反演，不是地面实测）。
        rs = (context.get("environment") or {}).get("remote_sensing") or {}
        ndvi = ((rs.get("ndvi") or {}).get("mean")) if isinstance(rs.get("ndvi"), dict) else None
        return (ndvi, "NDVI", "Sentinel-2 L2A（卫星光学反演，云/云影已按 SCL 剔除）") if ndvi is not None else None
    if indicator == "rainfall_mm_h":
        value = precip.get("max_hourly_mm")
        return (value, "mm/h", "Open-Meteo past_days") if value is not None else None
    if indicator == "rainfall_window_mm":
        value = precip.get("sum_window_mm")
        unit = "mm"
        return (value, unit, "Open-Meteo past_days") if value is not None else None
    if indicator == "antecedent_rainfall":
        value = precip.get("sum_24h_mm")
        return (value, "mm/24h", "Open-Meteo past_days") if value is not None else None
    if indicator == "lake_glacier_distance":
        return None
    if indicator == "glacier_extent":
        zones_features = zones.get("zones") or []
        if any(z.get("spatial_evidence", {}).get("subtype") for z in zones_features):
            return None
    return None


def _indicator_rows(profile: dict, context: dict) -> list[dict]:
    rows = []
    for group, key in (("susceptibility", "susceptibility_indicators"), ("trigger", "trigger_indicators")):
        for indicator, label, dimension in profile.get(key, []):
            observed = _observed_value(indicator, context)
            rows.append(
                {
                    "key": indicator,
                    "label": label,
                    "group": group,
                    "dimension": dimension,
                    "status": "observed" if observed else "missing",
                    "value": observed[0] if observed else None,
                    "unit": observed[1] if observed else "",
                    "source": observed[2] if observed else _DIMENSION_SOURCE.get(dimension, "未接入"),
                }
            )
    return rows


def build_professional_assessment(
    hazard_type: str,
    *,
    region: str = "",
    intent: dict | None = None,
    context: dict | None = None,
    qualitative: dict | None = None,
) -> dict:
    """组装专业评价结果（不产生自拟等级/权重）。"""
    profile = HAZARD_PROFILES.get(hazard_type, {})
    context = context or {}
    qualitative = qualitative or {}
    indicators = _indicator_rows(profile, context)
    observed = [row for row in indicators if row["status"] == "observed"]
    coverage = round(len(observed) / len(indicators), 3) if indicators else 0.0
    quantitative = profile.get("quantitative_method") or {}
    requirements = list(quantitative.get("requirements") or [])
    mapping = quantitative.get("requirement_indicators") or {}
    observed_keys = {row["key"] for row in indicators if row["status"] == "observed"}
    missing_requirements = [
        req
        for req in requirements
        if not mapping.get(req) or any(key not in observed_keys for key in mapping.get(req, []))
    ]
    missing = [row["key"] for row in indicators if row["status"] == "missing"]

    # 定量准入（阶段 5）：不再是写死的 False，而是可核验的四项检查
    # （算法参数齐备 / 已标定 / 已验证且有验证数据集 / 输入数据齐备）。
    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    terrain_ctx = context.get("terrain") or {}
    precip_ctx = (context.get("environment") or {}).get("precipitation") or {}
    available_inputs: set[str] = set()
    if terrain_ctx.get("available"):
        available_inputs |= {"DEM", "slope_profile", "slope_angle"}
    if precip_ctx:
        available_inputs.add("rainfall_time_series")
    readiness = method_readiness(hazard_type, available_indicators=sorted(available_inputs))
    method_ready = bool(readiness["ready"])
    quantitative_status = "method_unavailable" if quantitative else "not_defined"
    quantitative_reason = quantitative.get("missing_reason", "没有可核实的定量方法与参数。")
    if not method_ready and readiness["reasons"]:
        quantitative_reason = f"{quantitative_reason}；准入未通过：{' | '.join(readiness['reasons'][:3])}"

    zones = context.get("danger_zones") or {}
    zone_counts = zones.get("zone_counts") or {}
    historical = context.get("historical_evidence") or {}
    precip = (context.get("environment") or {}).get("precipitation") or {}
    attention = qualitative.get("attention") or {}

    return {
        "hazard_type": hazard_type,
        "region": region,
        "research_focus": (intent or {}).get("focus", ""),
        "assessment_mode": "qualitative",
        "assessment_status": "completed_qualitative",
        "quantitative": {
            "status": quantitative_status,
            "method": quantitative.get("name", ""),
            "requirements": requirements,
            "missing_requirements": missing_requirements,
            "method_ready": method_ready,
            "reason": quantitative_reason,
            "standard_or_model_source": profile.get("sources", []),
            # 准入检查明细：每个候选方法缺什么、为什么不能用（可核验）
            "admission": readiness,
        },
        "hazard_susceptibility": {
            "indicators": [row for row in indicators if row["group"] == "susceptibility"],
            "observed_count": len([row for row in indicators if row["group"] == "susceptibility" and row["status"] == "observed"]),
            "note": "地形/空间条件只说明孕灾背景，不等于已失稳或已具备触发条件。",
        },
        "current_trigger_conditions": {
            "indicators": [row for row in indicators if row["group"] == "trigger"],
            "rainfall": {
                "available": bool(precip),
                "sum_24h_mm": precip.get("sum_24h_mm"),
                "sum_window_mm": precip.get("sum_window_mm"),
                "window_hours": precip.get("window_hours"),
                "complete": precip.get("complete"),
                "data_kind": precip.get("data_kind"),
                "is_observation": precip.get("is_observation"),
                "is_forecast": precip.get("is_forecast"),
                "source_url": precip.get("source_url"),
            },
            "observed_trigger_matches": list((intent or {}).get("triggers") or []),
            "note": "降雨为近期回算/分析场，不是气象站实测；无本地阈值，不能据此计算发生概率。",
        },
        "risk_level": "undetermined",
        "risk_level_basis": (
            "没有可核实的定量方法/本地阈值/完整参数，按规范要求保留未知（undetermined）；"
            "仅输出风险关注程度与证据链，不冒充正式风险等级。"
        ),
        "attention": attention,
        "evaluation_method": {
            "name": "证据化定性研判 + 定量准入检查",
            "version": "PROFESSIONAL-v1",
            "what_it_does": "逐项核对专业指标、历史案例、当前降雨、地形与重点区域，给出关注程度与缺口",
            "what_it_does_not_do": "不计算发生概率、不输出未经标准支持的等级、不把地形关注区认定为高风险区",
        },
        "standard_or_model_source": profile.get("sources", []),
        "indicator_observations": indicators,
        "indicator_coverage": {
            "ratio": coverage,
            "observed": len(observed),
            "total": len(indicators),
            "by_dimension": {
                dim: {
                    "observed": len([r for r in indicators if r["dimension"] == dim and r["status"] == "observed"]),
                    "total": len([r for r in indicators if r["dimension"] == dim]),
                }
                for dim in sorted({r["dimension"] for r in indicators})
            },
        },
        "historical_evidence": {
            "case_count": historical.get("case_count", 0),
            "reference_case_ids": [c.get("event_id") for c in (historical.get("reference_cases") or []) if c.get("event_id")][:8],
            "trigger_matched_events": historical.get("matched_trigger_events", 0),
            "note": "历史案例是经验证据，不是当前实时状态，也不是概率样本。",
        },
        "danger_zone_evidence": {
            "available": bool(zones.get("available")),
            "counts": zone_counts,
            "top_zone_ids": [z.get("area_id") for z in (zones.get("zones") or [])][:8],
            "note": "地形关注区只是候选片区，不能等同于高风险区。",
        },
        "exposure_evidence": {
            "available": False,
            "reason": "未接入居民点/道路/桥梁数据，无法评价综合风险与影响对象。",
        },
        "uncertainty": list(qualitative.get("uncertainties") or []) + [
            "没有本地化定量阈值/参数，风险等级保持 undetermined。",
            "降雨数据为近期模型回算，非雨量计实测。",
        ],
        "evidence_completeness": qualitative.get("evidence_sufficiency", "insufficient"),
        "missing_data": missing,
        "limitations": list(profile.get("limitations") or []) + [
            "本结果不能用于正式预警发布或人员转移决策。",
        ],
        "calculation_trace": [
            "1) 读取真实历史事件、降雨、DEM 地形与重点区域结果",
            "2) 按灾种专业指标表逐项判定 observed/missing（不填 0）",
            "3) 检查定量方法的必需参数是否齐备 → 当前均不满足",
            "4) 采用证据化定性研判给出关注程度与证据链",
            "5) risk_level 保留 undetermined，不伪造等级",
        ],
        "is_mock": False,
        "generated_at": datetime.now(UTC).isoformat(),
    }


__all__ = ["HAZARD_PROFILES", "build_professional_assessment"]
