"""阶段 18 回归：八段式报告文档（产品化 P1-8）。

覆盖：
  - 八段齐全且顺序固定；
  - 文档只重排既有事实：证据不足时不给等级、不为了完整补结论；
  - 证据按本地/跨区/学术/未核实分开，跨区逐条 is_local=false；
  - 建议分五类，且第五类"后续数据调查"直接由研判缺口生成；
  - 智能体执行记录给出五种状态与一句话摘要，不堆日志。
"""

from __future__ import annotations

from aegis.agents.hazards.manager_agent.report_document import ADVICE_KINDS, SCHEMA, build_report_document
from aegis.agents.hazards.manager_agent.state import AGENT_ORDER


def _state(**extra) -> dict:
    state = {
        "event_id": "EVT-DOC-1",
        "hazard_type": "landslide",
        "region": "西藏林芝市波密县",
        "user_request": "分析波密县滑坡风险",
        "task_type": "full_analysis",
        "agent_status": dict.fromkeys(AGENT_ORDER, "success"),
        "completed_agents": list(AGENT_ORDER),
        "failed_agents": [],
        "skipped_agents": [],
        "agent_call_log": [{"agent": agent, "attempt": 1, "status": "success", "elapsed_s": 0.1} for agent in AGENT_ORDER],
        "data_result": {
            "processed_data": {
                "region_filter": {
                    "mode": "spatial",
                    "matched": 1,
                    "text_matched": 22,
                    "text_matched_outside_area": 21,
                    "study_area": {
                        "resolved": True,
                        "level": "county",
                        "radius_km": 50.0,
                        "center_latitude": 29.86,
                        "center_longitude": 95.77,
                        "representativeness": "中心点+半径，不是行政区面",
                        "warnings": [],
                    },
                }
            },
            "historical_evidence": {
                "case_count": 1,
                "region_scope": {"mode": "spatial"},
                "reference_cases": [{"event_id": "E-1", "time": "2015-01-01", "region": "波密"}],
                "cross_region_analogs": [{"case_id": "A-1", "country": "瑞士", "similarity_score": 0.7}],
            },
            "environment": {"available": True, "factors": {}, "precipitation": {}, "unavailable": [{"name": "河网矢量"}]},
            "terrain": {"available": False, "reason": "未启用地形取数"},
            "danger_zones": {"available": False, "zones": [], "zone_counts": {}},
        },
        "research_result": {"evidence_classes": {}},
        "risk_result": {
            "assessment_path": "qualitative",
            "formal_risk_level": "undetermined",
            "risk_level": "undetermined",
            "qualitative": {
                "conditions": [
                    {
                        "key": "rainfall",
                        "label": "当前降雨触发",
                        "role": "decisive",
                        "status": "unknown",
                        "evidence": "缺少降雨观测",
                        "criterion_basis": "Caine 1980",
                    },
                ],
                "basis": [{"rule": "condition:rainfall", "signal": "unknown", "detail": "当前降雨触发：缺少降雨观测", "role": "decisive"}],
                "uncertainties": ["缺少降雨观测"],
                "missing_key_data": ["当前降雨触发"],
                "decisive_missing": ["当前降雨触发"],
            },
            "uncertainties": ["缺少降雨观测"],
        },
        "feedback_result": {"status": "no_issues", "summary": {"issue_count": 0, "needs_human_review_count": 0}},
    }
    state.update(extra)
    return state


