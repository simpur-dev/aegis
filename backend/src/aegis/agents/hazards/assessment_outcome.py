"""研判结论的**状态契约**（阶段 19 / P4）。

【为什么】
  `undetermined`（未定级）在不同地方被读成不同的东西：有的把它映射成平台 `RiskLevel.NONE`
  （=无风险），有的直接抛"档位无法映射"，前端有的直接渲染原始值。
  结果是同一个"证据不足"可能显示成"无风险"或"失败"。

【五个状态，必须分清】
  · `no_significant_risk_evidence` 已判断为无明显风险证据（决定性条件被证据否定；**不等于无风险**）
  · `insufficient_evidence`        证据不足，无法判断（缺数据/缺可核验判据）
  · `data_unavailable`             数据不可用（区域无法定位、目录缺失、整条取数腿没跑成）
  · `assessment_failed`            研判失败（执行异常/内部验证不通过）
  · `not_assessed`                 尚未完成研判（还没跑到 Risk，或这条腿被跳过）
  另有 `assessed` 表示给出了可读的研判结论（有等级或条件信号）。

【红线】
  `unknown` / `undetermined` **永远不等于低风险或无风险**：它们只会落到
  `insufficient_evidence` / `data_unavailable` / `not_assessed`。
"""

from __future__ import annotations

from typing import Any

NO_RISK_EVIDENCE = "no_significant_risk_evidence"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"
DATA_UNAVAILABLE = "data_unavailable"
ASSESSMENT_FAILED = "assessment_failed"
NOT_ASSESSED = "not_assessed"
ASSESSED = "assessed"

OUTCOME_LABELS: dict[str, str] = {
    NO_RISK_EVIDENCE: "已判断为无明显风险证据（不等于无风险）",
    INSUFFICIENT_EVIDENCE: "证据不足，无法判断",
    DATA_UNAVAILABLE: "数据不可用",
    ASSESSMENT_FAILED: "研判失败",
    NOT_ASSESSED: "尚未完成研判",
    ASSESSED: "已给出研判结论",
}

#: 正式等级里表示"没有定级"的取值
UNDETERMINED_LEVELS = {"", "undetermined", "unknown", "未定", "未知", "not_applicable"}
#: 表示"低/无"的取值（只有真被判为低时才允许出现）
LOW_LEVELS = {"low", "none", "无", "低", "no_risk", "safe"}

#: 取数腿自报"数据不可用"的来源
_DATA_UNAVAILABLE_SOURCES = {"region_unresolved", "catalog_missing", "mock"}


def is_undetermined(level: Any) -> bool:
    return str(level or "").strip().lower() in UNDETERMINED_LEVELS


def derive_outcome(risk_result: dict | None, data_result: dict | None = None) -> dict:
    """由风险交付物（与取数交付物）推出结论状态；只读，不改任何输入。"""
    risk = risk_result or {}
    if not risk:
        return _out(NOT_ASSESSED, "没有风险研判交付物（未跑到 Risk 或该腿被跳过）")

    status = str(risk.get("status") or "").strip().lower()
    if status == "failed":
        return _out(ASSESSMENT_FAILED, str(risk.get("error_message") or risk.get("reasoning") or "风险研判失败")[:200])
    if status == "insufficient_data":
        return _out(DATA_UNAVAILABLE, _data_reason(data_result) or "数据不足以支撑研判")

    professional = risk.get("professional_assessment") or {}
    formal = str(risk.get("formal_risk_level") or professional.get("risk_level") or "").strip()
    qualitative = risk.get("qualitative") or {}
    signal = str(qualitative.get("risk_level") or risk.get("risk_level") or "").strip()

    if is_undetermined(formal):
        # 数据侧整体不可用时，缺的是数据而不是"证据不够"——两者要分清
        reason = _data_reason(data_result)
        if reason:
            return _out(DATA_UNAVAILABLE, reason)
        # 定性研判**已经给出条件信号**时，这不是"证据不足"：
        # 决定性条件有真实数据支撑、研判给出了结论，只是**正式等级**因为没有标定过的
        # 定量模型而保持未定级。把这种情况也标成"证据不足"会把真实结论抹掉。
        if signal and not is_undetermined(signal):
            if signal.strip().lower() in LOW_LEVELS:
                return _out(
                    NO_RISK_EVIDENCE,
                    "决定性条件被现有证据否定（定性条件信号=low；正式等级因无标定定量模型保持未定级）",
                )
            user_note = _user_note(risk)
            signal_cn = {"low": "低", "medium": "中等", "high": "高"}.get(signal.strip().lower(), signal)
            return _out(
                ASSESSED,
                f"定性研判给出条件信号「{signal_cn}」（决定性条件有数据支撑）{user_note}；"
                "正式等级因没有标定过的定量模型仍保持未定级，不得当作正式风险等级",
            )
        decisive_missing = qualitative.get("decisive_missing") or []
        detail = "；".join(str(item) for item in decisive_missing[:5]) if decisive_missing else ""
        return _out(
            INSUFFICIENT_EVIDENCE,
            ("决定性条件缺数据或缺可核验判据" + (f"：{detail}" if detail else "")),
        )

    # 有正式等级：区分"判为低"与"正常研判"
    if formal.strip().lower() in LOW_LEVELS or signal.strip().lower() in LOW_LEVELS:
        return _out(NO_RISK_EVIDENCE, "决定性条件被现有证据否定（不等于无风险）")
    return _out(ASSESSED, str(risk.get("level_reason") or qualitative.get("level_reason") or "")[:200])


def _user_note(risk: dict) -> str:
    """结论是否建立在用户提供的数据上（模拟数据必须明示）。"""
    user = ((risk or {}).get("qualitative") or {}).get("user_provided") or {}
    if not user.get("provided"):
        return ""
    if user.get("is_simulated"):
        return "；依据含**用户提供的模拟/构造数据**，不代表真实观测，需以实测复核"
    return "；依据含用户提供的数据（未经平台核验）"


def _data_reason(data_result: dict | None) -> str:
    if not data_result:
        return ""
    processed = data_result.get("processed_data") or {}
    source = str(processed.get("data_source") or "")
    if source == "region_unresolved":
        return "研究区域无法定位，未产出本地证据"
    if source == "catalog_missing":
        return "历史目录文件缺失"
    if str(data_result.get("status") or "") == "failed":
        return "取数腿失败"
    return ""


def _out(outcome: str, reason: str) -> dict:
    return {
        "outcome": outcome,
        "label": OUTCOME_LABELS.get(outcome, outcome),
        "reason": reason,
        # 明确回答"这是不是低风险"——五态里只有 no_significant_risk_evidence 接近，
        # 且它自己带着"不等于无风险"的说明
        "is_low_risk": False,
        "has_level": outcome in {ASSESSED, NO_RISK_EVIDENCE},
    }


__all__ = [
    "ASSESSED",
    "ASSESSMENT_FAILED",
    "DATA_UNAVAILABLE",
    "INSUFFICIENT_EVIDENCE",
    "LOW_LEVELS",
    "NOT_ASSESSED",
    "NO_RISK_EVIDENCE",
    "OUTCOME_LABELS",
    "UNDETERMINED_LEVELS",
    "derive_outcome",
    "is_undetermined",
]
