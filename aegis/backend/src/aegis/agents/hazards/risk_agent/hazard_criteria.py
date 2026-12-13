"""分灾种评价条件库（证据化定性研判的判据来源）。

【为什么要有这个文件】
  旧实现 `qualitative.py` 用 R1–R5 **固定加分 + 自拟阈值**（案例数×0.2、规模 +0.2、
  触发 +0.15…）算出一个分数再切 low/medium/high。那套权重与阈值没有任何专业出处，
  已按要求取消。取而代之的是**分灾种的形成条件清单**：逐条判断
  "该条件在当前区域是否得到证据支持"，用条件本身说话，不用加权分数。

【判据从哪来（每条都标注来源）】
  - 形成机理与因子体系：`hazard_data_registry.py` 的观测字段与机理描述，
    其规范依据是 DZ/T 0438—2023《地质灾害风险调查评价规范(1:50000)》（转引）；
  - 冰雪雪崩：沈丹祎等，2026《雪崩形成机制及危险性评价方法综述》，
    地球科学 51(4):1513-1528（坡度 30°~45°、海拔、坡向等为文献候选指标）；
  - 冰湖溃决：DZ/T 0438—2023 6.3.8.2（冰碛坝溃决机理）与 GLOF DB 字段
    （湖容/坝高/水位比/冰崩入湖/渗漏）。

【三态判据（关键：不把"没数据"当"没问题"）】
  - `supported`  ：有真实证据支持该条件存在；
  - `not_supported`：有真实数据且证据不支持该条件；
  - `unknown`    ：缺少可判定的真实数据 —— **不得**因此判为"低风险"。

【红线】
  1. 没有专业阈值的量，只记录原始值，不擅自判"是否危险"（标 `unknown` 并说明缺阈值依据）；
  2. 阈值只采用有出处的（如雪崩坡度带引自综述），并在 `criterion_basis` 写明；
  3. 本文件不产出风险等级，只产出"条件证据"；等级由 `qualitative.py` 按条件组合判定。
"""

from __future__ import annotations

from typing import Any

#: 判定状态三态。
SUPPORTED = "supported"
NOT_SUPPORTED = "not_supported"
UNKNOWN = "unknown"

#: 条件角色：decisive=决定性（决定可否给出等级）；supporting=支持性（增强/减弱证据强度）。
ROLE_DECISIVE = "decisive"
ROLE_SUPPORTING = "supporting"


def _condition(key: str, label: str, role: str, status: str, evidence: str, basis: str) -> dict:
    return {
        "key": key,
        "label": label,
        "role": role,
        "status": status,
        "evidence": evidence,
        "criterion_basis": basis,
    }


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _env_factor(environment: dict, key: str) -> float | None:
    """从当前环境探测结果里取某个真实因子值（无则 None）。"""
    factors = (environment or {}).get("factors") or {}
    return _num(factors.get(key))


def _historical_trigger(historical: dict, trigger: str) -> tuple[int, int]:
    """历史案例中某触发因素出现的次数 / 案例总数。"""
    profile = (historical or {}).get("trigger_profile") or {}
    total = int((historical or {}).get("case_count") or 0)
    return int(profile.get(trigger) or 0), total


def _has_historical(historical: dict) -> tuple[str, str]:
    total = int((historical or {}).get("case_count") or 0)
    if total <= 0:
        return UNKNOWN, "该区域历史目录无同类案例，无法用本地史实印证"
    span = (historical or {}).get("time_span") or {}
    return SUPPORTED, (
        f"该区域有 {total} 条同类历史案例"
        f"（{span.get('earliest_year')}–{span.get('latest_year')}）"
    )


# ============================================================
# 五类灾害各自的条件清单（互不复用同一套因子/判据）
# ============================================================


