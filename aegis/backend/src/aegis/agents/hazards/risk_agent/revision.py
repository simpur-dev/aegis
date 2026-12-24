"""返工意见的落实（阶段 18 / 产品化 P0-7）。

【为什么需要】
  现状审计的缺陷：Feedback 说"重跑 Risk"，Manager 就用**同样的输入**盲目重跑一遍——
  返工意见既没进状态、也没进 Risk 的入参，所谓返工等于原地踏步。

【本模块做什么】
  把返工意见变成对风险交付物的**确定性约束**（只收紧、不放宽）：
    · unknown_as_low        决定性条件仍未知时，不得给"低/无风险"；
    · level_exceeds_data    未通过定量准入/方法为 Mock/证据不足时，正式等级收回 undetermined；
    · historical_as_current 只有历史证据、没有当前数据时，据此"成立"的当前条件降为未知；
    · cross_region_as_local 案例口径不是研究区空间口径时，本地史实类条件降为未知；
    · fabricated_reference  引用了目录里不存在的事件编号时，剔除这些引用；
    · evidence_support_issue / advice_factor_mismatch  Risk 自己改不了（如实记为未解决，
      交由下一轮反馈或人工处理）——**不假装已修复**。

  每条意见都要有回执：`revision_response.applied`（改了什么）与
  `revision_response.unresolved`（改不了、为什么），下一轮 Feedback 与最终报告都读它。

【红线】
  · 不新增任何阈值、不重算因子得分、不把未知变成已知；
  · 只在返工意见明确要求时收紧，且每次收紧都写进 level_reason/evidence，可追溯。
"""

from __future__ import annotations

import logging

log = logging.getLogger("aegis.agents.hazards.risk_agent.revision")

_LOW_LEVELS = {"low", "none", "无", "低", "no_risk", "safe"}
_UNDETERMINED = "undetermined"
_UNDETERMINED_SET = {"", "undetermined", "unknown", "未定", "未知", "not_applicable"}

#: 返工意见里 Risk 能自己落实的类别
_ACTIONABLE = {
    "unknown_as_low",
    "level_exceeds_data",
    "historical_as_current",
    "cross_region_as_local",
    "fabricated_reference",
}
#: 明确改不了、必须如实记为未解决的类别
_NOT_ACTIONABLE = {"evidence_support_issue", "advice_factor_mismatch"}

_HISTORY_MARKERS = ("历史", "案例", "目录", "史实")
_HISTORY_DISCLAIMERS = ("非当前", "不是当前", "历史证据", "不代表当前", "不作为当前", "仅供", "仅作")


def _categories(requests: list) -> list[str]:
    categories: list[str] = []
    for request in requests or []:
        if not isinstance(request, dict):
            continue
        for issue in request.get("issues") or []:
            if isinstance(issue, dict) and issue.get("category") and issue["category"] not in categories:
                categories.append(str(issue["category"]))
    return categories


def _has_current_data(data_result: dict) -> bool:
    environment = (data_result or {}).get("environment") or {}
    terrain = (data_result or {}).get("terrain") or {}
    return bool(environment.get("factors")) or bool(environment.get("precipitation")) or bool(terrain.get("available"))


def _append_reason(text: str, note: str) -> str:
    base = str(text or "").strip()
    return f"{base}（{note}）" if base else note


def _recompute_qualitative(result: dict, data_result: dict) -> None:
    """条件被收紧后，重算定性结论（等级/充分度/缺失项），保持自洽。"""
    from aegis.agents.hazards.risk_agent import qualitative as q

    qual = result.get("qualitative") or {}
    conditions = qual.get("conditions") or []
    if not conditions:
        return
    historical = (data_result or {}).get("historical_evidence") or {}
    sufficiency, sufficiency_reason = q._evidence_sufficiency(conditions)
    level, level_reason = q._decide_level(conditions, historical)
    qual["evidence_sufficiency"] = sufficiency
    qual["evidence_sufficiency_label"] = {"sufficient": "证据充分", "partial": "证据一般", "insufficient": "证据不足"}[sufficiency]
    qual["evidence_sufficiency_reason"] = sufficiency_reason
    qual["risk_level"] = level
    qual["level_reason"] = level_reason
    qual["missing_key_data"] = [c.get("label") for c in conditions if c.get("status") == "unknown"]
    qual["decisive_missing"] = [c.get("label") for c in conditions if c.get("role") == "decisive" and c.get("status") == "unknown"]
    result["qualitative"] = qual
    result["evidence_sufficiency"] = sufficiency
    result["evidence_sufficiency_label"] = qual["evidence_sufficiency_label"]
    result["level_reason"] = level_reason
    # 定性路径的 risk_level 就是条件信号；与 qualitative 保持同一口径
    result["risk_level"] = level


