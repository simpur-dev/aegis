"""处置链各阶段的智能体回执解析与校验。"""

from __future__ import annotations

from typing import Any

from aegis.domain.chain import ChainResult
from aegis.domain.messages import TriggerHit


def parse_agent_hits(payload: dict[str, Any], region: str, result: ChainResult) -> list[TriggerHit]:
    """回收感知应答：逐条过 `TriggerHit` 契约；坏载荷与跨区域命中都要在台账上留名。"""
    raw = payload.get("trigger_hits") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        result.degradations.append("感知产出不含 trigger_hits，仅采用本地规则命中")
        return []
    hits: list[TriggerHit] = []
    invalid = 0
    foreign = 0
    for item in raw:
        try:
            hit = TriggerHit.model_validate(item)
        except Exception:
            invalid += 1
            continue
        if hit.region_code != region:
            foreign += 1
            continue
        hits.append(hit)
    if invalid:
        result.degradations.append(f"感知命中 {invalid} 条不合契约，已丢弃")
    if foreign:
        result.degradations.append(f"感知命中 {foreign} 条不属于区域 {region}，已丢弃")
    return hits


def parse_data_quality(payload: dict[str, Any]) -> dict[str, Any] | None:
    """回收证据质量门应答，区分真实零值、缺测和错误类型。"""
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("is_valid"), bool) or not isinstance(payload.get("sufficient"), bool):
        return None
    if not isinstance(payload.get("missing_data", []), list) or isinstance(payload.get("completeness_ratio"), bool):
        return None
    try:
        ratio = float(payload["completeness_ratio"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not 0.0 <= ratio <= 1.0:
        return None
    return {
        "is_valid": bool(payload.get("is_valid")),
        "completeness_ratio": ratio,
        "validation_reason": str(payload.get("validation_reason") or ""),
        "sufficient": bool(payload.get("sufficient")),
        "reason": str(payload.get("reason") or ""),
        "missing_data": payload.get("missing_data", [])[:32],
    }


def parse_factor_assessment(
    payload: dict[str, Any],
    *,
    expected_region: str | None = None,
    expected_hazards: set[str] | None = None,
) -> dict[str, Any] | None:
    """回收因子引擎应答：定级相关的字段缺一不可。

    这条腿的应答**不是** `assess.v1`（它有自己的动作），所以不拿 `AssessResponse`
    去校验——那份 DTO 是主研判的契约，套上来会逼这条腿去扮演另一个角色。

    阶段 19 / P3 的**隔离校验**（不满足就不作交叉参考，宁可少一条参考也不放行）：
      · 必须自报 `result_class=heterogeneous_second_opinion` 且 `advisory_only=True`；
      · 自称**非 mock** 的定量结果必须**通过定量准入闸门**——否则就是拿未标定方法冒充真实模型；
      · 区域与灾种必须与本次请求一致。
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("result_class") != "heterogeneous_second_opinion" or payload.get("advisory_only") is not True:
        return None
    # 阶段 19 / P4：未定级的"占位等级"不是结论，不作交叉参考（不能拿它和主研判比高低）
    if payload.get("level_is_placeholder") is True:
        return None
    gate = payload.get("quantitative_gate")
    gate = gate if isinstance(gate, dict) else {}
    # 声称是真实定量结果：必须真的过了闸门（applied 且未 blocked），否则拒绝
    if payload.get("is_mock") is not True and not (gate.get("applied") is True and gate.get("blocked") is not True):
        return None
    if expected_region is not None and str(payload.get("region_code") or "") != expected_region:
        return None
    if expected_hazards is not None and str(payload.get("hazard_type") or "") not in expected_hazards:
        return None
    for key in ("hazard_type", "region_code", "risk_level", "confidence"):
        if key not in payload:
            return None
    if isinstance(payload["risk_level"], bool) or isinstance(payload["confidence"], bool):
        return None
    try:
        level = int(payload["risk_level"])
        confidence = float(payload["confidence"])
    except (TypeError, ValueError, OverflowError):
        return None
    if not 1 <= level <= 5 or (isinstance(payload["risk_level"], float) and payload["risk_level"] != level):
        return None
    if not 0.0 <= confidence <= 1.0:
        return None
    return {
        "hazard_type": str(payload.get("hazard_type") or ""),
        "region_code": str(payload.get("region_code") or ""),
        "risk_level": level,
        "confidence": confidence,
        "rationale": str(payload.get("rationale") or "")[:1000],
        "source": str(payload.get("source") or ""),
        "assessed_by": str(payload.get("assessed_by") or ""),
        "human_review_suggested": bool(payload.get("human_review_suggested")),
        # 隔离标记随台账一起留痕（不再只藏在 data_provenance 里被丢掉）
        "result_class": str(payload.get("result_class") or ""),
        "advisory_only": bool(payload.get("advisory_only")),
        "is_mock": bool(payload.get("is_mock", True)),
        "quantitative_gate": gate,
        "assessment_outcome": payload.get("assessment_outcome") if isinstance(payload.get("assessment_outcome"), dict) else {},
        "data_provenance": payload.get("data_provenance") if isinstance(payload.get("data_provenance"), dict) else {},
        # 因子信封原样带出：执行段的预警素材腿以 `assessment_status=scored` 为前提，
        # 而这个信封只有因子引擎给得出——它是研判段与执行段之间唯一的桥。
        "assessment": payload.get("assessment") if isinstance(payload.get("assessment"), dict) else {},
    }


def parse_warn_content(payload: dict[str, Any]) -> dict[str, Any] | None:
    """回收预警素材应答。

    **只认素材**：应答里没有"已发布"、没有通道回执、没有官方等级——发布权在平台
    执行内环，触达证据只认平台交付腿的真回执（铁律 7）。这里若读到这些字段，说明
    契约被改了，宁可弃用整份素材。
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("content_only") is not True:
        return None
    if any(not isinstance(payload.get(key, []), list) for key in ("suggested_actions", "based_on")):
        return None
    for banned in ("alert_status", "official_grade", "channel_results"):
        if payload.get(banned):
            return None
    return {
        "explanation_text": str(payload.get("explanation_text") or "")[:2000],
        "suggested_actions": payload.get("suggested_actions", [])[:16],
        "cap_xml": str(payload.get("cap_xml") or "")[:20000],
        "cap_dict": payload.get("cap_dict") if isinstance(payload.get("cap_dict"), dict) else {},
        "based_on": payload.get("based_on", [])[:16],
        "warning_level": str(payload.get("warning_level") or "")[:32],
        "target_region": str(payload.get("target_region") or "")[:64],
        "is_mock": bool(payload.get("is_mock")),
    }


def parse_agent_feedback(payload: dict[str, Any]) -> dict[str, Any] | None:
    """只收契约内的字段；效果分不是 0—1 的数就整份弃用（宁可没有归因，不要编一个）。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("unreached_audiences", []), list):
        return None
    text = payload.get("attribution")
    if not isinstance(text, str) or not text.strip() or isinstance(payload.get("effect_score"), bool):
        return None
    try:
        score = float(payload["effect_score"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not 0.0 <= score <= 1.0:
        return None
    return {
        "effect_score": round(score, 3),
        "attribution": text[:500],
        "unreached_audiences": [str(item) for item in payload.get("unreached_audiences", [])[:16]],
        "lag_stage": str(payload.get("lag_stage", ""))[:120],
        "threshold_suggestion": str(payload.get("threshold_suggestion", ""))[:500],
        "suggestion_status": str(payload.get("suggestion_status", "none")),
        "decided_by": str(payload.get("decided_by", "local")),
    }