def _landslide_conditions(historical: dict, environment: dict, intent: dict) -> list[dict]:
    """滑坡：降雨入渗 + 高陡松散斜坡（DZ/T 0438—2023 6.4.1）。"""
    out: list[dict] = []
    rainfall = _env_factor(environment, "rainfall_mm_h")
    rain_hist, rain_total = _historical_trigger(historical, "rainfall")
    if rainfall is not None:
        out.append(_condition("rainfall_now", "当前降雨触发", ROLE_DECISIVE, SUPPORTED,
                              f"实测小时雨强 {rainfall:g} mm/h", "hazard_data_registry.rainfall_mm_h"))
    elif rain_total and rain_hist:
        # 历史降雨触发是真实证据：可作为"降雨是本区主控触发"的决定性依据，
        # 只是不能代表"当前正在下雨"——由 level_reason 说明当前时序未知。
        out.append(_condition("rainfall_trigger", "降雨为本区主控触发", ROLE_DECISIVE, SUPPORTED,
                              f"历史案例中 {rain_hist}/{rain_total} 条由降雨触发（历史证据，非当前降雨实况）",
                              "hazard_data_registry.trigger + 历史目录"))
    else:
        out.append(_condition("rainfall_now", "降雨触发条件", ROLE_DECISIVE, UNKNOWN,
                              "缺少当前降雨实测，历史目录亦无降雨触发记录", "hazard_data_registry.rainfall_mm_h"))

    slope = _env_factor(environment, "slope_angle_deg")
    out.append(_condition("steep_slope", "高陡斜坡地形", ROLE_SUPPORTING,
                          SUPPORTED if slope is not None else UNKNOWN,
                          f"坡度 {slope:g}°" if slope is not None else "缺少坡度实测，无法判定地形条件",
                          "DZ/T 0438—2023 6.4.1 地形因子"))

    moisture = _env_factor(environment, "soil_moisture_ratio")
    out.append(_condition("soil_moisture", "土壤含水率", ROLE_SUPPORTING,
                          SUPPORTED if moisture is not None else UNKNOWN,
                          f"体积含水率 {moisture:g}" if moisture is not None else "缺少土壤含水率观测",
                          "hazard_data_registry.soil_moisture_ratio"))

    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史滑坡", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    return out


def _rockfall_conditions(historical: dict, environment: dict, intent: dict) -> list[dict]:
    """崩塌危岩：高陡坡体危岩按滑移/倾倒/坠落失稳（DZ/T 0438—2023 表E.2）。"""
    out: list[dict] = []
    slope = _env_factor(environment, "slope_angle_deg")
    out.append(_condition("steep_slope", "高陡坡体", ROLE_DECISIVE,
                          SUPPORTED if slope is not None else UNKNOWN,
                          f"坡度 {slope:g}°" if slope is not None else "缺少坡度实测，无法判定坡体条件",
                          "DZ/T 0438—2023 表E.2"))
    crack = _env_factor(environment, "crack_width_mm")
    out.append(_condition("crack", "危岩裂隙", ROLE_SUPPORTING,
                          SUPPORTED if crack is not None else UNKNOWN,
                          f"裂缝开度 {crack:g} mm" if crack is not None else "缺少裂缝观测",
                          "hazard_data_registry.crack_width_mm"))
    freeze = _env_factor(environment, "freeze_thaw_cycles")
    out.append(_condition("freeze_thaw", "冻融/振动扰动", ROLE_SUPPORTING,
                          SUPPORTED if freeze is not None else UNKNOWN,
                          f"冻融循环 {freeze:g} 次" if freeze is not None else "缺少冻融/振动观测",
                          "hazard_data_registry.vibration_level"))
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史崩塌", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    return out


