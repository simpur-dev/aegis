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
        return INSUFFICIENT, f"决定性条件全部缺少数据（{len(decisive)} 项），无法研判"
    if len(known) == 0:
        return INSUFFICIENT, "所有评价条件均缺少真实数据"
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
        if case_count > 0 and len(supporting_supported) >= max(1, len(supporting) // 2):
            return "medium", (
                f"决定性条件全部具备（{'、'.join(c['label'] for c in decisive_supported)}），"
                f"且本区有 {case_count} 条历史案例印证、多数支持性条件成立：判断为具备形成条件的中等危险性"
            )
        return "medium", (
            f"决定性条件全部具备（{'、'.join(c['label'] for c in decisive_supported)}）："
            "具备形成条件，但缺少历史印证或支持性证据不足，仅给中等危险性"
        )

    # 4) 决定性条件部分具备
    if decisive_supported:
        return "low", (
            f"仅部分决定性条件具备（{'、'.join(c['label'] for c in decisive_supported)}），"
            "其余决定性条件缺数据：在现有证据下不足以判定更高危险性"
        )

    return "undetermined", "没有形成可支撑等级判断的条件组合"


def qualitative_assessment(
    hazard_type: str,
    historical: dict,
    environment: dict,
    intent: dict,
    *,
    region: str = "",
) -> dict:
    """证据化定性研判：返回条件清单、证据充分度、危险性等级与依据。"""
    historical = historical or {}
    environment = environment or {}
    intent = intent or {}

    conditions = build_conditions(hazard_type, historical, environment, intent)
    sufficiency, sufficiency_reason = _evidence_sufficiency(conditions)
    level, level_reason = _decide_level(conditions, historical)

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
        "method_version": "QUALITATIVE-v0.2",
        "hazard_type": hazard_type,
        "hazard_cn": _cn(hazard_type),
        "region": region,
        "mechanism": MECHANISM.get(hazard_type, ""),
        # 等级（undetermined = 证据不足，不是低风险）
        "risk_level": level,
        "level_reason": level_reason,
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
        "is_mock": False,
        "disclaimer": (
            "定性研判：依据分灾种形成条件清单（逐条带专业依据）、真实历史案例与可用当前环境数据，"
            "按条件组合给出危险性提示；不是数值模型、不是实时预测，未经专业验证前不得用于正式预警发布。"
        ),
    }


__all__ = ["qualitative_assessment"]
