"""阶段 18 回归：Feedback 的证据核查（产品化 P0-6）。

覆盖七项核查各自的**阳性**用例（该报的问题必须报出来）与一条**阴性**用例
（干净的交付物不得被误报），以及"证据核查确实接进了 Feedback 腿"。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.feedback_agent.tools.evidence_audit import (
    CATEGORY_ADVICE_FACTOR,
    CATEGORY_CROSS_REGION_AS_LOCAL,
    CATEGORY_EVIDENCE_SUPPORT,
    CATEGORY_FABRICATED_REFERENCE,
    CATEGORY_HISTORICAL_AS_CURRENT,
    CATEGORY_LEVEL_EXCEEDS_DATA,
    CATEGORY_UNKNOWN_AS_LOW,
    run_evidence_checks,
)


class _Seq:
    def __init__(self) -> None:
        self.n = 0

    def __call__(self) -> int:
        self.n += 1
        return self.n


def _audit(**kwargs) -> list[dict]:
    issues: list[dict] = []
    params = {
        "hazard_key": "landslide",
        "data_result": {},
        "risk_result": {},
        "research_result": {},
        "advice_result": {},
        "warning_result": {},
    }
    params.update(kwargs)
    run_evidence_checks(_Seq(), issues, **params)
    return issues


def _categories(issues: list[dict]) -> set[str]:
    return {issue["category"] for issue in issues}


def _condition(key="rainfall", label="降雨强度", role="decisive", status="supported", evidence="降雨读数 12 mm/h", basis="Caine 1980"):
    return {"key": key, "label": label, "role": role, "status": status, "evidence": evidence, "criterion_basis": basis}


def _risk(conditions, **extra) -> dict:
    qualitative = {
        "conditions": conditions,
        "basis": [{"rule": f"condition:{c['key']}", "detail": f"{c['label']}：{c['evidence']}"} for c in conditions],
        "risk_level": "undetermined",
        "level_reason": "决定性条件缺数据",
        "evidence_refs": [],
    }
    risk = {
        "status": "success",
        "hazard_type": "landslide",
        "assessment_path": "qualitative",
        "formal_risk_level": "undetermined",
        "risk_level": "undetermined",
        "qualitative": qualitative,
        "evidence": [],
        "model_info": {"rule_version": "QUALITATIVE-v1.0", "is_mock": False},
        "assessment": {},
    }
    risk.update(extra)
    return risk


# ============================================================
# 1. 证据支持
# ============================================================


def test_条件判为成立却没有证据():
    risk = _risk([_condition(evidence="", basis="")])

    issues = _audit(risk_result=risk)

    assert CATEGORY_EVIDENCE_SUPPORT in _categories(issues)


def test_结论完全没有依据():
    risk = _risk([])
    risk["qualitative"]["basis"] = []

    issues = _audit(risk_result=risk)

    assert CATEGORY_EVIDENCE_SUPPORT in _categories(issues)


# ============================================================
# 2. 编造数据 / 引用
# ============================================================


def test_结论里出现无法核实的链接():
    risk = _risk([_condition()])
    risk["level_reason"] = "依据 https://example.com/fake-paper 的结论"

    issues = _audit(risk_result=risk)

    assert CATEGORY_FABRICATED_REFERENCE in _categories(issues)


def test_引用了目录里不存在的事件编号():
    risk = _risk([_condition()])
    risk["qualitative"]["evidence_refs"] = ["case:GHOST-001"]

    issues = _audit(risk_result=risk, data_result={"processed_data": {"events": [{"event_id": "E-1"}]}})

    assert CATEGORY_FABRICATED_REFERENCE in _categories(issues)


def test_真实存在的事件编号不误报():
    risk = _risk([_condition()])
    risk["qualitative"]["evidence_refs"] = ["case:E-1"]

    issues = _audit(risk_result=risk, data_result={"processed_data": {"events": [{"event_id": "E-1"}]}})

    assert CATEGORY_FABRICATED_REFERENCE not in _categories(issues)


# ============================================================
# 3. 历史当现状
# ============================================================


def test_没有当前数据却用历史案例支撑当前条件():
    # 当前条件（坡度）被"历史案例"支撑 —— 这才是"历史当现状"
    risk = _risk([_condition(key="slope", label="坡度条件", role="supporting", evidence="历史案例中 3/3 条发生在同类坡度", basis="目录")])

    issues = _audit(
        risk_result=risk,
        data_result={"environment": {"factors": {}}, "terrain": {"available": False}},
    )

    assert CATEGORY_HISTORICAL_AS_CURRENT in _categories(issues)


def test_有当前环境数据时历史案例只作佐证():
    risk = _risk([_condition(key="slope", label="坡度条件", role="supporting", evidence="历史案例中 3/3 条发生在同类坡度", basis="目录")])

    issues = _audit(
        risk_result=risk,
        data_result={"environment": {"factors": {"rainfall_mm_h": 12.0}}, "terrain": {"available": True}},
    )

    assert CATEGORY_HISTORICAL_AS_CURRENT not in _categories(issues)


# ============================================================
# 4. 跨区当本地
# ============================================================


def test_跨区案例没有标成本地():
    data = {"historical_evidence": {"region_scope": {"mode": "spatial"}, "cross_region_analogs": [{"case_id": "A-1", "is_local": True}]}}

    issues = _audit(data_result=data)

    assert CATEGORY_CROSS_REGION_AS_LOCAL in _categories(issues)


def test_同一编号既是本地又是跨区():
    data = {
        "historical_evidence": {
            "region_scope": {"mode": "spatial"},
            "reference_cases": [{"event_id": "X-1"}],
            "cross_region_analogs": [{"case_id": "X-1", "is_local": False}],
        }
    }

    issues = _audit(data_result=data)

    assert CATEGORY_CROSS_REGION_AS_LOCAL in _categories(issues)


def test_非空间口径的案例被当成本地史实():
    risk = _risk([_condition(key="historical", label="本区历史滑坡", role="supporting", evidence="该区域有 22 条历史案例", basis="目录")])
    data = {"historical_evidence": {"region_scope": {"mode": "text"}, "case_count": 22}}

    issues = _audit(risk_result=risk, data_result=data)

    assert CATEGORY_CROSS_REGION_AS_LOCAL in _categories(issues)


# ============================================================
# 5. unknown → low
# ============================================================


def test_决定性条件未知却给低风险():
    risk = _risk([_condition(status="unknown", evidence="缺少降雨观测")], formal_risk_level="low", risk_level="low")

    issues = _audit(risk_result=risk)

    hits = [i for i in issues if i["category"] == CATEGORY_UNKNOWN_AS_LOW]
    assert hits and hits[0]["severity"] == "critical"


def test_全部已知且被否定时给低不算违规():
    risk = _risk([_condition(status="not_supported", evidence="降雨读数 0 mm/h")], formal_risk_level="low", risk_level="low")
    risk["qualitative"]["risk_level"] = "low"

    issues = _audit(risk_result=risk)

    assert CATEGORY_UNKNOWN_AS_LOW not in _categories(issues)


def test_组合指数为零被当成无风险():
    risk = _risk([_condition()], risk_level="none")
    risk["assessment"] = {"R": 0}

    issues = _audit(risk_result=risk)

    assert CATEGORY_UNKNOWN_AS_LOW in _categories(issues)


# ============================================================
# 6. 等级超出数据支撑
# ============================================================


def test_定性路径却给出正式等级():
    risk = _risk([_condition()], formal_risk_level="medium")
    risk["professional_assessment"] = {"risk_level": "medium"}

    issues = _audit(risk_result=risk)

    hits = [i for i in issues if i["category"] == CATEGORY_LEVEL_EXCEEDS_DATA]
    assert hits and hits[0]["severity"] == "critical"


def test_定性信号高于决定性条件的实际状态():
    risk = _risk([_condition(status="unknown", evidence="缺少降雨观测")])
    risk["qualitative"]["risk_level"] = "high"

    issues = _audit(risk_result=risk)

    assert CATEGORY_LEVEL_EXCEEDS_DATA in _categories(issues)


def test_风险未定级却给出正式预警等级():
    risk = _risk([_condition()])
    warning = {"alert": {"warning_level": "warning", "mock_only": False}}

    issues = _audit(risk_result=risk, warning_result=warning)

    assert CATEGORY_LEVEL_EXCEEDS_DATA in _categories(issues)


def test_演练稿的预警等级不算超出数据支撑():
    """mock_only=True 的演练稿本来就不冒充正式预警，不该被当成越权定级。"""
    risk = _risk([_condition()])
    warning = {"alert": {"warning_level": "warning", "mock_only": True}}

    issues = _audit(risk_result=risk, warning_result=warning)

    assert CATEGORY_LEVEL_EXCEEDS_DATA not in _categories(issues)


# ============================================================
# 7. 建议与危险因素对应
# ============================================================


def test_建议没有挂到危险因素上():
    advice = {"advice": [{"text": "加强巡查", "kb_ref": "", "basis_label": "依据：某规范", "hazard_factors": []}]}

    issues = _audit(risk_result=_risk([_condition()]), advice_result=advice)

    assert CATEGORY_ADVICE_FACTOR in _categories(issues)


def test_建议挂到了没识别出来的因素上():
    advice = {"advice": [{"text": "针对地震加强巡查", "kb_ref": "", "basis_label": "依据：某规范", "hazard_factors": ["earthquake"]}]}

    issues = _audit(risk_result=_risk([_condition()]), advice_result=advice)

    hits = [i for i in issues if i["category"] == CATEGORY_ADVICE_FACTOR]
    assert hits and hits[0]["severity"] == "major"


def test_建议给了无出处的阈值():
    advice = {
        "advice": [{"text": "降雨超过 88 mm/h 时立即巡查", "kb_ref": "", "basis_label": "依据：某规范", "hazard_factors": ["rainfall"]}]
    }

    issues = _audit(risk_result=_risk([_condition()]), advice_result=advice)

    assert any("阈值" in issue["description"] for issue in issues if issue["category"] == CATEGORY_ADVICE_FACTOR)


def test_一般性研究建议不要求挂因素():
    advice = {"advice": [{"text": "开展进一步调查", "kb_ref": "", "basis_label": "一般性研究建议", "hazard_factors": []}]}

    issues = _audit(risk_result=_risk([_condition()]), advice_result=advice)

    assert CATEGORY_ADVICE_FACTOR not in _categories(issues)


# ============================================================
# 阴性用例：干净的交付物不得被误报
# ============================================================


def test_干净的交付物不报任何问题():
    risk = _risk([_condition()])
    risk["qualitative"]["evidence_refs"] = ["case:E-1"]
    data = {
        "processed_data": {"events": [{"event_id": "E-1"}]},
        "environment": {"factors": {"rainfall_mm_h": 12.0}},
        "terrain": {"available": True},
        "historical_evidence": {
            "region_scope": {"mode": "spatial"},
            "case_count": 1,
            "reference_cases": [{"event_id": "E-1"}],
            "cross_region_analogs": [{"case_id": "A-1", "is_local": False}],
        },
    }
    advice = {
        "advice": [{"text": "降雨强度达到阈值前加强巡查", "kb_ref": "", "basis_label": "依据：某规范", "hazard_factors": ["rainfall"]}]
    }

    issues = _audit(risk_result=risk, data_result=data, advice_result=advice)

    assert issues == [], issues


# ============================================================
# 接进 Feedback 腿
# ============================================================


def test_feedback_腿会跑证据核查():
    pytest.importorskip("langgraph", reason="灾种模块依赖可选 extra agents")
    from aegis.agents.hazards.feedback_agent.main import run_feedback_agent

    risk = _risk([_condition(status="unknown", evidence="缺少降雨观测")], formal_risk_level="low", risk_level="low")
    result = run_feedback_agent(
        "复核",
        hazard_type="landslide",
        data_result={"processed_data": {"events": [], "data_source": "historical_catalog", "is_mock": False}},
        risk_result=risk,
        event_id="EVT-AUDIT-1",
    )

    categories = {item.get("category") for item in (result.get("feedback_items") or [])}
    assert CATEGORY_UNKNOWN_AS_LOW in categories, categories
    assert result.get("status") != "no_issues"
