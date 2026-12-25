"""阶段 18 回归：返工意见真的进到 Risk（产品化 P0-7）。

覆盖：
  - 返工意见变成对交付物的**确定性约束**（只收紧、不放宽）；
  - 改不了的问题如实留在 `revision_response.unresolved`，不假装已修复；
  - 意见确实随调度下发到 Risk（本地接法与总线载荷都带）；
  - feedback_review 会把"为什么返工"写成发给具体环节的意见。
"""

from __future__ import annotations

from aegis.agents.hazards.manager_agent import dispatcher
from aegis.agents.hazards.manager_agent.nodes.feedback_review_node import feedback_review_node
from aegis.agents.hazards.manager_agent.state import AGENT_RISK
from aegis.agents.hazards.risk_agent.revision import apply_revision_requests


def _condition(key="rainfall", label="当前降雨触发", role="decisive", status="supported", evidence="降雨读数 12 mm/h", basis="Caine 1980"):
    return {"key": key, "label": label, "role": role, "status": status, "evidence": evidence, "criterion_basis": basis}


def _risk(conditions, **extra) -> dict:
    qualitative = {
        "conditions": conditions,
        "basis": [],
        "risk_level": "undetermined",
        "level_reason": "",
        "evidence_sufficiency": "partial",
        "evidence_refs": [],
    }
    risk = {
        "status": "success",
        "hazard_type": "landslide",
        "assessment_path": "qualitative",
        "formal_risk_level": "undetermined",
        "risk_level": "undetermined",
        "qualitative": qualitative,
        "professional_assessment": {"risk_level": "undetermined"},
        "model_info": {"is_mock": False},
        "assessment": {},
    }
    risk.update(extra)
    return risk


def _request(category: str, agent: str = "risk_agent") -> list:
    return [{"target": agent, "loop": 1, "issues": [{"category": category, "severity": "major", "description": "示例", "evidence": []}]}]


# ============================================================
# 约束：只收紧
# ============================================================


def test_没有返工意见时不动交付物():
    risk = _risk([_condition()])

    result = apply_revision_requests(risk, None)

    assert result is risk or result == risk
    assert "revision_response" not in result


def test_未知不得当低被收紧():
    risk = _risk([_condition(status="unknown", evidence="缺少降雨观测")], risk_level="low", formal_risk_level="low")
    risk["qualitative"]["risk_level"] = "low"

    result = apply_revision_requests(risk, _request("unknown_as_low"))

    assert result["risk_level"] == "undetermined"
    assert result["formal_risk_level"] == "undetermined"
    assert result["qualitative"]["risk_level"] == "undetermined"
    assert any(item["category"] == "unknown_as_low" for item in result["revision_response"]["applied"])
    assert "不得以低风险代替未知" in result["level_reason"]


def test_超出数据支撑的正式等级被收回():
    risk = _risk([_condition()], formal_risk_level="medium")
    risk["professional_assessment"]["risk_level"] = "medium"

    result = apply_revision_requests(risk, _request("level_exceeds_data"))

    assert result["formal_risk_level"] == "undetermined"
    assert result["professional_assessment"]["risk_level"] == "undetermined"
    assert any(item["category"] == "level_exceeds_data" for item in result["revision_response"]["applied"])


def test_历史当现状的条件被降为未知并重算结论():
    risk = _risk(
        [
            _condition(key="slope", label="坡度条件", role="supporting", evidence="历史案例中 3/3 条发生在同类坡度"),
            _condition(key="rainfall", label="当前降雨触发", role="decisive", status="unknown", evidence="缺少降雨观测"),
        ]
    )
    risk["qualitative"]["risk_level"] = "medium"
    data = {"environment": {"factors": {}}, "terrain": {"available": False}, "historical_evidence": {"region_scope": {"mode": "spatial"}}}

    result = apply_revision_requests(risk, _request("historical_as_current"), data)

    conditions = {c["key"]: c for c in result["qualitative"]["conditions"]}
    assert conditions["slope"]["status"] == "unknown"
    assert "返工" in conditions["slope"]["evidence"]
    # 重算后不得因为"降级前的旧等级"继续给中等
    assert result["qualitative"]["risk_level"] == "undetermined"
    assert result["revision_response"]["applied"]


def test_非空间口径的本地史实被降为未知():
    risk = _risk([_condition(key="historical", label="本区历史滑坡", role="supporting", evidence="该区域有 22 条历史案例")])
    data = {"historical_evidence": {"region_scope": {"mode": "text"}, "case_count": 22}}

    result = apply_revision_requests(risk, _request("cross_region_as_local"), data)

    condition = result["qualitative"]["conditions"][0]
    assert condition["status"] == "unknown"
    assert "不是研究区空间口径" in condition["evidence"]


