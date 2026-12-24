"""阶段 5 回归：定量准入机制化（可核验的四项检查 + 引擎门控）。

覆盖：
  - 准入四条件（算法参数 / 已标定 / 已验证且有数据集与指标 / 输入齐备）缺一即 not_ready；
  - 注册表与模拟侧候选模型同源（方法 id 不漂移）；
  - 闭环路径显式传 quantitative_ready / method_ready，未通过时**不跑 MOCK 因子引擎**；
  - 平台 assess.v1 路径不传门控键时保持既有行为（回归护栏）；
  - professional 输出准入明细，且不改变"正式等级 undetermined"的口径。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.risk_agent.calibration_registry import (
    METHODS,
    QuantitativeMethod,
    method_readiness,
)
from aegis.agents.hazards.risk_agent.nodes.risk_assess_node import risk_assess_node
from aegis.agents.hazards.risk_agent.professional import build_professional_assessment

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


# ============================================================
# 准入检查
# ============================================================


def test_五类灾害当前均未通过准入():
    for hazard in HAZARDS:
        readiness = method_readiness(hazard, available_indicators=["DEM", "rainfall_time_series"])
        assert readiness["ready"] is False, hazard
        assert readiness["reasons"], f"{hazard} 必须给出具体未通过原因"
        assert readiness["methods"], f"{hazard} 必须登记候选方法"
        for method in readiness["methods"]:
            assert method["blockers"], "每个候选方法都必须写明缺什么"


def test_准入四条件缺一不可():
    ready_method = QuantitativeMethod(
        method_id="demo",
        name="演示方法",
        algorithm="演示算法",
        required_inputs=("DEM",),
        required_parameters=("c",),
        calibration_status="calibrated",
        validation_status="validated",
        validation_dataset="某验证集",
        validation_metrics={"auc": 0.8},
    )
    assert ready_method.blockers({"DEM"}) == []

    uncalibrated = QuantitativeMethod(**{**ready_method.__dict__, "calibration_status": "not_calibrated"})
    assert any("标定" in blocker for blocker in uncalibrated.blockers({"DEM"}))

    unvalidated = QuantitativeMethod(**{**ready_method.__dict__, "validation_status": "not_validated_in_project"})
    assert any("验证" in blocker for blocker in unvalidated.blockers({"DEM"}))

    no_dataset = QuantitativeMethod(**{**ready_method.__dict__, "validation_dataset": ""})
    assert any("验证数据集" in blocker for blocker in no_dataset.blockers({"DEM"}))

    no_metrics = QuantitativeMethod(**{**ready_method.__dict__, "validation_metrics": {}})
    assert any("验证指标" in blocker for blocker in no_metrics.blockers({"DEM"}))

    missing_input = ready_method.blockers(set())
    assert any("缺输入数据" in blocker for blocker in missing_input)


def test_注册表与模拟侧候选模型同源():
    """方法 id 必须与 simulation_agent/professional.py:MODEL_REGISTRY 一致，防止两处漂移。"""
    from aegis.agents.hazards.simulation_agent.professional import MODEL_REGISTRY

    for hazard in HAZARDS:
        registry_ids = {item["model_id"] for item in MODEL_REGISTRY.get(hazard, [])}
        ours = {method.method_id for method in METHODS.get(hazard, ())}
        assert ours == registry_ids, (hazard, ours, registry_ids)


def test_未知灾种不编造方法():
    readiness = method_readiness("earthquake")
    assert readiness["ready"] is False
    assert readiness["methods"] == []
    assert readiness["reasons"]


# ============================================================
# professional 输出
# ============================================================


def test_professional输出准入明细():
    result = build_professional_assessment("debris_flow", region="波密", context={}, qualitative={})

    admission = result["quantitative"]["admission"]
    assert admission["ready"] is False
    assert admission["methods"]
    assert result["quantitative"]["method_ready"] is False
    assert result["risk_level"] == "undetermined"
    assert "准入未通过" in result["quantitative"]["reason"]


# ============================================================
# 引擎门控
# ============================================================


def _state(**overrides) -> dict:
    base = {
        "task": "t",
        "hazard_type": "debris_flow",
        "region_code": "波密",
        "observations": [
            {"factor": "rainfall_mm_h", "samples": 2, "observed_at": "2026-12-20T00:00:00Z", "max_value": 30.0}
        ],
        "data_provenance": {"data_kind": "reported", "is_mock": False},
        "historical_evidence": {"case_count": 1, "trigger_profile": {"rainfall": 1}},
        "environment": {"factors": {"rainfall_mm_h": 30.0}},
        "terrain": {"available": False},
        "danger_zones": {},
        "research_intent": {},
    }
    base.update(overrides)
    return base


def test_无监测因子时不跑引擎(monkeypatch):
    from aegis.agents.hazards.risk_agent.tools import hazard_risk_registry

    profile = hazard_risk_registry.get_hazard_risk_profile("debris_flow")

    def boom(*args, **kwargs):
        raise AssertionError("门控拦下时不得调用因子引擎")

    monkeypatch.setitem(hazard_risk_registry.HAZARD_RISK_PROFILES["debris_flow"], "assessment_tool", boom)
    out = risk_assess_node(_state(quantitative_ready=False))

    assert out["risk_result"]["assessment_path"] == "qualitative"
    gate = out["risk_result"]["quantitative_gate"]
    assert gate["blocked"] is True
    assert any("真实监测因子" in reason for reason in gate["reasons"])
    assert any("定量引擎未运行" in item for item in out["risk_result"]["qualitative"]["uncertainties"])


def test_方法未通过准入时不跑引擎(monkeypatch):
    from aegis.agents.hazards.risk_agent.tools import hazard_risk_registry

    def boom(*args, **kwargs):
        raise AssertionError("未通过准入时不得调用因子引擎")

    monkeypatch.setitem(hazard_risk_registry.HAZARD_RISK_PROFILES["debris_flow"], "assessment_tool", boom)
    out = risk_assess_node(_state(quantitative_ready=True, method_ready=False))

    assert out["risk_result"]["assessment_path"] == "qualitative"
    assert any("准入" in reason for reason in out["risk_result"]["quantitative_gate"]["reasons"])


def test_平台路径不传门控键时保持既有行为():
    """回归护栏：assess.v1 路径（不传门控键）仍会调用因子引擎。"""
    out = risk_assess_node(_state())

    # 引擎被调用 → 产出因子信封（本次因缺必需因子判 insufficient_data，随后按既有逻辑降级定性）
    assert out.get("calculation_result"), "平台路径应保持既有引擎行为"
    assert out["calculation_result"].get("engine_version"), "必须是因子引擎的信封"
    gate = out["risk_result"].get("quantitative_gate") or {}
    assert gate.get("blocked") is False, "平台路径不得被闭环门控拦截"


def test_legacy把准入结论传下去():
    from aegis.agents.hazards.risk_agent.legacy import run_risk_agent_legacy

    data_result = {
        "processed_data": {"events": [], "data_source": "historical_catalog", "is_mock": False},
        "historical_evidence": {"case_count": 0},
        "environment": {"factors": {}, "precipitation": {}},
        "terrain": {"available": False},
        "danger_zones": {},
        "research_intent": {},
        "quantitative_ready": False,
    }
    result = run_risk_agent_legacy("评估", data_result, hazard_type="debris_flow")

    gate = result.get("quantitative_gate") or {}
    assert gate.get("blocked") is True
    assert result.get("assessment_path") == "qualitative"
