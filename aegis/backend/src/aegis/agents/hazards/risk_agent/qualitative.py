"""定性研判（证据化，非加权打分）。

【本次改造：取消旧 R1–R5 固定加分】
  旧实现用 `案例数×0.20 + 规模 0.20 + 触发 0.15 + 降雨 0.25 …` 累加得分，再按
  自拟阈值（0.30/0.55）切 low/medium/high。这些权重与阈值都没有专业出处，已删除。

【新口径】
  1. 条件判据来自 `hazard_criteria.py`（分灾种、逐条带专业依据）；
  2. 每条条件只有三态：supported / not_supported / unknown，**不折算成分数**；
  3. 等级由条件**组合逻辑**给出，规则可逐条复述：
       - 所有决定性条件 unknown            → `undetermined`（证据不足，不判 low！）
       - 有决定性条件 not_supported        → `low`（前提条件被证据否定）
       - 决定性条件全部 supported 且历史有印证 → `medium`（具备形成条件，历史发生过）
       - 决定性 supported + 支持性多数 supported → `high` 之外不自动升级
         （没有定量模型与专业阈值，最多给 medium —— 不越过证据能支撑的边界）
  4. 证据充分度用**分级**（sufficient/partial/insufficient）+ 依据说明，不给百分比假概率；
  5. 区分"危险性(hazard)"与"综合风险(risk)"：没有承灾体/暴露/脆弱性数据时，
     只输出危险性，`scope="hazard_only"`，不伪装成综合风险评价。

【红线】
  - 缺数据只降证据充分度、不伪造风险方向；unknown 绝不落成 low。
  - 每条结论带 `basis` 与 `evidence_refs` 可回查。
"""

from __future__ import annotations

from typing import Any

from aegis.agents.hazards.risk_agent.hazard_criteria import (
    MECHANISM,
    NOT_SUPPORTED,
    ROLE_DECISIVE,
    SUPPORTED,
    UNKNOWN,
    build_conditions,
)

#: 证据充分度分级（替代旧的虚假置信度百分比）。
SUFFICIENT = "sufficient"
PARTIAL = "partial"
INSUFFICIENT = "insufficient"


def _cn(hazard_type: str) -> str:
    from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME

    return HAZARD_CN_NAME.get(hazard_type, hazard_type)


def _evidence_sufficiency(conditions: list[dict]) -> tuple[str, str]:
    """由条件的三态分布给出证据充分度（分级，非概率）。"""
    total = len(conditions)
    known = [c for c in conditions if c["status"] != UNKNOWN]
    decisive = [c for c in conditions if c["role"] == ROLE_DECISIVE]
    decisive_known = [c for c in decisive if c["status"] != UNKNOWN]
    if total == 0:
        return INSUFFICIENT, "没有可用的评价条件"
    if decisive and not decisive_known:
        return INSUFFICIENT, f"决定性条件均无法判定（{len(decisive)} 项：缺数据或缺可核验判据），无法研判"
    if len(known) == 0:
        return INSUFFICIENT, "所有评价条件均无法判定（缺数据或缺可核验判据）"
    if decisive_known and len(decisive_known) == len(decisive) and len(known) >= total - 1:
        return SUFFICIENT, f"{len(known)}/{total} 项条件有真实数据支撑"
    return PARTIAL, f"{len(known)}/{total} 项条件有真实数据支撑，关键条件仍有缺失"


