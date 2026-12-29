"""五段链上的坏回执需逐段降级，不能伪装成有效结论。"""

import pytest

from aegis.pipeline.stages import HazardStages


@pytest.mark.parametrize("bad", [{"is_valid": "false"}, {"missing_data": 1}, {"completeness_ratio": None}, {"completeness_ratio": False}])
def test_quality_gate_does_not_coerce_missing_or_malformed_to_zero(bad):
    payload = {"is_valid": False, "sufficient": False, "completeness_ratio": 0}
    assert HazardStages._parse_data_quality(payload)["completeness_ratio"] == 0
    assert HazardStages._parse_data_quality({**payload, **bad}) is None


@pytest.mark.parametrize("bad", [{"effect_score": True}, {"unreached_audiences": "all"}, {"attribution": None}])
def test_feedback_requires_attribution_and_real_score(bad):
    payload = {"effect_score": 0, "attribution": "尚未触达"}
    assert HazardStages._parse_agent_feedback(payload)["effect_score"] == 0
    assert HazardStages._parse_agent_feedback({**payload, **bad}) is None


@pytest.mark.parametrize("bad", [{"suggested_actions": 1}, {"content_only": "false"}, {"based_on": "xyz"}])
def test_malformed_warning_material_is_rejected(bad):
    assert HazardStages._parse_warn_content({"content_only": True, **bad}) is None


@pytest.mark.parametrize("level", [True, 1.9, float("inf")])
def test_factor_level_is_not_rounded_to_a_valid_class(level):
    payload = {
        "result_class": "heterogeneous_second_opinion",
        "hazard_type": "landslide",
        "region_code": "540121",
        "advisory_only": True,
        "is_mock": True,
        "risk_level": level,
        "confidence": 0.9,
    }
    assert HazardStages._parse_factor_assessment(payload) is None
