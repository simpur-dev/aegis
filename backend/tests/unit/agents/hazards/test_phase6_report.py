"""阶段 6 回归：叙述性报告与结论→证据→来源索引（后端部分）。

【红线】叙述只复述已有结构化事实：不得新增结论、不得编造来源链接。
"""

from __future__ import annotations

from aegis.agents.hazards.manager_agent.nodes.finalize_node import finalize_node


def _state() -> dict:
    return {
        "event_id": "EVT-P6",
        "hazard_type": "debris_flow",
        "task_type": "full_analysis",
        "region": "波密",
        "user_request": "评估降雨诱发泥石流",
        "research_intent": {"analyzed": True, "triggers": ["rainfall"]},
        "execution_plan": ["data_agent"],
        "completed_agents": ["data_agent"],
        "failed_agents": [],
        "skipped_agents": [],
        "agent_status": {"data_agent": "success"},
        "error_history": [],
        "agent_call_log": [],
        "retry_counts": {},
        "data_result": {
            "historical_evidence": {
                "case_count": 2,
                "time_span": {"earliest_year": 2008, "latest_year": 2016},
                "reference_cases": [
                    {"event_id": "684", "region": "Shaanxi", "source_name": "AGU", "source_link": "https://example.org/a"},
                    {"event_id": "973", "region": "Peru", "source_name": "CBS", "source_link": "https://example.org/b"},
                ],
                "cross_region_analogs": [
                    {
                        "case_id": "SLF-1",
                        "source_dataset": "SLF_Swiss_accidents",
                        "source_file": "冰岩雪崩/02_标准化表格/瑞士雪崩事故点_1970年以来.csv",
                        "source_link": "",
                        "is_local": False,
                    }
                ],
            },
            "environment": {
                "available": True,
                "factors": {"rainfall_mm_h": 20.0},
                "precipitation": {
                    "window_hours": 72,
                    "sum_window_mm": 120.0,
                    "complete": True,
                    "source_url": "https://api.open-meteo.com/v1/forecast",
                    "source_name": "Open-Meteo",
                },
                "unavailable": [],
            },
            "terrain": {"available": True, "source_name": "NASA SRTM 1 arc-second"},
            "danger_zones": {"available": False},
        },
        "risk_result": {
            "formal_risk_level": "undetermined",
            "level_reason": "决定性条件无法判定",
            "assessment_path": "qualitative",
            "quantitative_gate": {"blocked": True, "reasons": ["定量方法未通过准入（未标定/未验证/缺输入数据）"]},
            "attention": {"level": "attention", "summary": "决定性形成条件已具备，但触发信号不齐"},
            "qualitative": {
                "conditions": [
                    {
                        "key": "rainfall_now",
                        "label": "当前降雨触发",
                        "role": "decisive",
                        "status": "supported",
                        "evidence": "连续降雨 6.0h 平均雨强 20.00 mm/h ≥ Caine(1980) 下限包络 7.37 mm/h",
                        "criterion_basis": "Caine (1980) doi:10.1080/04353676.1980.11879996；I = 14.82 · D^-0.39",
                    },
                    {
                        "key": "channel_gradient",
                        "label": "沟道纵比降",
                        "role": "supporting",
                        "status": "unknown",
                        "evidence": "缺少沟道纵比降读数",
                        "criterion_basis": "项目未取得可核验的本地阈值/判据",
                    },
                ],
                "missing_key_data": ["沟道纵比降"],
                "uncertainties": [],
            },
            "professional_assessment": {"limitations": ["坡度大不等于风险高"]},
            "missing_info": [],
        },
        "simulation_result": {"key_findings": ["SC-01 当前条件维持：定性推断"], "model_info": {"is_real_prediction": False}},
        "warning_result": {},
        "feedback_result": {},
    }


def test_叙述分节且只复述事实():
    report = finalize_node(_state())["final_report"]
    user_report = report["user_report"]
    sections = {section["id"]: section for section in user_report["narrative"]}

    assert {"conclusion", "data", "conditions", "simulation", "gaps"} <= set(sections)
    conclusion = " ".join(sections["conclusion"]["paragraphs"])
    assert "undetermined" in conclusion
    assert "定量引擎未运行" in conclusion
    # 条件段落逐条复述（标签/状态/证据/依据都在）
    condition_text = " ".join(sections["conditions"]["paragraphs"])
    assert "当前降雨触发" in condition_text and "Caine" in condition_text
    # 数据段如实写本区命中与跨区域参考
    data_text = " ".join(sections["data"]["paragraphs"])
    assert "本区历史目录命中 2 条" in data_text
    assert "跨区域相似案例" in data_text
    assert "非雨量计实测" in data_text


def test_证据索引覆盖案例与判据来源():
    report = finalize_node(_state())["final_report"]
    index = {item["ref"]: item for item in report["user_report"]["evidence_index"]}

    assert "case:684" in index and index["case:684"]["url"] == "https://example.org/a"
    assert "analog:SLF-1" in index and index["analog:SLF-1"]["kind"] == "cross_region_case"
    assert "data:precipitation" in index and index["data:precipitation"]["url"].startswith("https://api.open-meteo.com")
    # 判据来源只有被条件引用时才登记
    assert "criteria:caine1980" in index
    assert "criteria:nhess2023" not in index
    # 不编造链接：跨区域案例目录未提供 URL 时保持为空
    assert index["analog:SLF-1"]["url"] == ""


def test_叙述不引入新结论():
    """叙述里的等级必须与结构化字段一致，不得出现未定义的等级。"""
    report = finalize_node(_state())["final_report"]
    user_report = report["user_report"]
    conclusion = " ".join(
        paragraph for section in user_report["narrative"] if section["id"] == "conclusion" for paragraph in section["paragraphs"]
    )

    assert user_report["risk_level"] == "undetermined"
    assert "undetermined" in conclusion
    for forbidden in ("高风险", "立即撤离", "红色预警"):
        assert forbidden not in conclusion
