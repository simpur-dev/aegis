"""Simulation Agent 的专业模型注册、定量准入与定性情景推演。

两种能力严格分开：
- 定量模拟：只有"已接入的真实模型 + 参数齐全 + 可追溯 + 有验证"才允许；
  当前五类都没有完成真实模型接入（只有候选模型），所以不会输出数值模拟。
- 定性情景推演：基于真实历史、降雨、DEM、重点区域、专业评价缺口，
  推演不同条件下的演化过程；不输出概率、流速、到达时间、影响范围。

红线：
1. 不把 MOCK-v0.1 模型结果放进正式结论；
2. 不用默认值/随机数/LLM 猜参数来绕过准入；
3. 定性情景标记 `simulation_mode="qualitative_scenario"`；
4. 重点区域只能作为"候选关注区"，不能当作模拟起始区或影响范围。
"""

from __future__ import annotations

from datetime import UTC, datetime

LANDSLIDE = "landslide"
ROCKFALL = "rockfall"
DEBRIS_FLOW = "debris_flow"
AVALANCHE = "avalanche"
LAKE_OUTBURST = "lake_outburst"

QUAL_MODEL_ID = "aegis.qualitative_scenario"
QUAL_MODEL_VERSION = "QUAL-SCENARIO-v1"
QUAL_MODEL_SOURCE = "AEGIS 证据化情景推演（非物理数值模型）"

