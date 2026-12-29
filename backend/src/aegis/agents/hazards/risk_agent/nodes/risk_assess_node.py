"""
RiskAssess 节点（面向西藏五类山地地质灾害，因子化口径）

【本文件角色】评估主节点：校验灾种 → 取统一证据包的观测面 → 按灾种路由因子评估工具
              （P/T/R 框架）→ LLM 仅做结果解释（不计算、不定级）。
【设计思想】
  - 数值计算全部在 factor_engine（确定性、可测试、可审计）；
  - risk_level 由引擎按 MOCK 临时阈值给出（provisional_level），
    LLM 不得自行编造风险等级或数值；
  - 灾种 → 工具的映射由 hazard_risk_registry 决定，hazard_type 必须显式传入；
  - 输入是 `assess.v1` 证据包的 `FactorObservation` 观测面，不再是别的 Agent 的 State 包。
【对外契约】
  读取：task / hazard_type（必填）/ observations / region_code / retry_count
  写入：hazard_type / risk_factors / calculation_result(=因子评估信封) / evidence /
        risk_result / uncertainties / next
  提供给：risk_validate_node、risk_output_node
"""

import json
import logging
from typing import Any

from pydantic import BaseModel, Field

from aegis.agents.core.meta import llm_call_meta
from aegis.agents.core.prompts import build_prompt
from aegis.agents.hazards.hazard_registry import (
    UnsupportedHazardError,
    require_hazard,
    supported_hazards_text,
)
from aegis.agents.hazards.risk_agent.llm_setup import get_risk_llm
from aegis.agents.hazards.risk_agent.state import RiskAgentState
from aegis.agents.hazards.risk_agent.tools.hazard_risk_registry import get_hazard_risk_profile
from aegis.agents.hazards.risk_agent.tools.risk_evidence_tool import risk_evidence_tool

log = logging.getLogger(__name__)

# ============================================================
# Pydantic：LLM 仅做解释（★ 不含 risk_level / 任何数值决策字段 ★）
# ============================================================


class RiskExplanation(BaseModel):
    """LLM 对因子引擎结果的解释（数字必须逐字引用引擎输出）。"""

    reasoning: str = Field(description="判断依据：必须逐字引用因子引擎输出的 P/T/R 与关键因子值")
    risk_factors: list[str] = Field(description="本次数据体现的风险因素（从该灾种典型因素中选取并说明）")
    uncertainties: list[str] = Field(description="不确定性/数据局限说明")
    needs_more_data: bool = Field(description="是否因数据不足无法可靠解释")
    missing_info: list[str] = Field(description="缺失的关键信息")


def _insufficient_return(
    hazard_key: str, hazard_raw: str, profile: dict, reasoning: str, missing_info: list, error_message: str, assessment: dict | None = None
) -> dict:
    """数据不足/灾种无效的统一出图结构（不产证据，needs_more_data=True）。"""
    if assessment is None:
        # 引擎未运行的场景（灾种无效/无数据）：声明引擎身份与未运行状态
        from aegis.agents.hazards.risk_agent.tools.factor_engine import (
            FACTOR_ENGINE_VERSION,
            R_FORMULA_EXPRESSION,
            R_FORMULA_NOTE,
            R_FORMULA_STATUS,
        )

        assessment = {
            "engine_version": FACTOR_ENGINE_VERSION,
            "assessment_status": "not_run",
            "formula": {"expression": R_FORMULA_EXPRESSION, "status": R_FORMULA_STATUS, "note": R_FORMULA_NOTE},
            "P": None,
            "T": None,
            "R": None,
            "factor_scores": {},
            "completeness": {},
            "missing_factors": [],
            "rule_hits": [],
            "insufficient_reasons": [error_message],
        }
    return {
        "hazard_type": hazard_key or hazard_raw,
        "risk_factors": list(profile.get("risk_factors", [])) if profile else [],
        "calculation_result": assessment,
        "evidence": [],
        "risk_result": {
            "hazard_type": hazard_key or hazard_raw,
            "risk_level": "unknown",
            "reasoning": reasoning,
            "needs_more_data": True,
            "missing_info": missing_info,
            "trigger_conditions": [],
            "rule_version": profile.get("rule_version", "") if profile else "",
            "implementation_status": profile.get("implementation_status", "") if profile else "",
            "assessment": assessment,
        },
        "uncertainties": ["数据不足或灾种无效，未进行数值评估（诚实原则：不强制给出等级）"],
        "next": "output",
        "error_message": error_message,
    }


