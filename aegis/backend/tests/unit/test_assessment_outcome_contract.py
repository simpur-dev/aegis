"""阶段 19 回归：undetermined 状态契约（产品化 P4）。

钉住三件事：
  · 五个状态分得清（无明显风险证据 / 证据不足 / 数据不可用 / 研判失败 / 尚未研判）；
  · `unknown` / `undetermined` **永远不**被解释成低风险或无风险；
  · 后端 → 契约 → 平台边界 → 报告文档，走的是同一套口径。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.assessment_outcome import (
    ASSESSED,
    ASSESSMENT_FAILED,
    DATA_UNAVAILABLE,
    INSUFFICIENT_EVIDENCE,
    NO_RISK_EVIDENCE,
    NOT_ASSESSED,
    OUTCOME_LABELS,
    derive_outcome,
    is_undetermined,
)
from aegis.agents.hazards.contracts import factor_risk_response
from aegis.pipeline.stages import HazardStages


def _risk(**overrides) -> dict:
    base = {
        "status": "success",
        "hazard_type": "landslide",
        "formal_risk_level": "undetermined",
        "risk_level": "undetermined",
        "qualitative": {"risk_level": "undetermined", "conditions": [], "decisive_missing": ["当前降雨触发"]},
    }
    base.update(overrides)
    return base


# ============================================================
# 五个状态
# ============================================================


def test_尚未完成研判():
    outcome = derive_outcome({}, {})

    assert outcome["outcome"] == NOT_ASSESSED
    assert outcome["has_level"] is False
    assert outcome["is_low_risk"] is False


def test_证据不足无法判断():
    outcome = derive_outcome(_risk(), {"processed_data": {"data_source": "historical_catalog"}})

    assert outcome["outcome"] == INSUFFICIENT_EVIDENCE
    assert "当前降雨触发" in outcome["reason"]
    assert outcome["is_low_risk"] is False


def test_数据不可用与证据不足要分清():
    unresolved = derive_outcome(_risk(), {"processed_data": {"data_source": "region_unresolved"}})
    missing = derive_outcome(_risk(), {"processed_data": {"data_source": "catalog_missing"}})
    failed_leg = derive_outcome(_risk(), {"status": "failed"})

    assert unresolved["outcome"] == DATA_UNAVAILABLE
    assert missing["outcome"] == DATA_UNAVAILABLE
    assert failed_leg["outcome"] == DATA_UNAVAILABLE


def test_研判失败():
    outcome = derive_outcome(_risk(status="failed", error_message="内部异常"))

    assert outcome["outcome"] == ASSESSMENT_FAILED


def test_已判断为无明显风险证据不等于无风险():
    risk = _risk(formal_risk_level="low", risk_level="low")
    risk["qualitative"]["risk_level"] = "low"

    outcome = derive_outcome(risk)

    assert outcome["outcome"] == NO_RISK_EVIDENCE
    assert "不等于无风险" in outcome["label"]
    assert outcome["is_low_risk"] is False


def test_定性研判已给出条件信号时不算证据不足():
    """正式等级未定级（无标定定量模型），但定性研判**已经给出结论**——不能标成"证据不足"。"""
    risk = _risk(formal_risk_level="undetermined", risk_level="medium")
    risk["qualitative"]["risk_level"] = "medium"
    risk["qualitative"]["level_reason"] = "决定性条件全部具备"

    outcome = derive_outcome(risk, {"processed_data": {"data_source": "historical_catalog"}})

    assert outcome["outcome"] == ASSESSED
    # 面向使用者的文案用中文等级，不出现英文档位
    assert "中等" in outcome["reason"]
    assert "medium" not in outcome["reason"]
    assert "不得当作正式风险等级" in outcome["reason"]
    assert outcome["is_low_risk"] is False


def test_定性信号为低时是_已判断为无明显风险证据():
    risk = _risk(formal_risk_level="undetermined", risk_level="low")
    risk["qualitative"]["risk_level"] = "low"

    outcome = derive_outcome(risk)

    assert outcome["outcome"] == NO_RISK_EVIDENCE
    assert "不等于无风险" in outcome["label"]


def test_正常研判():
    risk = _risk(formal_risk_level="medium", risk_level="medium")
    risk["qualitative"]["risk_level"] = "medium"

    assert derive_outcome(risk)["outcome"] == ASSESSED


# ============================================================
# 未知永不当低
# ============================================================


@pytest.mark.parametrize("level", ["", "undetermined", "unknown", "未定", "未知", None])
def test_未定级一律不是低风险(level):
    risk = _risk(formal_risk_level=level, risk_level=level)
    risk["qualitative"]["risk_level"] = level

    outcome = derive_outcome(risk)

    assert outcome["outcome"] in {INSUFFICIENT_EVIDENCE, DATA_UNAVAILABLE, NOT_ASSESSED}
    assert outcome["is_low_risk"] is False
    assert "低" not in outcome["label"] or "不等于无风险" in outcome["label"]


def test_is_undetermined口径():
    assert is_undetermined("undetermined") and is_undetermined("unknown") and is_undetermined(None)
    assert not is_undetermined("low") and not is_undetermined("medium")


def test_五个状态都有中文文案():
    for outcome in (NO_RISK_EVIDENCE, INSUFFICIENT_EVIDENCE, DATA_UNAVAILABLE, ASSESSMENT_FAILED, NOT_ASSESSED):
        assert OUTCOME_LABELS[outcome]


# ============================================================
# 契约与平台边界
# ============================================================


def test_契约带结论状态与占位标记():
    payload = factor_risk_response(
        {
            "hazard_type": "landslide",
            "region_code": "540121",
            "risk_level": 5,
            "confidence": 0.3,
            "assessment_outcome": derive_outcome(_risk()),
            "level_is_placeholder": True,
        }
    )

    assert payload["assessment_outcome"]["outcome"] == INSUFFICIENT_EVIDENCE
    assert payload["level_is_placeholder"] is True


def test_占位等级不作交叉参考():
    payload = factor_risk_response(
        {
            "hazard_type": "landslide",
            "region_code": "540121",
            "risk_level": 5,
            "confidence": 0.3,
            "level_is_placeholder": True,
        }
    )

    assert HazardStages._parse_factor_assessment(payload) is None


def test_非占位等级仍可作第二意见():
    payload = factor_risk_response(
        {"hazard_type": "landslide", "region_code": "540121", "risk_level": 3, "confidence": 0.4, "is_mock": True}
    )

    parsed = HazardStages._parse_factor_assessment(payload)

    assert parsed is not None
    assert parsed["assessment_outcome"] == {}


# ============================================================
# 报告文档
# ============================================================


def test_报告文档带结论状态():
    from aegis.agents.hazards.manager_agent.report_document import build_report_document

    state = {
        "event_id": "EVT-OUTCOME",
        "hazard_type": "landslide",
        "region": "波密",
        "user_request": "研究",
        "agent_status": {},
        "data_result": {"processed_data": {"data_source": "historical_catalog"}},
        "risk_result": _risk(),
    }
    report = {
        "event_id": "EVT-OUTCOME",
        "hazard_type": "landslide",
        "task_status": "completed",
        "evidence_summary": {"formal_risk_level": "undetermined", "conditions": []},
    }

    document = build_report_document(state, report)
    section = next(item for item in document["sections"] if item["id"] == "hazard_assessment")

    assert section["assessment_outcome"]["outcome"] == INSUFFICIENT_EVIDENCE
    assert section["assessment_outcome"]["is_low_risk"] is False
