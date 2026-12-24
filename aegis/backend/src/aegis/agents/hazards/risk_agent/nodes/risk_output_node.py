"""
RiskOutput 节点（面向西藏五类山地地质灾害，因子化口径）

【本文件角色】组装最终结构化风险结果，写回 State，供 Simulation / Warning / Manager 读取。
【不写自然语言报告】只输出结构化 dict。
【对外契约 —— 重点】
  本节点 return 的 risk_result 字段 = Risk Agent 的最终交付物：
    >>> 提供给 Warning Agent：读 risk_result["risk_level"] / "R" / "rule_hits" /
        "trigger_conditions" / "model_info" / "metadata"（判断是否具备预警条件）
    >>> 提供给 Simulation Agent：读 risk_result["hazard_type"] / "risk_level" / "uncertainties"
    >>> 提供给 Manager 全局 State：读 status 判断流程是否继续
"""

import logging
from typing import Any

from aegis.agents.hazards.hazard_registry import normalize_hazard_type
from aegis.agents.hazards.risk_agent.confidence import assess_confidence
from aegis.agents.hazards.risk_agent.state import RiskAgentState
from aegis.agents.hazards.risk_agent.tools.factor_engine import FACTOR_ENGINE_VERSION, R_FORMULA_NOTE
from aegis.domain.provenance import DataProvenance

log = logging.getLogger(__name__)