def _empty_engine_envelope(profile: dict) -> dict:
    """引擎未运行（无监测观测）时的空信封：字段齐全、明确标 not_run，不伪造数值。"""
    from aegis.agents.hazards.risk_agent.tools.factor_engine import (
        FACTOR_ENGINE_VERSION,
        R_FORMULA_EXPRESSION,
        R_FORMULA_NOTE,
        R_FORMULA_STATUS,
    )

    return {
        "hazard_type": profile.get("hazard_type", ""),
        "hazard_type_cn": profile.get("hazard_type_cn", ""),
        "engine_version": FACTOR_ENGINE_VERSION,
        "assessment_status": "not_run",
        "formula": {"expression": R_FORMULA_EXPRESSION, "status": R_FORMULA_STATUS, "note": R_FORMULA_NOTE},
        "P": None,
        "T": None,
        "R": None,
        "factor_scores": {},
        "completeness": {},
        "missing_factors": [],
        "rule_hits": [],
        "insufficient_reasons": ["无监测观测：定量因子引擎未运行（走证据化定性研判）"],
        "rule_version": profile.get("rule_version", ""),
    }


def _limited_return(
    hazard_key: str, hazard_raw: str, profile: dict, assessment: dict, *, qualitative: dict, engine_gate: dict | None = None
) -> dict:
    """真实历史目录缺监测因子时的**证据化定性研判**。

    定量引擎因缺监测矩阵字段无法数值评分，改走分灾种"形成条件清单"：
    逐条判断条件是否得到真实证据支持（supported/not_supported/unknown），
    用条件组合 + 证据充分度给出结论。**没有加权分数、没有自拟阈值**；
    决定性条件全部缺数据时返回 `undetermined`（不以 low 代替未知）。
    """
    risk_level = "undetermined"
    condition_signal = str(qualitative.get("risk_level") or "undetermined")
    return {
        "hazard_type": hazard_key or hazard_raw,
        "risk_factors": list(profile.get("risk_factors", [])),
        "calculation_result": assessment,
        "evidence": [],
        "risk_result": {
            "hazard_type": hazard_key or hazard_raw,
            # 正式等级：没有标准定量方法/阈值 → undetermined；条件组合信号单独保留，不冒充等级。
            "risk_level": risk_level,
            "risk_level_semantics": (
                "formal_risk_level=undetermined（无经核实的定量方法与阈值）；condition_signal 仅作关注程度，不是风险等级"
            ),
            "condition_signal_level": condition_signal,
            "level_reason": (
                f"正式等级未定（undetermined）：{qualitative.get('level_reason', '')}；"
                f"条件组合信号={condition_signal}（仅用于关注程度，不是风险等级）"
            ),
            "reasoning": (
                "定性研判（证据化）：定量因子引擎因缺监测矩阵字段（降雨/坡度等）无法数值评分，"
                "改按分灾种形成条件清单 + 真实历史案例 + 可用当前环境判断。" + str(qualitative.get("level_reason") or "")
            ),
            "needs_more_data": False,
            "limited_assessment": True,  # >>> risk_output / warning 据此区分"定性研判"与"引擎真评分"
            # 定量引擎门控结论（阶段 5）：为什么没跑引擎，可核验
            "quantitative_gate": engine_gate or {"blocked": False, "reasons": []},
            "assessment_path": "qualitative",
            # 证据充分度（分级，替代虚假置信度百分比）
            "evidence_sufficiency": qualitative.get("evidence_sufficiency"),
            "evidence_sufficiency_label": qualitative.get("evidence_sufficiency_label"),
            "scope": qualitative.get("scope"),
            "qualitative": qualitative,
            "missing_info": list(qualitative.get("missing_key_data") or []) or assessment.get("missing_factors", []),
            "trigger_conditions": [],
            "rule_version": profile.get("rule_version", ""),
            "implementation_status": profile.get("implementation_status", ""),
            "assessment": assessment,
        },
        "uncertainties": [*list(qualitative.get("uncertainties") or []), "因子引擎缺监测矩阵字段（历史目录无实时监测），未进行数值评分"],
        "next": "output",  # 跳过 validate（无因子证据可验），直送 output
    }