def _guard_unknown_as_low(result: dict, applied: list) -> None:
    qual = result.get("qualitative") or {}
    conditions = qual.get("conditions") or []
    unknown_decisive = [c for c in conditions if c.get("role") == "decisive" and c.get("status") == "unknown"]
    if not unknown_decisive:
        return
    changed: list[str] = []
    for field in ("risk_level", "formal_risk_level"):
        if str(result.get(field) or "").strip().lower() in _LOW_LEVELS:
            result[field] = _UNDETERMINED
            changed.append(field)
    if str(qual.get("risk_level") or "").strip().lower() in _LOW_LEVELS:
        qual["risk_level"] = _UNDETERMINED
        result["qualitative"] = qual
        changed.append("qualitative.risk_level")
    professional = result.get("professional_assessment") or {}
    if str(professional.get("risk_level") or "").strip().lower() in _LOW_LEVELS:
        professional["risk_level"] = _UNDETERMINED
        result["professional_assessment"] = professional
        changed.append("professional_assessment.risk_level")
    if changed:
        note = "返工：决定性条件仍未知，不得以低风险代替未知"
        result["level_reason"] = _append_reason(result.get("level_reason", ""), note)
        applied.append(
            {
                "category": "unknown_as_low",
                "action": "等级收回 undetermined",
                "fields": changed,
                "note": note,
            }
        )


def _guard_level_exceeds_data(result: dict, applied: list) -> None:
    professional = result.get("professional_assessment") or {}
    formal = str(result.get("formal_risk_level") or professional.get("risk_level") or "").strip().lower()
    if formal in _UNDETERMINED_SET:
        return
    path = str(result.get("assessment_path") or "").lower()
    gate = result.get("quantitative_gate") or {}
    model_info = result.get("model_info") or {}
    sufficiency = str(
        result.get("evidence_sufficiency") or (result.get("qualitative") or {}).get("evidence_sufficiency") or ""
    ).lower()
    reasons = []
    if "qualitative" in path:
        reasons.append("研判路径为定性")
    if gate and not (gate.get("passed") or gate.get("allowed")):
        reasons.append("定量准入闸门未通过")
    if model_info.get("is_mock") is True:
        reasons.append("方法面为 Mock/未标定")
    if sufficiency in ("insufficient", "partial"):
        reasons.append(f"证据充分度={sufficiency}")
    if not reasons:
        return
    result["formal_risk_level"] = _UNDETERMINED
    if professional:
        professional["risk_level"] = _UNDETERMINED
        result["professional_assessment"] = professional
    note = "返工：数据/方法不足以支撑定级，正式等级收回 undetermined（" + "；".join(reasons) + "）"
    result["level_reason"] = _append_reason(result.get("level_reason", ""), note)
    applied.append({"category": "level_exceeds_data", "action": "正式等级收回 undetermined", "fields": ["formal_risk_level"], "note": note})


def _downgrade_conditions(result: dict, predicate, note: str, category: str, applied: list) -> None:
    qual = result.get("qualitative") or {}
    conditions = qual.get("conditions") or []
    downgraded: list[str] = []
    for condition in conditions:
        if not isinstance(condition, dict) or condition.get("status") != "supported":
            continue
        if not predicate(condition):
            continue
        condition["status"] = "unknown"
        condition["evidence"] = _append_reason(condition.get("evidence", ""), note)
        downgraded.append(condition.get("label") or condition.get("key"))
    if downgraded:
        result["qualitative"] = qual
        applied.append(
            {
                "category": category,
                "action": "条件降为未知",
                "fields": ["qualitative.conditions"],
                "conditions": downgraded[:8],
                "note": note,
            }
        )


def _guard_historical_as_current(result: dict, data_result: dict, applied: list) -> None:
    if _has_current_data(data_result):
        return

    def _offending(condition: dict) -> bool:
        label = str(condition.get("label") or "")
        key = str(condition.get("key") or "")
        if "历史" in label or key.startswith("historical"):
            return False  # 条件本身就是"有无历史案例"，陈述的是过去
        evidence = str(condition.get("evidence") or "")
        if not any(marker in evidence for marker in _HISTORY_MARKERS):
            return False
        return not any(marker in evidence for marker in _HISTORY_DISCLAIMERS)

    _downgrade_conditions(
        result,
        _offending,
        "返工：只有历史证据、无当前数据，不作为当前条件成立",
        "historical_as_current",
        applied,
    )