def _debris_flow_conditions(historical: dict, environment: dict, intent: dict) -> list[dict]:
    """泥石流：暴雨/冰雪融水/溃决/泉水四型，大比降沟道 + 丰富物源（DZ/T 0438—2023 表E.3）。"""
    out: list[dict] = []
    rainfall = _env_factor(environment, "rainfall_mm_h")
    rain_hist, rain_total = _historical_trigger(historical, "rainfall")
    if rainfall is not None:
        out.append(_condition("rainfall_now", "当前降雨触发", ROLE_DECISIVE,
                              SUPPORTED if rainfall > 0 else NOT_SUPPORTED,
                              f"实测小时雨强 {rainfall:g} mm/h", "hazard_data_registry.rainfall_mm_h"))
    elif rain_total and rain_hist:
        out.append(_condition("rainfall_trigger", "暴雨型触发", ROLE_DECISIVE, SUPPORTED,
                              f"历史案例中 {rain_hist}/{rain_total} 条由降雨触发（历史证据，非当前雨情）",
                              "DZ/T 0438—2023 表E.3 + 历史目录"))
    else:
        out.append(_condition("rainfall_now", "降雨触发条件", ROLE_DECISIVE, UNKNOWN,
                              "缺少当前降雨实测，历史亦无降雨触发记录", "hazard_data_registry.rainfall_mm_h"))

    gradient = _env_factor(environment, "channel_gradient")
    out.append(_condition("channel_gradient", "沟道纵比降", ROLE_SUPPORTING,
                          SUPPORTED if gradient is not None else UNKNOWN,
                          f"纵比降 {gradient:g}" if gradient is not None else "缺少沟道纵比降，无法判定地形",
                          "hazard_data_registry.channel_gradient"))
    catchment = _env_factor(environment, "catchment_area_km2")
    out.append(_condition("catchment", "汇水面积", ROLE_SUPPORTING,
                          SUPPORTED if catchment is not None else UNKNOWN,
                          f"汇水面积 {catchment:g} km²" if catchment is not None else "缺少汇水面积",
                          "hazard_data_registry.catchment_area_km2"))
    sediment = _env_factor(environment, "sediment_supply_index")
    out.append(_condition("sediment", "物源补给", ROLE_SUPPORTING,
                          SUPPORTED if sediment is not None else UNKNOWN,
                          f"物源补给指数 {sediment:g}" if sediment is not None else "缺少物源补给评估",
                          "hazard_data_registry.sediment_supply_index"))
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史泥石流", ROLE_SUPPORTING, status, evidence, "NASA GLC / PANGAEA"))
    return out


def _avalanche_conditions(historical: dict, environment: dict, intent: dict) -> list[dict]:
    """冰雪雪崩：坡度 30°~45°、雪线附近高海拔、北坡、新增降雪/快速升温（综述文献候选指标）。"""
    paper = "沈丹祎等，2026《雪崩形成机制及危险性评价方法综述》，地球科学 51(4):1513-1528"

    out: list[dict] = []
    slope = _env_factor(environment, "slope_angle_deg")
    if slope is None:
        out.append(_condition("slope_band", "陡坡带（30°~45°）", ROLE_DECISIVE, UNKNOWN,
                              "缺少坡度实测，无法判定是否落在文献候选陡坡带", paper))
    else:
        in_band = 30.0 <= slope <= 45.0
        out.append(_condition("slope_band", "陡坡带（30°~45°）", ROLE_DECISIVE,
                              SUPPORTED if in_band else NOT_SUPPORTED,
                              f"坡度 {slope:g}°，{'落在' if in_band else '不在'}文献候选带 30°~45°", paper))

    new_snow = _env_factor(environment, "new_snow_24h_cm")
    snow_depth = _env_factor(environment, "snow_depth_cm")
    if new_snow is not None:
        out.append(_condition("new_snow", "新增降雪加载", ROLE_DECISIVE, SUPPORTED,
                              f"24h 新雪 {new_snow:g} cm", f"{paper}（降雪强度为关键加载指标）"))
    elif snow_depth is not None:
        out.append(_condition("snow_depth", "积雪厚度", ROLE_SUPPORTING, SUPPORTED,
                              f"积雪厚度 {snow_depth:g} cm", paper))
    else:
        out.append(_condition("new_snow", "新增降雪加载", ROLE_DECISIVE, UNKNOWN,
                              "缺少新雪/积雪观测，无法判定加载条件", paper))

    temp = _env_factor(environment, "air_temp_c")
    out.append(_condition("temperature", "气温（升温/弱层）", ROLE_SUPPORTING,
                          SUPPORTED if temp is not None else UNKNOWN,
                          f"气温 {temp:g} ℃" if temp is not None else "缺少气温观测", paper))

    aspect = _env_factor(environment, "aspect")
    out.append(_condition("aspect", "坡向（文献候选北坡）", ROLE_SUPPORTING,
                          SUPPORTED if aspect is not None else UNKNOWN,
                          f"坡向 {aspect}" if aspect is not None else "缺少坡向数据", paper))
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史雪崩", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    return out