def risk_assess_node(state: RiskAgentState) -> dict[str, Any]:
    """风险评估节点（按灾种路由因子评估；LLM 仅解释）。"""

    task = state.get("task", "")
    observations = state.get("observations", []) or []
    hazard_raw = state.get("hazard_type", "") or ""
    region = str(state.get("region_code") or "unknown")
    retry_count = state.get("retry_count", 0)

    # ---------- 步骤0：灾种校验（显式必填）----------
    try:
        hazard_key = require_hazard(hazard_raw)
    except UnsupportedHazardError as e:
        log.warning("[RiskAssess] 灾种无效: %s", e)
        return _insufficient_return(
            "",
            hazard_raw,
            {},
            reasoning=f"灾种未提供或无法识别，无法选择评估规则。{e}",
            missing_info=[f"hazard_type: 未提供或无法识别（当前支持：{supported_hazards_text()}）"],
            error_message=str(e),
        )

    profile = get_hazard_risk_profile(hazard_key)

    # ---------- 定量引擎门控（阶段 5）----------
    # 闭环路径显式传入两个键：
    #   · quantitative_ready=False → Data Agent 判定当前没有真实监测因子；
    #   · method_ready=False       → 定量方法未通过准入（未标定/未验证/缺输入，见 calibration_registry）。
    # 任一为 False 就不跑因子引擎（它的权重/阈值是 MOCK-v0.1），改走证据化定性研判。
    # 平台 assess.v1 路径不传这两个键（None）→ 保持既有行为：引擎作为异构第二意见，产出全程带 mock 标记。
    engine_gate: dict = {
        "quantitative_ready": state.get("quantitative_ready"),
        "method_ready": state.get("method_ready"),
        "blocked": False,
        "reasons": [],
    }
    if state.get("quantitative_ready") is False:
        engine_gate["blocked"] = True
        engine_gate["reasons"].append("Data Agent 判定当前没有真实监测因子")
    if state.get("method_ready") is False:
        engine_gate["blocked"] = True
        engine_gate["reasons"].append("定量方法未通过准入（未标定/未验证/缺输入数据）")

    # ---------- 情况A：证据包没有观测 / 引擎被门控拦下 ----------
    if not observations or engine_gate["blocked"]:
        # 真实历史目录场景（含"该区域 0 条命中"）：没有监测因子是数据源性质，
        # 不能因此直接判 insufficient_data —— 仍应按形成条件清单做**证据化定性研判**，
        # 把"哪些条件缺数据"如实告诉用户，而不是让整条链在 Risk 段断掉。
        provenance = state.get("data_provenance") or {}
        has_evidence_inputs = bool(state.get("historical_evidence")) or bool(state.get("environment"))
        if not bool(provenance.get("is_mock", True)) and has_evidence_inputs:
            from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment

            assessment = _empty_engine_envelope(profile)
            qualitative = qualitative_assessment(
                hazard_key,
                state.get("historical_evidence") or {},
                state.get("environment") or {},
                state.get("research_intent") or {},
                region=str(state.get("region_code") or ""),
                danger_zones=state.get("danger_zones") or {},
                terrain=state.get("terrain") or {},
                user_provided=state.get("user_provided") or {},
            )
            if engine_gate["blocked"]:
                qualitative = {
                    **qualitative,
                    "uncertainties": [
                        *list(qualitative.get("uncertainties") or []),
                        f"定量引擎未运行：{'；'.join(engine_gate['reasons'])}",
                    ],
                }
            log.info(
                "[RiskAssess] 无监测观测/引擎门控 → 定性研判 level=%s suff=%s",
                qualitative.get("risk_level"),
                qualitative.get("evidence_sufficiency"),
            )
            return _limited_return(hazard_key, hazard_raw, profile, assessment, qualitative=qualitative, engine_gate=engine_gate)
        log.info("[RiskAssess] 数据不足，跳过因子引擎，标记 insufficient_data")
        return _insufficient_return(
            hazard_key,
            hazard_raw,
            profile,
            reasoning="研判请求未携带可用的因子观测（证据包为空）",
            missing_info=[f"{profile['hazard_type_cn']}观测数据"],
            error_message="数据不足：无有效观测记录",
        )

    # ---------- 情况B：按灾种调用因子评估工具（P/T/R 框架）----------
    assessment = profile["assessment_tool"](observations, region)
    log.info(
        "[RiskAssess] 灾种=%s 引擎=%s 状态=%s P=%s T=%s R=%s 覆盖率=%s",
        hazard_key,
        assessment["engine_version"],
        assessment["assessment_status"],
        assessment["P"],
        assessment["T"],
        assessment["R"],
        assessment["completeness"],
    )

    # ---------- 情况C：引擎判定数据不足（必需因子缺失/覆盖率低于门控）----------
    if assessment["assessment_status"] == "insufficient_data":
        # 拼接要用显式相加：`A or B + C` 会因 A 非空把 B+C（全量缺失与门控原因）整体丢掉
        required = set(assessment.get("required_factors", []))
        missing_info = [f"{k}: {profile['hazard_type_cn']}评估必需因子" for k in assessment["missing_factors"] if k in required]
        missing_info += [f"{k}: 因子无观测值" for k in assessment["missing_factors"] if k not in required]
        missing_info += list(assessment.get("insufficient_reasons", []))
        # real 历史目录缺监测因子：改走**定性研判**（历史案例 + 触发印证 + 可用当前环境），
        # 让闭环继续，且结论由真实证据支撑而非写死常量。
        provenance = state.get("data_provenance") or {}
        if not bool(provenance.get("is_mock", True)) and observations:
            from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment

            qualitative = qualitative_assessment(
                hazard_key,
                state.get("historical_evidence") or {},
                state.get("environment") or {},
                state.get("research_intent") or {},
                region=str(state.get("region_code") or ""),
                danger_zones=state.get("danger_zones") or {},
                terrain=state.get("terrain") or {},
                user_provided=state.get("user_provided") or {},
            )
            log.info(
                "[RiskAssess] 定量不可用 → 定性研判 level=%s conf=%.2f 证据维度=%s",
                qualitative.get("risk_level"),
                qualitative.get("confidence", 0.0),
                qualitative.get("confidence_basis", ""),
            )
            return _limited_return(hazard_key, hazard_raw, profile, assessment, qualitative=qualitative)
        return _insufficient_return(
            hazard_key,
            hazard_raw,
            profile,
            reasoning=("数据覆盖不足，因子引擎拒绝评分（诚实原则：缺失数据不填 0、不输出貌似精确的分数）"),
            missing_info=missing_info,
            error_message="；".join(assessment["insufficient_reasons"]),
            assessment=assessment,  # >>> 引擎信封随 insufficient 输出，供诊断
        )

    # ---------- 情况D：LLM 解释（不计算、不定级；失败走模板兜底）----------
    last_issues = state.get("validation_result", {}).get("issues", [])
    rule_hits = assessment.get("rule_hits", [])
    # 触发条件以"保护规则命中"为主（docx 的扳机要素，独立于综合指数）
    trigger_conditions = [f"{h['rule_id']}: {h['description']}（建议等级 {h.get('level_suggest', '')}）" for h in rule_hits]

    llm = get_risk_llm()
    structured_llm = llm.with_structured_output(RiskExplanation)
    try:
        # 提示词正文与版本号来自唯一注册表（`agents/core/prompts.py`）：正文改了就得
        # 升版本号，否则 D10 的 `prompt_version` 描述的不是实际发送的正文。
        messages, prompt_version = build_prompt(
            "hazard.risk_explain.retry" if retry_count > 0 and last_issues else "hazard.risk_explain",
            task=task,
            hazard_type=hazard_key,
            hazard_type_cn=profile["hazard_type_cn"],
            risk_factors=profile["risk_factors"],
            assessment_json=json.dumps(assessment, ensure_ascii=False),
            retry_count=retry_count,
            previous_issues="; ".join(last_issues) if last_issues else "",
        )
        with llm_call_meta(
            task="hazard.risk_explain",
            prompt_version=prompt_version,
            structured=True,
        ):
            r: RiskExplanation = structured_llm.invoke(messages)
        reasoning = r.reasoning
        risk_factors = r.risk_factors or profile["risk_factors"]
        uncertainties = r.uncertainties
    except Exception as e:
        log.warning("[RiskAssess] LLM 解释失败，模板兜底: %s", e)
        reasoning = (
            f"因子引擎输出：P={assessment['P']}，T={assessment['T']}，"
            f"R={assessment['R']}（原型候选公式）；保护规则命中 "
            f"{len(rule_hits)} 项。LLM 不可用，本段为模板兜底说明。"
        )
        risk_factors = profile["risk_factors"]
        uncertainties = ["LLM 调用失败，本段为模板兜底说明，可靠性有限"]

    # ---------- 定量成功：同时跑定性路径做交叉验证（两条路径互补，不互相替代）----------
    from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment

    qualitative = qualitative_assessment(
        hazard_key,
        state.get("historical_evidence") or {},
        state.get("environment") or {},
        state.get("research_intent") or {},
        region=str(state.get("region_code") or ""),
        # 交叉验证用的定性研判同样要看到地形与重点区域证据：
        # 缺这两项会让它的关注程度与证据面比降级路径窄一截，两条路径不可比。
        danger_zones=state.get("danger_zones") or {},
        terrain=state.get("terrain") or {},
    )
    quantitative_level = assessment["provisional_level"]
    qualitative_level = qualitative.get("risk_level")
    _ORDER = {"low": 0, "medium": 1, "high": 2}
    agreement = "consistent" if quantitative_level in _ORDER and quantitative_level == qualitative_level else "divergent"

    risk_result = {
        "hazard_type": hazard_key,
        "risk_level": assessment["provisional_level"],  # ★ 引擎 MOCK 阈值给出，非 LLM
        "reasoning": reasoning,
        "needs_more_data": False,
        "missing_info": assessment["missing_factors"],
        "trigger_conditions": trigger_conditions,
        "rule_version": assessment["rule_version"],
        "implementation_status": profile["implementation_status"],
        "assessment": assessment,  # ★ 完整因子信封（含公式身份声明）
        # 双路径并出：定量结论为主，定性为交叉验证（不一致时如实标注，不强行统一）
        "assessment_path": "quantitative+qualitative",
        "qualitative": qualitative,
        "cross_check": {
            "quantitative_level": quantitative_level,
            "qualitative_level": qualitative_level,
            "agreement": agreement,
            "note": (
                "定量与定性结论一致。"
                if agreement == "consistent"
                else (
                    f"定量({quantitative_level})与定性({qualitative_level})不一致："
                    "定量基于监测因子数值，定性基于历史案例经验，需人工复核取舍。"
                )
            ),
        },
    }

    uncertainties_out = list(uncertainties) + list(assessment.get("warnings", []))
    uncertainties_out.append(
        f"R 公式为项目原型自拟候选组合公式（{assessment['formula']['expression']}），未经历史数据验证，不构成真实预警能力"
    )
    if agreement != "consistent":
        uncertainties_out.append(risk_result["cross_check"]["note"])

    log.info("[RiskAssess] 临时等级=%s（MOCK 阈值）", risk_result["risk_level"])

    return {
        "hazard_type": hazard_key,
        "risk_factors": risk_factors,
        "calculation_result": assessment,  # >>> 因子评估信封（对齐旧字段名，便于下游）
        "risk_result": risk_result,
        "evidence": risk_evidence_tool(assessment, hazard_limitations=profile["current_limitations"]),
        "uncertainties": uncertainties_out,
        "next": "validate",
    }