def _report(**extra) -> dict:
    report = {
        "event_id": "EVT-DOC-1",
        "hazard_type": "landslide",
        "region": "西藏林芝市波密县",
        "task_type": "full_analysis",
        "task_status": "completed",
        "finished_at": "2026-12-22T00:00:00Z",
        "analysis_time": "",
        "human_review_required": False,
        "execution_summary": {"plan_rationale": "研究意图驱动"},
        "capability_limits": ["历史案例是经验证据"],
        "evidence_summary": {
            "formal_risk_level": "undetermined",
            "level_reason": "决定性条件缺数据",
            "evidence_sufficiency": "insufficient",
            "evidence_sufficiency_label": "证据不足",
            "assessment_path": "qualitative",
            "scope": "hazard_only",
            "scope_note": "仅危险性",
            "conditions": [
                {
                    "key": "rainfall",
                    "label": "当前降雨触发",
                    "role": "decisive",
                    "status": "unknown",
                    "evidence": "缺少降雨观测",
                    "criterion_basis": "Caine 1980",
                }
            ],
            "missing_key_data": ["当前降雨触发"],
            "decisive_missing": ["当前降雨触发"],
            "uncertainties": ["缺少降雨观测"],
            "environment_available": True,
            "environment_unavailable": ["河网矢量"],
            "terrain_available": False,
            "terrain_reason": "未启用地形取数",
            "cross_region_analogs": [{"case_id": "A-1", "country": "瑞士"}],
            "attention": {},
        },
        "response_advice": {
            "advice": [
                {
                    "text": "在汛期加强巡查，重点关注坡体裂缝",
                    "kb_ref": "KB-1",
                    "basis_label": "依据：DZ/T 0438—2023",
                    "hazard_factors": ["rainfall"],
                },
                {"text": "布设雨量计与位移计开展监测", "kb_ref": "KB-2", "basis_label": "一般性研究建议", "hazard_factors": []},
            ],
            "notices": [],
            "generated_by": "template",
            "review_status": "ai_draft",
        },
        "research_evidence": {
            "available": True,
            "academic": {"count": 1, "entries": [{"id": "KB-1"}]},
            "unverified": {"count": 2, "entries": [{"id": "KB-9"}]},
            "criteria": [{"id": "CAINE_1980"}],
            "gaps": ["本项目没有文献检索能力"],
        },
    }
    report.update(extra)
    return report


def _doc():
    return build_report_document(_state(), _report())


def _section(doc: dict, section_id: str) -> dict:
    return next(section for section in doc["sections"] if section["id"] == section_id)


# ============================================================
# 结构
# ============================================================


def test_结论先行且各段齐全():
    """阶段 20：总结论 → 建议 → 需要补什么 → 推演 → 基本情况 → 明细（前端折叠）。"""
    doc = _doc()

    assert doc["schema"] == SCHEMA
    ids = [section["id"] for section in doc["sections"]]
    assert ids[:5] == ["conclusion", "advice", "data_requests", "projection", "study_area"]
    assert set(ids) == {
        "conclusion",
        "advice",
        "data_requests",
        "projection",
        "study_area",
        "hazard_assessment",
        "reasoning",
        "evidence",
        "agent_records",
        "export",
    }


def test_总结论给中文等级与排序值():
    """前端要画等级条：给中文等级 + 排序值 + 明确"不是正式风险等级"。"""
    doc = _doc()
    section = _section(doc, "conclusion")

    assert section["title"] == "总结论"
    assert section["level_cn"] in {"低", "中等", "高", "无法判断"}
    assert section["level_rank"] in {0, 1, 2, 3}
    assert "不是正式风险等级" in section["level_note"]
    assert section["level_scale"] == ["低", "中等", "高"]


def test_推演结果存在且标明不是预测():
    doc = _doc()
    section = _section(doc, "projection")

    assert section["mode"] in {"情景推演", "条件推演"}
    assert section["items"]
    assert "不是预测" in section["note"]


def test_任务概览并进基本情况只出现一次():
    """每个灾种重复一遍任务概览没有意义——并进研究区基本情况。"""
    study_area = _section(_doc(), "study_area")
    overview = study_area["task_overview"]

    assert overview["research_goal"] == "分析波密县滑坡风险"
    assert overview["task_status"] == "completed"


# ============================================================
# 研究区
# ============================================================


def test_研究区给出可地图化的中心与半径():
    section = _section(_doc(), "study_area")

    assert section["map"]["available"] is True
    assert section["map"]["center"]["latitude"] == 29.86
    assert section["map"]["radius_km"] == 50.0
    assert section["region_filter"]["text_matched_outside_area"] == 21