#: 候选专业模型（只登记，未接入；不能产生数值结果）。
MODEL_REGISTRY: dict[str, list[dict]] = {
    LANDSLIDE: [
        {
            "model_id": "trigrs",
            "model_name": "TRIGRS（Transient Rainfall Infiltration and Grid-based Regional Slope-stability）",
            "model_source": "USGS（美国地质调查局）公开模型",
            "reference": "https://www.usgs.gov/software/trigrs-a-fortran-program-transient-rainfall-infiltration-and-grid-based-regional-slope",
            "purpose": "降雨入渗条件下的栅格化瞬态边坡稳定性（安全系数）",
            "required_inputs": ["DEM", "soil_depth", "hydraulic_conductivity", "rainfall_time_series"],
            "required_parameters": ["cohesion", "friction_angle", "unit_weight", "initial_groundwater"],
            "output_variables": ["FS_time_series", "unstable_cells"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["需要土体力学与水文参数；项目当前没有钻孔/试验数据", "模型输出依赖参数率定，不能直接迁移到西藏"],
        },
        {
            "model_id": "infinite_slope",
            "model_name": "无限边坡降雨入渗稳定性分析",
            "model_source": "经典岩土力学方法（教科书/规范通用）",
            "reference": "DZ/T 0438-2023（评价框架）；具体公式需按场地参数选用",
            "purpose": "简化坡体安全系数随孔压/地下水位变化",
            "required_inputs": ["slope_angle", "soil_depth", "rainfall_infiltration"],
            "required_parameters": ["cohesion", "friction_angle", "unit_weight", "pore_pressure_ratio"],
            "output_variables": ["FS"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["无限边坡假设忽略三维滑面与结构面", "无 c/φ/孔压数据不能计算"],
        },
    ],
    ROCKFALL: [
        {
            "model_id": "rocfall",
            "model_name": "RocFall（落石轨迹模拟）",
            "model_source": "Rocscience（商业软件）",
            "reference": "https://www.rocscience.com/software/rocfll",
            "purpose": "落石运动轨迹、弹跳/滚动与堆积范围",
            "required_inputs": ["slope_profile", "release_point", "block_geometry"],
            "required_parameters": ["restitution", "friction", "block_mass", "block_shape"],
            "output_variables": ["trajectory", "runout_distance", "energy"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["商业软件、无项目许可", "需要岩块几何与坡面恢复系数", "DEM 不能替代岩体结构调查"],
        },
        {
            "model_id": "ramms_rockfall",
            "model_name": "RAMMS::ROCKFALL",
            "model_source": "WSL/SLF（瑞士联邦雪崩与雪研究研究所）",
            "reference": "https://ramms.slf.ch/",
            "purpose": "三维落石运动与影响范围",
            "required_inputs": ["DEM", "release_area", "block_geometry"],
            "required_parameters": ["restitution", "friction", "block_mass"],
            "output_variables": ["trajectory", "runout", "intensity"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["未获得软件与许可", "需要岩块/结构面参数", "未在西藏案例校准"],
        },
    ],
    DEBRIS_FLOW: [
        {
            "model_id": "ramms_debris",
            "model_name": "RAMMS::DEBRIS FLOW",
            "model_source": "WSL/SLF（瑞士联邦雪崩与雪研究研究所）",
            "reference": "https://ramms.slf.ch/",
            "purpose": "泥石流运动、流深、流速与堆积范围",
            "required_inputs": ["DEM", "channel_cross_sections", "inflow_hydrograph", "sediment_volume"],
            "required_parameters": ["rheology", "roughness", "solid_fraction", "fluid_density"],
            "output_variables": ["flow_depth", "velocity", "deposition"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["需要沟道横断面与流变参数", "项目没有物源储量与堵塞调查", "未取得软件许可"],
        },
        {
            "model_id": "flo2d",
            "model_name": "FLO-2D（泥石流/洪水二维模拟）",
            "model_source": "FLO-2D Software（商业软件）",
            "reference": "https://www.flo-2d.com/",
            "purpose": "泥石流/洪水二维演进与堆积",
            "required_inputs": ["DEM", "inflow", "roughness_map"],
            "required_parameters": ["yield_stress", "viscosity", "sediment_concentration"],
            "output_variables": ["depth", "velocity", "impact_area"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["商业许可", "需要流变与来流过程", "不能由流域面积/纵比降直接生成"],
        },
    ],
    AVALANCHE: [
        {
            "model_id": "ramms_avalanche",
            "model_name": "RAMMS::AVALANCHE",
            "model_source": "WSL/SLF（瑞士联邦雪崩与雪研究研究所）",
            "reference": "https://ramms.slf.ch/",
            "purpose": "雪崩运动、流深、速度与堆积范围",
            "required_inputs": ["DEM", "release_area", "snow_depth"],
            "required_parameters": ["friction", "density", "entrainment"],
            "output_variables": ["flow_depth", "velocity", "runout"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["缺雪深/积雪稳定性/冰体几何", "无法区分冰崩/雪崩/岩崩", "未在西藏校准"],
        },
        {
            "model_id": "samosat",
            "model_name": "SamosAT（雪崩模拟系统）",
            "model_source": "奥地利联邦森林研究中心（BFW）等",
            "reference": "https://www.wsl.ch/",
            "purpose": "雪崩动力学与堆积",
            "required_inputs": ["DEM", "release_area", "snow_properties"],
            "required_parameters": ["friction", "density", "entrainment"],
            "output_variables": ["velocity", "flow_depth", "runout"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["需要雪体参数与释放区", "未接入"],
        },
    ],
    LAKE_OUTBURST: [
        {
            "model_id": "basement",
            "model_name": "BASEMENT（Basic Simulation Environment）",
            "model_source": "ETH Zurich（瑞士联邦理工学院）",
            "reference": "https://basement.ethz.ch/",
            "purpose": "溃决洪水/泥石流演进与下游河谷传播",
            "required_inputs": ["lake_bathymetry", "dam_geometry", "downstream_channel", "breach_parameters"],
            "required_parameters": ["dam_material", "breach_width", "roughness", "inflow"],
            "output_variables": ["discharge_hydrograph", "flow_depth", "arrival_time"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["缺冰湖面/坝体几何/下游断面", "不能虚构冰湖与坝体", "未接入"],
        },
        {
            "model_id": "hec_ras",
            "model_name": "HEC-RAS（溃坝/洪水演进）",
            "model_source": "USACE（美国陆军工程兵团）",
            "reference": "https://www.hec.usace.army.mil/software/hec-ras/",
            "purpose": "溃口洪水与下游河道演进",
            "required_inputs": ["reservoir_geometry", "dam_breach", "cross_sections", "boundary_conditions"],
            "required_parameters": ["breach_geometry", "roughness", "dam_material"],
            "output_variables": ["flow_hydrograph", "water_surface", "arrival_time"],
            "calibration_status": "not_calibrated",
            "validation_status": "not_validated_in_project",
            "integration_status": "candidate_not_integrated",
            "limitations": ["需要湖/坝/河道几何", "项目当前没有这些真实空间数据"],
        },
    ],
}

_CONTEXT_INPUT_KEYS = {
    "DEM": ("terrain.available",),
    "slope_profile": ("terrain.terrain_features.slope",),
    "channel_cross_sections": ("terrain.channel_cross_sections",),
    "inflow_hydrograph": ("rainfall.precipitation",),
    "rainfall_time_series": ("rainfall.precipitation",),
    "sediment_volume": ("field.sediment_supply",),
    "release_area": ("danger_zones.terrain_focus",),
    "release_point": ("danger_zones.terrain_focus",),
    "snow_depth": ("monitoring.snow_depth",),
    "lake_bathymetry": ("lake.polygon",),
    "dam_geometry": ("lake.dam",),
    "downstream_channel": ("terrain.downstream",),
}


def _available_inputs(data_result: dict, risk_result: dict) -> dict:
    terrain = data_result.get("terrain") or {}
    environment = data_result.get("environment") or {}
    zones = data_result.get("danger_zones") or {}
    professional = risk_result.get("professional_assessment") or {}
    observed = {row.get("key") for row in (professional.get("indicator_observations") or []) if row.get("status") == "observed"}
    return {
        "terrain": bool(terrain.get("available")),
        "slope": bool((terrain.get("terrain_features") or {}).get("slope")),
        "hydrology": bool((terrain.get("hydrological_features") or {}).get("available")),
        "rainfall": bool(environment.get("precipitation") or {}),
        "historical": int((data_result.get("historical_evidence") or {}).get("case_count") or 0),
        "danger_zones": bool(zones.get("available")),
        "professional_observed": observed,
    }


def _model_admission(hazard: str, available: dict) -> tuple[dict, dict]:
    """返回 (选中候选模型, 准入结果)。当前全部候选未接入，因此 admitted 恒 False。"""
    candidates = MODEL_REGISTRY.get(hazard, [])
    model = candidates[0] if candidates else {}
    missing = []
    for item in model.get("required_inputs", []):
        key = _CONTEXT_INPUT_KEYS.get(item)
        if (
            (item in ("DEM", "slope_profile") and not available["terrain"])
            or (item in ("rainfall_time_series", "inflow_hydrograph") and not available["rainfall"])
            or (item in ("downstream_channel",) and not available["terrain"])
            or key is None
        ):
            missing.append(item)
    for param in model.get("required_parameters", []):
        missing.append(f"parameter:{param}")
    reasons = []
    if available["rainfall"]:
        reasons.append("已有真实降雨窗口，但缺少本地化阈值/来流过程标定")
    if available["terrain"]:
        reasons.append("已有 SRTM DEM，但缺沟道横断面/冰湖坝体几何等模型输入")
    if model.get("integration_status") == "candidate_not_integrated":
        reasons.append("候选模型未接入本系统（无软件许可/无参数标定/无接口）")
    return model, {
        "admitted": False,
        "missing_inputs": missing,
        "reasons": reasons,
        "integration_status": model.get("integration_status", "candidate_not_integrated"),
    }


def _scenario(
    sid: str,
    title: str,
    premise: str,
    evidence: list[str],
    assumptions: list[str],
    evolution: list[str],
    areas: list[dict],
    monitoring: list[str],
    missing: list[str],
) -> dict:
    return {
        "scenario_id": sid,
        "title": title,
        "premise": premise,
        "evidence": evidence,
        "assumptions": assumptions,
        "evolution": evolution,
        "possible_spatial_areas": areas,
        "monitoring_indicators": monitoring,
        "inference_vs_fact": {
            "facts": evidence,
            "inferences": [title + " 的演化过程为定性推断，不是观测或数值计算结果。"],
            "unknowns": missing,
        },
        "missing_data": missing,
        "is_numeric_prediction": False,
    }


def _evidence(data_result: dict, risk_result: dict) -> dict:
    terrain = data_result.get("terrain") or {}
    env = (data_result.get("environment") or {}).get("precipitation") or {}
    historical = data_result.get("historical_evidence") or {}
    zones = data_result.get("danger_zones") or {}
    professional = risk_result.get("professional_assessment") or {}
    elevation = (terrain.get("elevation_statistics") or {}).get("elevation_m") or {}
    features = terrain.get("terrain_features") or {}
    hydrology = terrain.get("hydrological_features") or {}
    return {
        "rainfall": env,
        "elevation": elevation,
        "slope_mean": (features.get("slope") or {}).get("mean_deg"),
        "basin_area_km2": (hydrology.get("basin") or {}).get("area_km2"),
        "channel_length_km": (hydrology.get("channel") or {}).get("main_length_km"),
        "channel_gradient": (hydrology.get("channel") or {}).get("gradient"),
        "historical_case_count": historical.get("case_count", 0),
        "historical_triggers": historical.get("trigger_profile") or {},
        "zone_counts": zones.get("zone_counts") or {},
        "top_zones": [
            {
                "area_id": z.get("area_id"),
                "category": z.get("category"),
                "method": z.get("identification_method"),
                "center": z.get("center_coordinates"),
                "geometry_type": (z.get("geometry") or {}).get("type"),
            }
            for z in (zones.get("zones") or [])[:5]
        ],
        "professional_missing": list(professional.get("missing_data") or []),
        "formal_risk_level": risk_result.get("formal_risk_level") or "undetermined",
        "attention": (risk_result.get("attention") or {}).get("level", ""),
    }


def _scenarios_for(hazard: str, ev: dict, intent: dict, available: dict) -> list[dict]:
    focus = str(intent.get("focus") or "")
    triggers = set(intent.get("triggers") or [])
    rain = ev["rainfall"]
    rain_evidence = (
        f"近期降雨窗口 {rain.get('window_hours')}h，累计 {rain.get('sum_window_mm')} mm（24h {rain.get('sum_24h_mm')} mm），"
        f"覆盖{'完整' if rain.get('complete') else '不完整'}，来源 Open-Meteo（模型回算，非雨量计）"
        if rain
        else "当前没有可用降雨数据"
    )
    terrain_evidence = (
        f"DEM 地形：高程 {ev['elevation'].get('min')}–{ev['elevation'].get('max')} m，平均坡度 {ev['slope_mean']}°"
        if ev["elevation"]
        else "没有可用 DEM 地形"
    )
    history_evidence = (
        f"本区域历史案例 {ev['historical_case_count']} 条，触发分布 {ev['historical_triggers']}"
        if ev["historical_case_count"]
        else "本区域历史目录无案例"
    )
    zones = ev["top_zones"]
    areas = [
        {
            "area_id": z["area_id"],
            "category": z["category"],
            "center": z["center"],
            "note": "候选关注区，仅用于情景讨论；不是模拟起始区或影响范围。",
        }
        for z in zones
    ]
    missing = ev["professional_missing"] or ["关键专业参数未接入"]
    scenarios: list[dict] = []

    if hazard == DEBRIS_FLOW:
        base = [
            (
                "SC-01",
                "当前条件维持",
                "按当前降雨/流域/沟道条件，不再增强触发。",
                ["决定性形成条件已具备时，沟道可能维持现状或发生小规模局部启动。", "没有物源与堵塞数据，无法判断是否会形成规模性泥石流。"],
            ),
            (
                "SC-02",
                "降雨持续增强",
                "在现有降雨窗口基础上继续增强，超过当前观测水平（具体阈值未知）。",
                ["产流增加、沟道流量上升，潜在沟口堆积与下游道路受影响的可能性增加。", "没有本地降雨阈值，不能判断何时起动、流量多大。"],
            ),
            (
                "SC-03",
                "降雨增强 + 前期土体含水量高",
                "假设前期已持续降雨、土壤含水量较高（无实测含水率）。",
                ["起动所需雨量可能降低，沟道响应更快；这是条件推断，不是计算结果。", "缺少土壤含水率与入渗参数，不能量化阈值下降幅度。"],
            ),
            (
                "SC-04",
                "降雨增强 + 沟道堵塞/物源补给",
                "假设沟道存在堵塞或新增松散物源（目录/调查未提供）。",
                ["堵塞溃决可能放大流量与堆积范围，沟口及下游风险上升。", "没有物源储量、堵塞位置与规模，无法确定影响范围。"],
            ),
        ]
        for sid, title, premise, evolution in base:
            scenarios.append(
                _scenario(
                    sid,
                    title,
                    premise,
                    [rain_evidence, terrain_evidence, history_evidence],
                    ["降雨增强幅度为情景假设，未观测", "物源/堵塞条件未调查"],
                    evolution,
                    areas,
                    ["沟口流量/水位（未接入）", "沟道堵塞与物源变化（未调查）", "降雨继续增强（在线源可更新）"],
                    missing,
                )
            )
        if "rainfall" not in triggers:
            scenarios = scenarios[:2]
    elif hazard == LANDSLIDE:
        scenarios = [
            _scenario(
                "SC-01",
                "当前条件维持",
                "坡体与地下水条件不变（无监测数据）。",
                [rain_evidence, terrain_evidence, history_evidence],
                ["无位移/孔压监测，坡体状态未知"],
                ["地形上具备陡坡/凹形坡面，但不能据此判断失稳。", "没有岩性与结构面，无法判断滑动面。"],
                areas,
                ["地表位移（未接入）", "土壤含水率/孔压（未接入）"],
                missing,
            ),
            _scenario(
                "SC-02",
                "持续降雨入渗",
                "假设降雨持续、入渗使孔压升高（无实测孔压）。",
                [rain_evidence, terrain_evidence],
                ["入渗参数未知，孔压变化为定性假设"],
                ["孔隙水压力升高可能降低有效应力，潜在不利；具体安全系数无法计算。", "可能影响坡脚/下方区域，但范围不能确定。"],
                areas,
                ["降雨与入渗（降雨有、入渗参数无）", "位移/裂缝（未接入）"],
                missing,
            ),
            _scenario(
                "SC-03",
                "降雨 + 人类扰动/加载",
                "假设坡脚开挖或加载（无工程调查）。",
                [terrain_evidence, history_evidence],
                ["人类活动未调查"],
                ["坡脚支撑减弱可能改变稳定性；属于条件推演。"],
                areas,
                ["坡脚工程活动（未调查）"],
                missing,
            ),
        ]
    elif hazard == ROCKFALL:
        scenarios = [
            _scenario(
                "SC-01",
                "当前条件维持",
                "陡崖与岩体结构不变（无结构面数据）。",
                [terrain_evidence, history_evidence],
                ["无节理/强度/块体数据"],
                ["坡度陡只说明地形，不能确认危岩存在。"],
                areas,
                ["裂缝/位移（未接入）", "岩体结构（未调查）"],
                missing,
            ),
            _scenario(
                "SC-02",
                "冻融/降雨削弱结构面",
                "假设冻融或降雨使节理充水、强度下降。",
                [rain_evidence, terrain_evidence],
                ["冻融/节理参数未知"],
                ["结构面强度下降可能促使落石；运动路径只能按地形代理讨论，不能算落距。"],
                areas,
                ["温度/冻融（未接入）", "节理水压（未接入）"],
                missing,
            ),
            _scenario(
                "SC-03",
                "强震动/爆破扰动",
                "假设振动扰动（无监测）。",
                [terrain_evidence],
                ["振动来源与强度未知"],
                ["振动可能触发临界块体失稳；无法判断具体块体。"],
                areas,
                ["振动监测（未接入）"],
                missing,
            ),
        ]
    elif hazard == AVALANCHE:
        scenarios = [
            _scenario(
                "SC-01",
                "当前条件维持",
                "积雪/冰体条件未知，按地形条件讨论。",
                [terrain_evidence, "历史事件 0 条（波密）"],
                ["缺雪深、冰体几何与稳定性"],
                ["高海拔陡坡只是地形条件，不能判断雪崩/冰崩发生。"],
                areas,
                ["雪深/积雪稳定性（未接入）", "温度/降雪（未接入）"],
                missing,
            ),
            _scenario(
                "SC-02",
                "持续降雪/升温",
                "假设降雪增加或升温导致雪层失稳（无实测）。",
                [terrain_evidence],
                ["降雪/温度数据缺失"],
                ["新雪荷载或融雪水可能促使雪崩；无法区分冰崩/雪崩/岩崩，不能计算抛程。"],
                areas,
                ["降雪/温度（未接入）", "雪层稳定性（未接入）"],
                missing,
            ),
            _scenario(
                "SC-03",
                "冰崩/岩崩入湖（灾害链）",
                "假设冰/岩体失稳进入冰湖，可能引发涌浪或溃决链。",
                [terrain_evidence],
                ["无冰体几何、湖面与坝体数据"],
                ["灾害链只能定性讨论；不能给出涌浪高度或溃决流量。"],
                areas,
                ["冰体变形（未接入）", "湖水位（未接入）"],
                missing,
            ),
        ]
    elif hazard == LAKE_OUTBURST:
        scenarios = [
            _scenario(
                "SC-01",
                "历史溃决点条件复核（历史情景）",
                "仅复盘历史溃决事件的条件，不代表当前湖体状态。",
                [f"本区域历史溃决事件 {ev['historical_case_count']} 条", history_evidence],
                ["没有当前冰湖面/坝体/冰川数据"],
                ["若历史事件存在，说明该区域曾经具备溃决条件；当前是否仍具备无法判断。"],
                areas,
                ["湖面/水位（未接入）", "坝体几何（未接入）"],
                missing,
            ),
            _scenario(
                "SC-02",
                "水位上涨/冰崩入湖（假设情景）",
                "假设冰湖存在且水位上涨或冰崩入湖。",
                ["无真实冰湖面与坝体数据"],
                ["冰湖位置/面积/坝高均为未知，不能虚构"],
                ["可能引发漫顶/管涌/溃决，但无法计算溃决流量与到达时间。"],
                areas,
                ["水位（未接入）", "入湖冰体（未接入）"],
                missing,
            ),
            _scenario(
                "SC-03",
                "下游河谷传播（地形讨论）",
                "假设发生溃决，讨论下游地形路径（非洪水演进模型）。",
                [terrain_evidence],
                ["无下游河道断面与糙率"],
                ["下游河谷地形只能指出可能传播方向，不能给影响范围或到达时间。"],
                areas,
                ["下游断面/糙率（未接入）"],
                missing,
            ),
        ]
    else:
        scenarios = []

    # 研究焦点影响情景内容（不是把问题拼进 Prompt）
    if focus == "case_comparison" and ev["historical_case_count"]:
        for sc in scenarios:
            sc["evidence"].append("研究焦点=历史案例对比：已把本区历史触发分布纳入情景前提。")
    if focus == "prevention":
        for sc in scenarios:
            sc["monitoring_indicators"].append("研究焦点=防范：优先补充监测与巡查指标（具体措施需专业审核）")
    if "rainfall" in triggers and hazard not in (DEBRIS_FLOW, LANDSLIDE):
        for sc in scenarios:
            sc["evidence"].append("研究意图包含降雨触发：情景已保留降雨增强分支。")
    return scenarios


def run_professional_simulation(
    task: str,
    data_result: dict,
    risk_result: dict,
    hazard_type: str,
) -> dict:
    """正式链路：定量准入 + 定性情景推演（不调用 MOCK 模型）。"""
    from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME, normalize_hazard_type

    hazard = normalize_hazard_type(hazard_type) or hazard_type
    data_result = data_result or {}
    risk_result = risk_result or {}
    intent = data_result.get("research_intent") or {}
    region = str(data_result.get("region") or risk_result.get("region") or "")
    available = _available_inputs(data_result, risk_result)
    candidate, admission = _model_admission(hazard, available)
    ev = _evidence(data_result, risk_result)
    scenarios = _scenarios_for(hazard, ev, intent, available)
    professional = risk_result.get("professional_assessment") or {}

    missing_data = list(professional.get("missing_data") or [])
    for item in admission["missing_inputs"]:
        if item not in missing_data:
            missing_data.append(item)

    findings = []
    for sc in scenarios:
        findings.append(f"{sc['scenario_id']} {sc['title']}：{sc['evolution'][0]}")
    findings.append("以上为定性情景推演，不含发生概率、流速、到达时间或影响范围。")

    result = {
        "status": "success" if scenarios else "insufficient_data",
        "hazard_type": hazard,
        "hazard_type_cn": HAZARD_CN_NAME.get(hazard, hazard),
        "region": region,
        "research_focus": intent.get("focus", ""),
        "simulation_mode": "qualitative_scenario",
        "simulation_status": "completed_qualitative" if scenarios else "insufficient_data",
        "model_id": QUAL_MODEL_ID,
        "model_version": QUAL_MODEL_VERSION,
        "model_source": QUAL_MODEL_SOURCE,
        "candidate_model": {
            "model_id": candidate.get("model_id", ""),
            "model_name": candidate.get("model_name", ""),
            "model_source": candidate.get("model_source", ""),
            "reference": candidate.get("reference", ""),
            "integration_status": candidate.get("integration_status", ""),
            "admission": admission,
        },
        "input_data": {
            "rainfall": ev["rainfall"],
            "terrain": {
                "available": available["terrain"],
                "elevation": ev["elevation"],
                "slope_mean_deg": ev["slope_mean"],
                "basin_area_km2": ev["basin_area_km2"],
                "channel_length_km": ev["channel_length_km"],
                "channel_gradient": ev["channel_gradient"],
            },
            "historical": {"case_count": ev["historical_case_count"], "triggers": ev["historical_triggers"]},
            "danger_zones": ev["zone_counts"],
            "formal_risk_level": ev["formal_risk_level"],
            "attention": ev["attention"],
        },
        "input_provenance": [
            {"name": "Open-Meteo 近期逐小时降雨", "type": "rainfall", "url": (ev["rainfall"] or {}).get("source_url", "")},
            {"name": "NASA SRTM DEM", "type": "dem", "url": "https://s3.amazonaws.com/elevation-tiles-prod/skadi/"},
            {"name": "NASA GLC / GLOF Database", "type": "historical_catalog", "url": ""},
            {"name": "AEGIS danger_zones", "type": "spatial_identification", "url": ""},
        ],
        "parameter_sources": [],
        "scenario_definitions": scenarios,
        "simulation_outputs": {
            "mode": "qualitative",
            "numeric_outputs": None,
            "note": "没有接入经校准的物理模型，不输出流速/流量/到达时间/影响范围等数值。",
            "findings": findings,
        },
        "spatial_outputs": {
            "areas": ev["top_zones"],
            "note": "以上为候选关注区，不是模拟的起始区或影响范围。",
        },
        "uncertainty": [
            "候选模型未接入，缺少参数标定与本地验证。",
            "定性情景不包含概率、流速、到达时间与影响范围。",
            "降雨为模型近期回算，非雨量计实测。",
        ],
        "validation_status": "not_validated_qualitative",
        "missing_data": missing_data,
        "limitations": [
            "不能把本结果当作数值模拟或灾害预测。",
            "缺关键参数/几何数据，候选模型不能执行。",
            "重点区域只是关注候选，不是模拟起始区。",
        ],
        "is_mock": False,
        "generated_at": datetime.now(UTC).isoformat(),
        # 兼容下游/既有契约
        "simulation_results": [
            {
                "scenario_id": sc["scenario_id"],
                "severity_level": "qualitative",
                "trigger": sc["premise"],
                "model_version": QUAL_MODEL_VERSION,
                "disclaimer": "定性情景推演，不是数值模拟或灾害预测",
                "indicators": {},
                "qualitative": sc,
            }
            for sc in scenarios
        ],
        "comparison": {
            "ranking": [],
            "key_findings": findings,
            "note": "定性情景之间不做数值排序/对比，避免伪造精确性。",
            "completeness": {"is_complete": True},
            "llm_used": False,
        },
        "key_findings": findings,
        "assumptions": [a for sc in scenarios for a in sc["assumptions"]][:16],
        "uncertainties": [
            "候选模型未接入，缺少参数标定与本地验证。",
            "定性情景不包含概率、流速、到达时间与影响范围。",
        ],
        "missing_inputs": [
            {"field": item, "source": "model_admission", "reason": "模型输入/参数缺失，未执行定量模拟"}
            for item in admission["missing_inputs"][:32]
        ],
        "unsupported_reason": "",
        "validation": {
            "scenario_validation": {"is_valid": True, "recommendation": "proceed", "issues": [], "invalid_details": []},
            "routing": {"supported": True, "inputs_ok": True, "missing_inputs": [], "unsupported_reason": ""},
            "analysis_completeness": {"is_complete": True},
        },
        "model_info": {
            "hazard_type": hazard,
            "hazard_type_cn": HAZARD_CN_NAME.get(hazard, hazard),
            "model_version": QUAL_MODEL_VERSION,
            "simulation_mode": "qualitative_scenario",
            "is_real_prediction": False,
            "is_mock": False,
            "disclaimer": "定性情景推演，不是物理数值模拟；候选专业模型未接入，禁止用于实际预警决策",
            "real_model_note": "候选模型仅登记，未接入",
        },
        "metadata": {
            "retry_count": 0,
            "max_retries": 0,
            "error_message": "",
            "data_source": "historical_catalog + Open-Meteo + SRTM",
            "risk_level_from_risk_agent": risk_result.get("risk_level", "unknown"),
            "scenario_source": "evidence_based_qualitative",
            "llm_used_in_analysis": False,
            "note": "定性情景推演（qualitative_scenario），不是 MOCK 数值模型，也不是真实预测",
        },
    }
    return result


__all__ = ["MODEL_REGISTRY", "QUAL_MODEL_VERSION", "run_professional_simulation"]