def _decide_level(conditions: list[dict], historical: dict) -> tuple[str, str]:
    """按条件组合给出定性等级（无加权、无自拟分数阈值）。"""
    decisive = [c for c in conditions if c["role"] == ROLE_DECISIVE]
    decisive_known = [c for c in decisive if c["status"] != UNKNOWN]
    decisive_supported = [c for c in decisive if c["status"] == SUPPORTED]
    decisive_negated = [c for c in decisive if c["status"] == NOT_SUPPORTED]
    supporting = [c for c in conditions if c["role"] != ROLE_DECISIVE]
    supporting_supported = [c for c in supporting if c["status"] == SUPPORTED]

    # 1) 决定性条件全部缺数据 → 无法判定（绝不落成 low）
    if decisive and not decisive_known:
        return "undetermined", "决定性形成条件均缺少真实数据，无法判定危险性等级（不以低风险代替未知）"

    # 2) 决定性条件被证据否定 → 但只有在**其余决定性条件都已知**时才判低；
    #    若还有决定性条件缺数据，仍不能断言"低"（否定一条 ≠ 排除全部）。
    if decisive_negated:
        labels = "、".join(c["label"] for c in decisive_negated)
        if len(decisive_known) == len(decisive):
            return "low", f"决定性条件被现有证据否定：{labels}"
        unresolved = "、".join(c["label"] for c in decisive if c["status"] == UNKNOWN)
        return "undetermined", (
            f"部分决定性条件被否定（{labels}），但仍有决定性条件缺数据（{unresolved}），无法判定"
        )

    # 3) 决定性条件全部得到支持
    if decisive and len(decisive_supported) == len(decisive):
        case_count = int((historical or {}).get("case_count") or 0)
        labels = "、".join(c["label"] for c in decisive_supported)
        supporting_enough = len(supporting_supported) >= max(1, len(supporting) // 2)
        if case_count > 0 and supporting_enough:
            return "medium", (
                f"决定性条件全部具备（{labels}），且本区有 {case_count} 条历史案例印证、"
                "多数支持性条件成立：判断为具备形成条件的中等危险性"
            )
        if case_count > 0:
            missing_support = "、".join(c["label"] for c in supporting if c["status"] == "unknown")
            return "medium", (
                f"决定性条件全部具备（{labels}），本区有 {case_count} 条历史案例印证；"
                f"但支持性条件多为缺数据（{missing_support or '若干'}），证据不足以支持更高判定，仅给中等危险性"
            )
        return "medium", (
            f"决定性条件全部具备（{labels}）：具备形成条件，但本区无历史案例印证、"
            "支持性证据不足，仅给中等危险性"
        )

    # 4) 决定性条件部分具备
    #    旧实现返回 "low"：其余决定性条件**无法判定**时把未知落成低风险，
    #    与本模块"unknown 绝不落成 low"的红线冲突。改为 undetermined。
    if decisive_supported:
        unresolved = "、".join(c["label"] for c in decisive if c["status"] == UNKNOWN)
        return "undetermined", (
            f"仅部分决定性条件具备（{'、'.join(c['label'] for c in decisive_supported)}），"
            f"其余决定性条件无法判定（{unresolved or '若干'}）：证据不足，不以低风险代替未知"
        )

    return "undetermined", "没有形成可支撑等级判断的条件组合"


def _attention_level(conditions: list[dict], historical: dict, danger_zones: dict, environment: dict) -> dict:
    """风险关注程度（不是正式风险等级，无加权、无自拟阈值）。

    - undetermined：决定性条件无数据，无法给出任何关注提示；
    - priority_attention：决定性条件已具备 + 有历史印证/重点区域 + 当前有降雨触发信号；
    - attention：决定性条件具备，但触发/历史/空间证据不齐；
    - no_attention_signal：决定性条件被现有证据否定且其余决定性条件已知。
    """
    decisive = [c for c in conditions if c["role"] == ROLE_DECISIVE]
    known = [c for c in decisive if c["status"] != UNKNOWN]
    supported = [c for c in decisive if c["status"] == SUPPORTED]
    negated = [c for c in decisive if c["status"] == NOT_SUPPORTED]
    precip = (environment or {}).get("precipitation") or {}
    rainfall_signal = bool(precip) and (
        (precip.get("max_hourly_mm") or 0) > 0 or (precip.get("sum_window_mm") or 0) > 0
    )
    zone_counts = (danger_zones or {}).get("zone_counts") or {}
    historical_cases = int((historical or {}).get("case_count") or 0)
    zone_signal = int(zone_counts.get("historical") or 0) + int(zone_counts.get("terrain_focus") or 0)
    # 只有"落在 DEM 窗口内、带地形证据"的历史聚集区才算空间印证；
    # 仅按文本匹配到的远距事件不升级关注程度。
    spatial_history = sum(
        1
        for z in ((danger_zones or {}).get("zones") or [])
        if z.get("category") == "historical" and z.get("terrain_evidence")
    )
    flags = []
    if supported:
        flags.append("decisive_conditions_supported")
    if historical_cases:
        flags.append("historical_cases_in_region")
    if spatial_history:
        flags.append("historical_evidence_with_terrain")
    if rainfall_signal:
        flags.append("current_rainfall_signal")
    if zone_signal:
        flags.append("danger_zones_identified")
    if any(c["status"] == UNKNOWN for c in decisive):
        flags.append("decisive_conditions_unknown")
    if negated:
        flags.append("decisive_conditions_negated")

    if decisive and not known:
        level = "undetermined"
        summary = "决定性条件均缺少真实数据，无法给出关注程度（不以低关注代替未知）。"
    elif supported and spatial_history and rainfall_signal:
        level = "priority_attention"
        summary = "决定性形成条件已具备，且有落在分析窗口内的历史/地形证据与当前降雨信号；建议优先核查，但不构成风险等级。"
    elif supported:
        level = "attention"
        summary = "决定性形成条件已具备，但触发信号/历史印证/空间证据不齐；建议关注并补充数据。"
    elif negated and len(known) == len(decisive):
        level = "no_attention_signal"
        summary = "决定性条件被现有证据否定，暂未形成关注信号；仍受数据覆盖限制。"
    else:
        level = "undetermined"
        summary = "决定性条件部分缺数据，无法判定关注程度。"
    return {
        "level": level,
        "flags": flags,
        "summary": summary,
        "note": "关注程度用于人工排查排序，不是风险等级、不是发生概率、不得用于正式预警发布。",
        "inputs": {
            "historical_cases": historical_cases,
            "danger_zone_counts": zone_counts,
            "rainfall_available": bool(precip),
            "rainfall_signal": rainfall_signal,
        },
    }


def _historical_comparison(intent: dict, historical: dict, environment: dict) -> dict:
    triggers = list((intent or {}).get("triggers") or [])
    profile = (historical or {}).get("trigger_profile") or {}
    matched = [t for t in triggers if profile.get(t)]
    similarities = []
    differences = []
    if matched:
        similarities.append(
            "研究关注触发与历史案例触发一致：" + "、".join(f"{t}({profile[t]}条)" for t in matched)
        )
    elif triggers:
        differences.append("研究关注触发在历史案例触发分布中没有对应记录。")
    precip = (environment or {}).get("precipitation") or {}
    if precip:
        similarities.append(
            f"当前有可用降雨窗口（{precip.get('window_hours')}h，累计 {precip.get('sum_window_mm')} mm，"
            f"覆盖 {'完整' if precip.get('complete') else '不完整'}）"
        )
    else:
        differences.append("当前没有可用降雨数据，无法比较触发条件。")
    if (historical or {}).get("case_count"):
        differences.append("历史案例的地形/岩性/物源条件未随目录返回，无法逐案对比当前坡体/沟道条件。")
    else:
        differences.append("本区域没有历史案例，缺少本地经验对照。")
    # 跨区域相似案例（阶段 2）：只作机理参考的陈述，**不参与等级判定**。
    analogs = list((historical or {}).get("cross_region_analogs") or [])
    if analogs:
        top = analogs[0]
        similarities.append(
            f"跨区域相似案例 {len(analogs)} 条（is_local=false，仅供机理参考）："
            f"最相近一条来自 {top.get('country') or top.get('region') or '未知地区'}"
            f"（相似度 {top.get('similarity_score')}，比对特征 {top.get('features_used')}）"
        )
        differences.append("跨区域案例的地质/气候背景与本区不同，不能据此推断本区发生概率。")
    return {
        "similarities": similarities,
        "differences": differences,
        "basis": "基于研究意图触发词与历史案例触发分布、当前降雨窗口、跨区域相似案例；不代表因果或概率。",
    }


def qualitative_assessment(
    hazard_type: str,
    historical: dict,
    environment: dict,
    intent: dict,
    *,
    region: str = "",
    danger_zones: dict | None = None,
    terrain: dict | None = None,
    user_provided: dict | None = None,
) -> dict:
    """证据化定性研判：返回条件清单、证据充分度、危险性等级与依据。"""
    historical = historical or {}
    environment = environment or {}
    intent = intent or {}

    # 传入 DEM 地形：坡度/沟道比降是真实数据，判据据此才能从 unknown 走向有依据
    conditions = build_conditions(hazard_type, historical, environment, intent, terrain, user_provided)
    sufficiency, sufficiency_reason = _evidence_sufficiency(conditions)
    level, level_reason = _decide_level(conditions, historical)
    attention = _attention_level(conditions, historical, danger_zones or {}, environment)
    comparison = _historical_comparison(intent, historical, environment)

    # 依据链：把每条条件原样摊开，便于人工复核"凭什么"
    basis = [
        {
            "rule": f"condition:{c['key']}",
            "signal": c["status"],
            "detail": f"{c['label']}：{c['evidence']}（依据：{c['criterion_basis']}）",
            "role": c["role"],
            "evidence_refs": [],
        }
        for c in conditions
    ]

    # 不确定性：把所有 unknown / not_supported 明确列出
    uncertainties = [
        f"{c['label']}缺少可判定数据：{c['evidence']}" for c in conditions if c["status"] == UNKNOWN
    ]
    env_unavailable = (environment or {}).get("unavailable") or []
    if env_unavailable:
        uncertainties.append(
            "当前环境数据不可用：" + "；".join(f"{u.get('name')}（{u.get('reason')}）" for u in env_unavailable)
        )
    if sufficiency != SUFFICIENT:
        uncertainties.append("历史案例是经验证据，不是当前实时风险，也不是模型训练标签。")

    missing_key_data = [c["label"] for c in conditions if c["status"] == UNKNOWN]
    decisive_missing = [c["label"] for c in conditions if c["role"] == ROLE_DECISIVE and c["status"] == UNKNOWN]

    return {
        "method": "qualitative_evidence",
        "method_version": "QUALITATIVE-v1.0",
        "hazard_type": hazard_type,
        "hazard_cn": _cn(hazard_type),
        "region": region,
        "mechanism": MECHANISM.get(hazard_type, ""),
        # 兼容字段：条件组合信号。**不是正式风险等级**，正式等级由 professional 层保留 undetermined。
        "risk_level": level,
        "risk_level_semantics": "qualitative_condition_signal（非正式风险等级，无标准分级依据）",
        "level_reason": level_reason,
        # 关注程度：人工排查用的排序提示，不是等级/概率
        "attention": attention,
        "historical_comparison": comparison,
        "danger_zone_evidence": {
            "available": bool((danger_zones or {}).get("available")),
            "counts": (danger_zones or {}).get("zone_counts") or {},
            "top_zone_ids": [z.get("area_id") for z in ((danger_zones or {}).get("zones") or [])][:8],
            "note": "重点区域是候选片区，不是已确认的高风险区。",
        },
        "terrain_evidence": {
            "available": bool((terrain or {}).get("available")),
            "elevation": ((terrain or {}).get("elevation_statistics") or {}).get("elevation_m") or {},
            "slope_mean_deg": (((terrain or {}).get("terrain_features") or {}).get("slope") or {}).get("mean_deg"),
            "basin_area_km2": (((terrain or {}).get("hydrological_features") or {}).get("basin") or {}).get("area_km2"),
        },
        # 证据充分度（替代虚假置信度百分比）
        "evidence_sufficiency": sufficiency,
        "evidence_sufficiency_label": {"sufficient": "证据充分", "partial": "证据一般", "insufficient": "证据不足"}[sufficiency],
        "evidence_sufficiency_reason": sufficiency_reason,
        # 条件清单（可逐条复核）
        "conditions": conditions,
        "basis": basis,
        # 评价范围：只有危险性，没有承灾体/暴露/脆弱性 → 不冒充综合风险
        "scope": "hazard_only",
        "scope_note": "当前仅具备致灾条件与历史证据，缺少承灾体暴露/脆弱性数据，结论为**危险性研判**，不是综合风险评价。",
        "missing_key_data": missing_key_data,
        "decisive_missing": decisive_missing,
        "uncertainties": uncertainties,
        "evidence_refs": [f"case:{c.get('event_id')}" for c in (historical.get("reference_cases") or []) if c.get("event_id")][:16],
        # 阶段 20：本次研判是否用了用户提供的数据（模拟数据必须明示）
        "user_provided": {
            "provided": bool((user_provided or {}).get("provided")),
            "is_simulated": bool((user_provided or {}).get("is_simulated")),
            "fields": (user_provided or {}).get("fields") or {},
            "caveats": (user_provided or {}).get("caveats") or [],
            "note": (
                "本次研判使用了用户提供的模拟/构造数据，不代表真实观测；结论仅在该假设下成立。"
                if (user_provided or {}).get("is_simulated")
                else ("本次研判使用了用户提供的数据（未经平台核验）。" if (user_provided or {}).get("provided") else "")
            ),
        },
        "is_mock": False,
        "disclaimer": (
            "定性研判：依据分灾种形成条件清单（逐条带专业依据）、真实历史案例与可用当前环境数据，"
            "按条件组合给出危险性提示；不是数值模型、不是实时预测，未经专业验证前不得用于正式预警发布。"
        ),
    }


__all__ = ["qualitative_assessment"]