def risk_output_node(state: RiskAgentState) -> dict[str, Any]:
    """风险输出节点（组装最终交付物，携带灾种 / 因子框架 / 置信度 / 数据出处 / Mock 标记）。"""

    risk_result = state.get("risk_result", {})
    evidence = state.get("evidence", [])
    validation = state.get("validation_result", {})
    calculation_result = state.get("calculation_result", {})  # ★ 因子评估信封
    retry_count = state.get("retry_count", 0)
    error_message = state.get("error_message", "")
    hazard_type = normalize_hazard_type(state.get("hazard_type", "")) or state.get("hazard_type", "")

    # ---------- 判定最终状态 ----------
    if risk_result.get("limited_assessment"):
        # 定性路径：证据充分度决定状态；证据不足仍是"已尽力给出可读研判"，标 success 让闭环继续，
        # 但等级明确是 undetermined（不是低风险），由下游如实呈现。
        status = "success"
    elif risk_result.get("needs_more_data") and not evidence:
        status = "insufficient_data"  # 没数据，让 Manager 决定是否回调 Data
    elif validation.get("is_valid"):
        status = "success"
    elif validation.get("recommendation") == "fail":
        status = "failed"
    else:
        status = "uncertain"  # 验证未完全通过但已尽力

    # ---------- 尚未具备的能力（诚实声明）----------
    unimplemented_capabilities = []
    try:
        from aegis.agents.hazards.risk_agent.tools.hazard_risk_registry import get_hazard_risk_profile

        profile = get_hazard_risk_profile(hazard_type)
        unimplemented_capabilities = list(profile.get("current_limitations", []))
    except Exception:
        unimplemented_capabilities = []

    # ---------- 因子框架字段（来自 assess 节点的信封）----------
    assessment = risk_result.get("assessment", {}) or calculation_result or {}
    factor_scores = assessment.get("factor_scores", {})
    impact_factors = {k: v for k, v in factor_scores.items() if v.get("group") == "I"}

    # ---------- 置信度 ----------
    # 定量路径：覆盖率+验证推导（旧口径，仍是 MOCK 方法）。
    # 定性路径：**不再输出虚假概率百分比**，改用"证据充分度"分级；
    #   `confidence` 字段仅为平台契约兼容保留（契约强制 0..1），其值由证据充分度映射，
    #   `confidence_basis` 明写"非概率标定"，展示层优先读 evidence_sufficiency。
    qualitative = risk_result.get("qualitative") or {}
    # 只有"纯定性路径"才用证据充分度替代置信度；定量路径（含双路径交叉验证）仍用覆盖率口径，
    # 因为它的 completeness/validation 是真实算出来的。判据必须是 assessment_path，
    # 不能用"有没有 qualitative 字典"——定量路径也会带一份 qualitative 做交叉验证。
    is_qualitative = risk_result.get("assessment_path") == "qualitative"
    if is_qualitative:
        sufficiency = str(qualitative.get("evidence_sufficiency") or "insufficient")
        # 映射仅用于契约兼容，不代表概率：sufficient→0.6 / partial→0.4 / insufficient→0.2
        confidence = {"sufficient": 0.6, "partial": 0.4, "insufficient": 0.2}.get(sufficiency, 0.2)
        confidence_basis = (
            f"evidence_sufficiency={sufficiency}（非概率标定，仅契约兼容占位）；"
            f"{qualitative.get('evidence_sufficiency_reason', '')}"
        )[:200]
    else:
        confidence, confidence_basis = assess_confidence(assessment.get("completeness", {}), validation)

    # ---------- 专业评价层（方法/依据/定量准入/关注程度）----------
    from aegis.agents.hazards.risk_agent.professional import build_professional_assessment

    professional = build_professional_assessment(
        hazard_type,
        region=str(state.get("region_code") or ""),
        intent=state.get("research_intent") or {},
        context={
            "terrain": state.get("terrain") or {},
            "environment": state.get("environment") or {},
            "danger_zones": state.get("danger_zones") or {},
            "historical_evidence": state.get("historical_evidence") or {},
        },
        qualitative=qualitative,
    )

    # ---------- 数据出处（一等字段）：输入证据的 kind/sources + 本次研判的方法 ----------
    request_provenance = DataProvenance.from_payload(state.get("data_provenance"))
    if is_qualitative:
        provenance = DataProvenance(
            data_kind=request_provenance.data_kind,
            sources=list(request_provenance.sources)[:16],
            method="qualitative_evidence",
            method_version="QUALITATIVE-v1.0",
            is_mock=bool(request_provenance.is_mock),
            disclaimer=(
                "定性研判：条件清单来自分灾种专业指标，历史/降雨/地形为真实数据；"
                "没有本地定量阈值，风险等级保留 undetermined，不得用于正式预警发布。"
            )[:500],
        )
    else:
        provenance = DataProvenance(
            data_kind=request_provenance.data_kind,
            sources=list(request_provenance.sources)[:16],
            method="factor_engine_mock",
            method_version=assessment.get("engine_version") or FACTOR_ENGINE_VERSION,
            # MOCK 权重 + 原型公式：无论输入数据多真实，这条结论的方法面就是 mock，宁可读者高估。
            is_mock=True,
            disclaimer=(R_FORMULA_NOTE + " " + str(assessment.get("disclaimer", "")))[:500],
        )

    # ---------- 组装最终交付物 ----------
    final_output = {
        "status": status,
        "hazard_type": hazard_type,  # ★ 灾种标准键
        # 有限评估标记：真实历史目录缺监测因子时 assess 走 `_limited_return`，标 success
        # 但 assessment_status 仍是 insufficient_data。这个标记必须传给下游（Warning 据此
        # 区分"有限但可用"与"引擎真评分"），否则 assess 放行的有限评估会在 Warning 门口
        # 被 assessment_status 硬门再次拒绝——同一份结论两处口径打架。
        "evidence_refs": [],  # 由 evidence 字段承载；此处保留契约键
        "limited_assessment": bool(risk_result.get("limited_assessment")),
        # 研判路径：quantitative（有真实监测因子）/ qualitative（条件证据）/ quantitative+qualitative
        "assessment_path": risk_result.get("assessment_path", "quantitative"),
        # 定量引擎门控结论（阶段 5）：为什么没跑引擎，可核验
        "quantitative_gate": risk_result.get("quantitative_gate") or None,
        "qualitative": qualitative,
        "cross_check": risk_result.get("cross_check") or None,
        # 证据充分度（分级）：展示层优先读这两个键，不再读虚假置信度百分比
        "evidence_sufficiency": risk_result.get("evidence_sufficiency") or qualitative.get("evidence_sufficiency"),
        "evidence_sufficiency_label": risk_result.get("evidence_sufficiency_label") or qualitative.get("evidence_sufficiency_label"),
        "scope": risk_result.get("scope") or ("hazard_only" if is_qualitative else "quantitative"),
        "level_reason": risk_result.get("level_reason", ""),
        "risk_level": risk_result.get("risk_level", "unknown"),  # 正式等级：定性路径为 undetermined
        "formal_risk_level": professional.get("risk_level", "undetermined"),  # 正式等级：无依据时为 undetermined
        "risk_level_semantics": risk_result.get("risk_level_semantics", "qualitative_condition_signal"),
        "condition_signal_level": risk_result.get("condition_signal_level", ""),
        "professional_assessment": professional,
        "assessment_mode": professional.get("assessment_mode"),
        "assessment_status": professional.get("assessment_status"),
        "attention": professional.get("attention") or {},
        "quantitative_status": (professional.get("quantitative") or {}).get("status"),
        "provisional_level_status": (
            "not_applicable_qualitative" if is_qualitative else assessment.get("provisional_level_status", "mock_thresholds")
        ),  # ★ 等级阈值来源标记
        "risk_factors": state.get("risk_factors", []),
        "trigger_conditions": risk_result.get("trigger_conditions", []),  # ★ 保护规则命中（触发条件）
        "rule_hits": assessment.get("rule_hits", []),  # ★ 触发规则结果
        "reasoning": risk_result.get("reasoning", ""),
        "confidence": confidence,  # ★ 生产方自产：0.15..0.60（mock 方法封顶）
        "confidence_basis": confidence_basis,  # ★ 置信度的依据（可核）
        "data_provenance": provenance.model_dump(),  # ★ 数据出处（一等字段）
        "assessment": {  # ★ 因子框架核心输出
            "engine_version": assessment.get("engine_version", ""),
            "assessment_status": assessment.get("assessment_status", ""),
            "formula": assessment.get("formula", {}),  # ★ R 公式身份声明
            "P": assessment.get("P"),
            "T": assessment.get("T"),
            "R": assessment.get("R"),
            "factor_scores": factor_scores,  # ★ 因子得分（含权重与来源）
            "completeness": assessment.get("completeness", {}),  # ★ 数据覆盖程度
            "coverage_basis": assessment.get("coverage_basis", ""),
            "min_coverage": assessment.get("min_coverage"),
            "missing_factors": assessment.get("missing_factors", []),
            "insufficient_reasons": assessment.get("insufficient_reasons", []),
            "route_value": assessment.get("route_value", ""),
            "sample_count": assessment.get("sample_count", 0),
        },
        "impact_factors": impact_factors,  # ★ 影响条件（如冰湖下游距离）
        "evidence": evidence,
        "missing_info": risk_result.get("missing_info", []),
        "uncertainties": state.get("uncertainties", []),
        "validation": {
            "is_valid": validation.get("is_valid", False),
            "issues": validation.get("issues", []),
            "recommendation": validation.get("recommendation", ""),
        },
        "model_info": {  # ★ 规则/引擎版本与 Mock 标记
            "rule_version": ("QUALITATIVE-v1.0" if is_qualitative else risk_result.get("rule_version", "unknown")),
            "engine_version": ("" if is_qualitative else assessment.get("engine_version", "")),
            "implementation_status": "qualitative" if is_qualitative else risk_result.get("implementation_status", "mock"),
            "is_mock": (not is_qualitative) or bool(request_provenance.is_mock),
        },
        "unimplemented_capabilities": unimplemented_capabilities,  # ★ 尚未实现的能力
        "metadata": {
            "retry_count": retry_count,
            "error_message": error_message,
            "data_source": request_provenance.data_kind,
            "is_mock_data": request_provenance.is_mock,
            "note": (
                "定性研判：真实历史/降雨/地形证据 + 专业指标核对；无本地定量阈值，"
                "正式风险等级保留 undetermined，不得用于正式预警决策"
                if is_qualitative
                else "风险等级与组合指数基于 MOCK 因子权重与原型候选公式，非真实地质灾害风险预测，禁止用于实际预警决策"
            ),
        },
    }

    # 阶段 19 / P4：结论状态（证据不足/数据不可用/研判失败/尚未研判/已判为无明显风险证据）
    from aegis.agents.hazards.assessment_outcome import derive_outcome

    final_output["assessment_outcome"] = derive_outcome(final_output, None)

    log.info(
        "[RiskOutput] status=%s hazard_type=%s 风险等级=%s R=%s",
        status,
        hazard_type,
        final_output["risk_level"],
        assessment.get("R"),
    )

    return {
        "risk_result": final_output,  # >>> 覆盖为最终交付物，给 Warning / Simulation / Manager
        "status": status,  # >>> 给 Manager 判断流程
        "next": "end",
    }