def test_目录里不存在的事件引用被剔除():
    risk = _risk([_condition()])
    risk["qualitative"]["evidence_refs"] = ["case:E-1", "case:GHOST-9"]
    data = {"processed_data": {"events": [{"event_id": "E-1"}]}}

    result = apply_revision_requests(risk, _request("fabricated_reference"), data)

    assert result["qualitative"]["evidence_refs"] == ["case:E-1"]
    assert any(item["category"] == "fabricated_reference" for item in result["revision_response"]["applied"])


def test_改不了的问题如实记为未解决():
    risk = _risk([_condition()])

    result = apply_revision_requests(risk, _request("evidence_support_issue"))

    unresolved = result["revision_response"]["unresolved"]
    assert unresolved and unresolved[0]["category"] == "evidence_support_issue"
    assert result["revision_response"]["applied"] == []


def test_收紧不会放宽已经保守的结论():
    risk = _risk([_condition(status="not_supported", evidence="降雨读数 0 mm/h")], risk_level="low")
    risk["qualitative"]["risk_level"] = "low"

    result = apply_revision_requests(risk, _request("unknown_as_low"))

    # 没有未知决定性条件时不动它（只收紧，不改写已成立的否定证据）
    assert result["risk_level"] == "low"
    assert result["revision_response"]["applied"] == []


# ============================================================
# 意见确实下发到 Risk
# ============================================================


def test_调度器把发给风险腿的意见传下去(monkeypatch):
    captured: dict = {}

    def _fake_legacy(task, data_result, hazard_type, **kwargs):
        captured.update(kwargs)
        return {"status": "success", "hazard_type": hazard_type}

    import aegis.agents.hazards.risk_agent.legacy as legacy

    monkeypatch.setattr(legacy, "run_risk_agent_legacy", _fake_legacy)

    state = {
        "hazard_type": "landslide",
        "data_result": {},
        "revision_requests": [
            {"target": AGENT_RISK, "loop": 1, "issues": [{"category": "unknown_as_low"}]},
            {"target": "data_agent", "loop": 1, "issues": [{"category": "fabricated_reference"}]},
        ],
    }
    dispatcher.run_risk(state)

    assert captured["revision_requests"] == [{"target": AGENT_RISK, "loop": 1, "issues": [{"category": "unknown_as_low"}]}]


def test_总线载荷也带返工意见():
    state = {
        "hazard_type": "landslide",
        "region": "波密",
        "data_result": {},
        "revision_requests": [{"target": AGENT_RISK, "loop": 1, "issues": [{"category": "level_exceeds_data"}]}],
    }

    _capability, _action, payload = dispatcher.bus_request_for(AGENT_RISK, state)

    assert payload["revision_requests"][0]["target"] == AGENT_RISK


# ============================================================
# feedback_review 生成返工意见
# ============================================================


def test_反馈复核把问题写成发给具体环节的返工意见():
    state = {
        "feedback_result": {
            "status": "issues_found",
            "feedback_items": [
                {
                    "category": "unknown_as_low",
                    "agent": "risk",
                    "severity": "critical",
                    "description": "未知当低",
                    "evidence": ["x"],
                    "confidence": 0.95,
                },
                {
                    "category": "advice_factor_mismatch",
                    "agent": "manager",
                    "severity": "minor",
                    "description": "建议未挂钩",
                    "evidence": [],
                    "confidence": 0.8,
                },
                {
                    "category": "data_quality_issue",
                    "agent": "data",
                    "severity": "info",
                    "description": "提示",
                    "evidence": [],
                    "confidence": 0.9,
                },
            ],
            "manager_actions": [
                {"agent": "risk", "recommended_action": "rerun_suggested", "evidence_high_confidence": True},
            ],
        },
        "execution_plan": ["data_agent", "research_agent", "risk_agent", "feedback_agent"],
        "completed_agents": ["data_agent", "research_agent", "risk_agent", "feedback_agent"],
        "agent_status": {},
        "retry_counts": {},
        "feedback_loop_count": 0,
        "feedback_decisions": [],
        "data_result": {"status": "success"},
        "risk_result": {"status": "success"},
    }

    updates = feedback_review_node(state)

    requests = updates["revision_requests"]
    targets = {request["target"] for request in requests}
    assert "risk_agent" in targets
    assert "manager" in targets  # 建议类问题归属编排层（不是一条腿，按原名保留）
    assert all(request["issues"] for request in requests)
    # info 级提示不进返工意见
    assert all(issue["category"] != "data_quality_issue" for request in requests for issue in request["issues"])
    assert updates["rerun_plan"][0] == AGENT_RISK


def test_反馈通过时不生成返工意见():
    state = {"feedback_result": {"status": "no_issues", "feedback_items": []}, "feedback_decisions": []}

    updates = feedback_review_node(state)

    assert "revision_requests" not in updates