def _lake_outburst_conditions(historical: dict, environment: dict, intent: dict) -> list[dict]:
    """冰湖溃决：冰碛坝在冰崩涌浪/水位上涨/渗漏管涌下溃决（DZ/T 0438—2023 6.3.8.2）。"""
    out: list[dict] = []
    volume = _env_factor(environment, "lake_volume_m3")
    out.append(_condition("lake_volume", "冰湖库容", ROLE_SUPPORTING,
                          SUPPORTED if volume is not None else UNKNOWN,
                          f"库容 {volume:g} m³" if volume is not None else "缺少冰湖库容",
                          "GLOF DB / Zenodo 冰湖清单"))
    ratio = _env_factor(environment, "water_level_ratio")
    out.append(_condition("water_level", "水位/坝高比", ROLE_DECISIVE,
                          SUPPORTED if ratio is not None else UNKNOWN,
                          f"水位坝高比 {ratio:g}" if ratio is not None else "缺少水位与坝高，无法判定漫顶风险",
                          "DZ/T 0438—2023 6.3.8.2"))
    activity = _env_factor(environment, "glacier_activity")
    ice_in = _env_factor(environment, "ice_avalanche_into_lake")
    combo = activity if activity is not None else ice_in
    out.append(_condition("ice_dynamics", "冰川活跃/冰崩入湖", ROLE_SUPPORTING,
                          SUPPORTED if combo is not None else UNKNOWN,
                          f"冰川/冰崩标志 {combo}" if combo is not None else "缺少冰川活跃与冰崩入湖判定",
                          "DZ/T 0438—2023 6.3.8.2"))
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史溃决", ROLE_SUPPORTING, status, evidence, "GLOF DB V3.1"))
    return out


#: 灾种 → 条件构造函数（五类各一套，不共用）。
_CONDITION_BUILDERS = {
    "landslide": _landslide_conditions,
    "rockfall": _rockfall_conditions,
    "debris_flow": _debris_flow_conditions,
    "avalanche": _avalanche_conditions,
    "lake_outburst": _lake_outburst_conditions,
}

#: 各灾种形成机理（供报告说明）。
MECHANISM = {
    "landslide": "降雨入渗抬升孔隙水压力、软化结构面，高陡松散斜坡失稳滑动（DZ/T 0438—2023 6.4.1，转引）",
    "rockfall": "高陡坡体危岩按滑移/倾倒/坠落三种破坏方式失稳（DZ/T 0438—2023 表E.2）",
    "debris_flow": "暴雨/冰雪融水/溃决/泉水四型，大比降沟道 + 丰富松散物源为先天前提（DZ/T 0438—2023 表E.3）",
    "avalanche": "积雪在陡坡（文献候选 30°~45°）加载/升温/弱层下失稳，沿坡面或沟槽高速下滑（综述文献）",
    "lake_outburst": "冰碛坝在冰崩涌浪、水位上涨、渗漏管涌等作用下溃决（DZ/T 0438—2023 6.3.8.2）",
}


def build_conditions(hazard_type: str, historical: dict, environment: dict, intent: dict) -> list[dict]:
    """按灾种构造条件清单；未知灾种返回空（由调用方处理）。"""
    builder = _CONDITION_BUILDERS.get(hazard_type)
    return builder(historical or {}, environment or {}, intent or {}) if builder else []


__all__ = [
    "NOT_SUPPORTED",
    "ROLE_DECISIVE",
    "ROLE_SUPPORTING",
    "SUPPORTED",
    "UNKNOWN",
    "MECHANISM",
    "build_conditions",
]