def _guard_cross_region_as_local(result: dict, data_result: dict, applied: list) -> None:
    historical = (data_result or {}).get("historical_evidence") or {}
    scope = historical.get("region_scope") or {}
    if str(scope.get("mode") or "unspecified") == "spatial":
        return

    def _offending(condition: dict) -> bool:
        label = str(condition.get("label") or "")
        key = str(condition.get("key") or "")
        if not ("历史" in label or key.startswith("historical")):
            return False
        return True

    _downgrade_conditions(
        result,
        _offending,
        f"返工：案例区域口径为『{scope.get('mode') or 'unspecified'}』，不是研究区空间口径，不作为本地史实",
        "cross_region_as_local",
        applied,
    )


def _guard_fabricated_reference(result: dict, data_result: dict, applied: list) -> None:
    qual = result.get("qualitative") or {}
    refs = [str(r) for r in (qual.get("evidence_refs") or [])]
    if not refs:
        return
    known = {str(e.get("event_id")) for e in ((data_result or {}).get("processed_data") or {}).get("events") or [] if isinstance(e, dict) and e.get("event_id")}
    known |= {
        str(c.get("event_id"))
        for c in ((data_result or {}).get("historical_evidence") or {}).get("reference_cases") or []
        if isinstance(c, dict) and c.get("event_id")
    }
    kept = [r for r in refs if not r.startswith("case:") or r.split(":", 1)[-1] in known]
    dropped = [r for r in refs if r not in kept]
    if dropped:
        qual["evidence_refs"] = kept
        result["qualitative"] = qual
        applied.append(
            {
                "category": "fabricated_reference",
                "action": "剔除目录中不存在的事件引用",
                "fields": ["qualitative.evidence_refs"],
                "dropped": dropped[:8],
                "note": "引用无法在本次目录中核实，按返工意见剔除",
            }
        )


def apply_revision_requests(risk_result: dict, revision_requests: list | None, data_result: dict | None = None) -> dict:
    """按返工意见收紧风险交付物，并给出逐条回执（applied / unresolved）。"""
    result = dict(risk_result or {})
    requests = [r for r in (revision_requests or []) if isinstance(r, dict)]
    if not requests:
        return result

    categories = _categories(requests)
    applied: list[dict] = []
    unresolved: list[dict] = []

    qual = result.get("qualitative")
    if isinstance(qual, dict):
        # 只在本模块内部改条件；不改调用方手里的原对象
        qual = {**qual, "conditions": [dict(c) if isinstance(c, dict) else c for c in (qual.get("conditions") or [])]}
        result["qualitative"] = qual

    if "unknown_as_low" in categories:
        _guard_unknown_as_low(result, applied)
    if "level_exceeds_data" in categories:
        _guard_level_exceeds_data(result, applied)
    if "historical_as_current" in categories:
        _guard_historical_as_current(result, data_result or {}, applied)
    if "cross_region_as_local" in categories:
        _guard_cross_region_as_local(result, data_result or {}, applied)
    if "fabricated_reference" in categories:
        _guard_fabricated_reference(result, data_result or {}, applied)

    if any(entry["category"] in {"historical_as_current", "cross_region_as_local"} for entry in applied):
        _recompute_qualitative(result, data_result or {})

    for category in categories:
        if category in _NOT_ACTIONABLE or category not in _ACTIONABLE:
            unresolved.append(
                {
                    "category": category,
                    "reason": (
                        "风险腿无法自行修复（缺的是依据本身或建议挂钩），保持现状并交由下一轮反馈/人工处理"
                        if category in _NOT_ACTIONABLE
                        else "该类别没有对应的确定性约束，未做改动"
                    ),
                }
            )

    result["revision_response"] = {
        "received": len(requests),
        "categories": categories,
        "applied": applied,
        "unresolved": unresolved,
        "note": "返工只收紧不放宽；改不了的问题如实留在 unresolved，不假装已修复。",
    }
    log.info("[Risk/Revision] 收到返工意见 %d 条：落实 %d 项，未解决 %d 项", len(requests), len(applied), len(unresolved))
    return result


__all__ = ["apply_revision_requests"]