def test_区域无法定位时地图如实不可用():
    state = _state()
    state["data_result"]["processed_data"]["region_filter"] = {
        "mode": "unresolved",
        "unresolved_reason": "无法定位",
        "study_area": {"resolved": False},
    }

    section = _section(build_report_document(state, _report()), "study_area")

    assert section["map"]["available"] is False
    assert section["region_filter"]["mode"] == "unresolved"


# ============================================================
# 研判：不为了完整给等级
# ============================================================


def test_证据不足时不给等级():
    section = _section(_doc(), "hazard_assessment")

    assert section["formal_level"] == "undetermined"
    assert section["result_kind"]["kind"] == "qualitative_evidence"
    assert section["evidence_sufficiency_label"] == "证据不足"
    assert section["decisive_missing"] == ["当前降雨触发"]
    assert section["study_area_readiness"]["quantitative_data_conditions_met"] is False


def test_推理过程逐步对应条件():
    section = _section(_doc(), "reasoning")

    assert section["steps"] and section["steps"][0]["rule"] == "condition:rainfall"
    assert section["level_reason"]


# ============================================================
# 建议五类
# ============================================================


def test_建议按五类归类且第五类来自缺口():
    section = _section(_doc(), "advice")

    kinds = {item["kind"] for item in section["items"]}
    assert kinds <= set(ADVICE_KINDS) | {"未分类"}
    followups = [item for item in section["items"] if item["kind"] == "后续数据调查"]
    assert followups, "研判列出的缺口必须变成后续数据调查项"
    assert any("当前降雨触发" in item["text"] for item in followups)
    assert all(item["is_formal"] is False for item in section["items"])


def test_建议保留危险因素挂钩与依据():
    section = _section(_doc(), "advice")

    first = section["items"][0]
    # 建议挂的危险因素给中文名（界面上不出现英文 key）
    assert first["hazard_factors"] == ["当前降雨触发"]
    assert first["basis_label"].startswith("依据")
    assert first["review_status"] == "ai_draft"


# ============================================================
# 证据分开
# ============================================================


def test_本地与跨区分开且跨区逐条非本地():
    section = _section(_doc(), "evidence")

    assert section["local"]["available"] is True
    assert section["local"]["cases"][0]["is_local"] is True
    assert all(case["is_local"] is False for case in section["cross_region"]["cases"])
    assert section["academic"]["count"] == 1
    assert section["unverified"]["count"] == 2


def test_非空间口径的案例不标为本地():
    state = _state()
    state["data_result"]["historical_evidence"]["region_scope"] = {"mode": "text"}

    section = _section(build_report_document(state, _report()), "evidence")

    assert section["local"]["available"] is False
    assert all(case["is_local"] is False for case in section["local"]["cases"])


# ============================================================
# 执行记录
# ============================================================


def test_执行记录给出状态与一句话摘要():
    section = _section(_doc(), "agent_records")

    records = {record["agent"]: record for record in section["records"]}
    assert set(records) == set(AGENT_ORDER)
    assert records["data_agent"]["status"] == "completed"
    assert "命中 1 条" in records["data_agent"]["summary"]
    assert records["research_agent"]["summary"]
    assert all(record["summary"] for record in section["records"])


def test_失败与等待状态如实呈现():
    state = _state()
    state["agent_status"] = dict.fromkeys(AGENT_ORDER, "success")
    state["agent_status"]["risk_agent"] = "failed"
    state["failed_agents"] = ["risk_agent"]
    state["agent_status"]["simulation_agent"] = "not_run"

    section = _section(build_report_document(state, _report()), "agent_records")
    records = {record["agent"]: record for record in section["records"]}

    assert records["risk_agent"]["status"] == "failed"
    assert records["simulation_agent"]["status"] == "waiting"


def test_导出段说明可用格式():
    section = _section(_doc(), "export")

    assert {fmt["id"] for fmt in section["formats"]} == {"json", "markdown", "print"}
