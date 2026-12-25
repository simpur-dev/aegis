"""阶段 19 回归：assess.v1 第二意见的隔离（产品化 P3）。

设计意图保留（因子腿仍是异构第二意见、产出带 mock 标记、只作交叉参考）；
这里钉的是**隔离**：
  · 契约必须自报"第二意见 + 只作参考 + 是否 mock + 定量闸门状态"；
  · 平台边界强制校验：不自报、冒充真实定量却没过闸门、区域/灾种不符 → 一律不作交叉参考；
  · 台账里留得下这些标记（不再只藏在会被丢掉的 data_provenance 里）；
  · 预警素材腿拿到的信封带来源标记。
"""

from __future__ import annotations

from aegis.agents.hazards.contracts import factor_risk_response
from aegis.pipeline.stages import HazardStages


def _payload(**overrides) -> dict:
    base = {
        "hazard_type": "debris_flow",
        "region_code": "540121",
        "risk_level": 3,
        "confidence": 0.45,
        "rationale": "因子引擎",
        "source": "hazard.factor_engine",
        "assessed_by": "assess.factor01",
        "human_review_suggested": True,
        "assessment": {"engine_version": "FACTOR-ENGINE-v0.1"},
        "data_provenance": {"method": "factor_engine_mock", "is_mock": True},
    }
    payload = factor_risk_response({**base, **overrides})
    return payload


# ============================================================
# 契约
# ============================================================


def test_契约自报第二意见与模拟性质():
    payload = _payload()

    assert payload["result_class"] == "heterogeneous_second_opinion"
    assert payload["advisory_only"] is True
    assert payload["is_mock"] is True  # 没填就按 mock：漏填的人不能冒充真实
    assert payload["quantitative_gate"] == {"applied": False, "blocked": False, "reasons": []}


def test_契约如实带出闸门与mock标记():
    payload = _payload(is_mock=False, quantitative_gate={"applied": True, "blocked": False, "reasons": []})

    assert payload["is_mock"] is False
    assert payload["quantitative_gate"]["applied"] is True


# ============================================================
# 平台边界
# ============================================================


def test_不自报第二意见的应答被拒绝():
    payload = _payload()
    payload.pop("result_class")

    assert HazardStages._parse_factor_assessment(payload) is None


def test_声称可作结论的应答被拒绝():
    payload = _payload()
    payload["advisory_only"] = False

    assert HazardStages._parse_factor_assessment(payload) is None


def test_冒充真实定量却没过闸门的应答被拒绝():
    payload = _payload(is_mock=False, quantitative_gate={"applied": False, "blocked": False, "reasons": []})

    assert HazardStages._parse_factor_assessment(payload) is None


def test_闸门拦截中的应答即使自称真实也被拒绝():
    payload = _payload(is_mock=False, quantitative_gate={"applied": True, "blocked": True, "reasons": ["未标定"]})

    assert HazardStages._parse_factor_assessment(payload) is None


def test_通过闸门的真实定量应答可以作第二意见():
    payload = _payload(is_mock=False, quantitative_gate={"applied": True, "blocked": False, "reasons": []})

    parsed = HazardStages._parse_factor_assessment(payload)

    assert parsed is not None
    assert parsed["is_mock"] is False
    assert parsed["advisory_only"] is True


def test_区域或灾种不符的应答被拒绝():
    payload = _payload()

    assert HazardStages._parse_factor_assessment(payload, expected_region="540100") is None
    assert HazardStages._parse_factor_assessment(payload, expected_hazards={"landslide"}) is None
    assert HazardStages._parse_factor_assessment(payload, expected_region="540121", expected_hazards={"debris_flow"}) is not None


def test_台账里留得下隔离标记():
    parsed = HazardStages._parse_factor_assessment(_payload())

    assert parsed is not None
    assert parsed["result_class"] == "heterogeneous_second_opinion"
    assert parsed["advisory_only"] is True
    assert parsed["is_mock"] is True
    assert parsed["quantitative_gate"]["applied"] is False
    assert parsed["data_provenance"]["method"] == "factor_engine_mock"


# ============================================================
# 预警素材腿拿到的信封
# ============================================================


def test_素材腿信封带第二意见与模拟标记():
    from typing import ClassVar

    class _Verdict:
        def as_payload(self):
            return {"hazard_type": "debris_flow", "region_code": "540121", "risk_level": 3}

    class _Result:
        stage_notes: ClassVar[dict] = {
            "assess.factor_risk": {
                "assessment": {"engine_version": "FACTOR-ENGINE-v0.1"},
                "is_mock": True,
            }
        }

    payload = HazardStages._material_risk_result(_Verdict(), _Result())

    assert payload["assessment_source"] == "factor_engine_second_opinion"
    assert payload["second_opinion_only"] is True
    assert payload["assessment_is_mock"] is True
