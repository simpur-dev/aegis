"""阶段 7 回归：真实数据闭环验证中发现的缺陷修复。

覆盖本阶段实测发现的 4 类真实缺陷：
  1. GLOF 目录湖体积单位误读（10⁶ m³ 被当成 m³，差 10⁶ 倍）；
  2. 历史目录"质量校验不通过"被当成 major 数据异常；
  3. 灾种差异化检查对目录逐字段报 minor；预警区域与目录事件区域的结构性不一致被误报；
  4. 定性研判路径仍调用 LLM 校验（空转 + 噪声）。

以及叙述报告的引用完整性（叙述里的每个 ref 都能在证据索引里解析到）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from aegis.agents.hazards.data_agent.tools import real_data_source as rds
from aegis.agents.hazards.feedback_agent.tools.feedback_check_tool import run_deterministic_checks
from aegis.agents.hazards.manager_agent.nodes.finalize_node import finalize_node
from aegis.agents.hazards.risk_agent.nodes.risk_validate_node import risk_validate_node

CATALOG_EVENT = {
    "event_id": "GLOF-V3-1996",
    "time": "1996-06-01T00:00:00",
    "latitude": 29.9,
    "longitude": 95.8,
    "region": "Tibet Autonomous Region",
    "trigger": "",
}


def _catalog_data_result(events: list, *, is_valid: bool = False, region_filter: dict | None = None) -> dict:
    processed = {
        "events": events,
        "data_source": "historical_catalog",
        "is_mock": False,
        # 取数时间必须是"刚刚"（result_check 有 72h 时效门；写死日期迟早被判过期）
        "fetch_timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "catalog_status": "ok",
    }
    if region_filter is not None:
        processed["region_filter"] = region_filter
    return {
        "hazard_type": "lake_outburst",
        "processed_data": processed,
        "data_quality": {
            "is_valid": is_valid,
            "validation_reason": "完整度 0.0%（阈值 80%），异常率 36.8%（阈值 10%）",
        },
        "data_sufficiency": {"sufficient": True, "reason": "目录字段可用"},
        "status": "partial",
    }


# ============================================================
# 1. GLOF 湖体积单位
# ============================================================


def test_glof湖体积按10的6次方立方米换算():
    """GLOF DB V3.1 Parameter_Readme.ods 参数 17：Mean_Lake_Volume_VL 单位是 10⁶ m³。"""
    if not (rds.EXTRACT_ROOT / "冰湖溃决").is_dir():
        pytest.skip("本机没有历史目录数据")
    events, _total, _files = rds._load_glof(region_mode="china")
    with_volume = [e for e in events if e.get("lake_volume_m3") is not None]

    assert with_volume, "样本里应有带湖体积的记录"
    for event in with_volume[:20]:
        # 换算后必须落在注册表声明的物理合理范围 [1e3, 1e8] m³ 内
        assert 1e3 <= event["lake_volume_m3"] <= 1e8, event["lake_volume_m3"]
        assert "10⁶ m³" in event["field_source"]["lake_volume_m3"]


def test_glof湖体积换算依据写在field_source():
    if not (rds.EXTRACT_ROOT / "冰湖溃决").is_dir():
        pytest.skip("本机没有历史目录数据")
    events, _total, _files = rds._load_glof(region_mode="china")
    sample = next((e for e in events if e.get("lake_volume_m3") is not None), None)

    assert sample is not None
    assert "Parameter_Readme" in sample["field_source"]["lake_volume_m3"]


# ============================================================
# 2/3. 历史目录不再被当成监测数据
# ============================================================


def test_目录质量校验不通过不再报major():
    issues = run_deterministic_checks("EVT-P7-1", "lake_outburst", _catalog_data_result([CATALOG_EVENT]), {})
    majors = [i for i in issues if i["severity"] in ("major", "critical") and i["agent"] == "data"]

    assert not majors, [i["description"] for i in majors]
    assert any("数据源性质" in str(i["description"]) for i in issues)


def test_目录缺灾种关注字段只出一条info():
    issues = run_deterministic_checks("EVT-P7-2", "debris_flow", _catalog_data_result([CATALOG_EVENT]), {})
    minors = [i for i in issues if i["severity"] == "minor"]

    assert not minors, [i["description"] for i in minors]
    assert any("差异化检查" in str(i["description"]) for i in issues)


def test_预警区域与目录事件区域不一致不误报():
    data_result = _catalog_data_result(
        [CATALOG_EVENT], region_filter={"region": "西藏波密", "applied": True, "matched": 1, "catalog_candidates": 78}
    )
    warning_result = {
        "status": "draft",
        "hazard_type": "lake_outburst",
        "alert": {"warning_level": "none", "target_region": "西藏波密", "mock_only": False},
    }
    issues = run_deterministic_checks("EVT-P7-3", "lake_outburst", data_result, {}, None, warning_result)
    region_issues = [i for i in issues if "目标区域" in str(i["description"])]

    assert not region_issues, [i["description"] for i in region_issues]


def test_口径内候选为0记info而非minor():
    data_result = _catalog_data_result([], region_filter={"region": "西藏波密", "applied": True, "matched": 0, "catalog_candidates": 0})
    issues = run_deterministic_checks("EVT-P7-4", "lake_outburst", data_result, {})
    empty_issues = [i for i in issues if "没有任何事件记录" in str(i["description"])]

    assert not empty_issues, "口径内候选为 0 应记 info，不得按'目录为空'报 minor"
    assert any("没有候选记录" in str(i["description"]) for i in issues)


# ============================================================
# 4. 定性路径不调用 LLM 校验
# ============================================================


def test_定性路径跳过LLM校验(monkeypatch):
    import importlib

    validate_mod = importlib.import_module("aegis.agents.hazards.risk_agent.nodes.risk_validate_node")

    def boom():
        raise AssertionError("定性研判不得调用 LLM 校验")

    monkeypatch.setattr(validate_mod, "get_risk_llm", boom)
    out = risk_validate_node(
        {
            "risk_result": {
                "limited_assessment": True,
                "assessment_path": "qualitative",
                "evidence_sufficiency": "insufficient",
                "needs_more_data": False,
            },
            "evidence": [],
            "uncertainties": [],
        }
    )

    assert out["validation_result"]["recommendation"] == "proceed"
    assert out["validation_result"]["skipped"] == "qualitative_path"


# ============================================================
# 5. 叙述引用完整性
# ============================================================


def test_叙述引用都能在证据索引中解析():
    state = {
        "event_id": "EVT-P7-5",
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
            "historical_evidence": {"case_count": 0, "reference_cases": []},
            "environment": {},
            "terrain": {},
            "danger_zones": {},
        },
        "risk_result": {
            "formal_risk_level": "undetermined",
            "assessment_path": "qualitative",
            "qualitative": {
                "conditions": [
                    {
                        "key": "rainfall_now",
                        "label": "当前降雨触发",
                        "role": "decisive",
                        "status": "unknown",
                        "evidence": "缺少连续降雨段",
                        "criterion_basis": "Caine (1980) doi:10.1080/04353676.1980.11879996",
                    },
                    {
                        "key": "channel_gradient",
                        "label": "沟道纵比降",
                        "role": "supporting",
                        "status": "unknown",
                        "evidence": "缺少读数",
                        "criterion_basis": "项目未取得可核验的本地阈值/判据",
                    },
                ]
            },
        },
        "simulation_result": {},
        "warning_result": {},
        "feedback_result": {},
    }
    report = finalize_node(state)["final_report"]
    user_report = report["user_report"]
    index = {item["ref"] for item in user_report["evidence_index"]}
    refs = {ref for section in user_report["narrative"] for ref in (section.get("evidence_refs") or [])}

    assert refs, "叙述应带证据引用"
    assert refs <= index, f"悬空引用：{sorted(refs - index)}"
    # 已核验判据带链接；无判据的只给依据原文，不编造链接
    by_ref = {item["ref"]: item for item in user_report["evidence_index"]}
    assert by_ref["criteria:rainfall_now"]["url"].startswith("https://doi.org/")
    assert by_ref["criteria:channel_gradient"]["url"] == ""


# ============================================================
# 6. 报告字段契约：前端读取的字段必须真的存在
# ============================================================


def test_证据摘要带气象块():
    """前端 `EvidenceSummaryDto.weather` 读这个键；漏输出会让报告里的气象数据丢失。"""
    state = {
        "event_id": "EVT-P7-6",
        "hazard_type": "landslide",
        "task_type": "full_analysis",
        "region": "波密",
        "research_intent": {},
        "execution_plan": ["data_agent"],
        "completed_agents": ["data_agent"],
        "failed_agents": [],
        "skipped_agents": [],
        "agent_status": {"data_agent": "success"},
        "error_history": [],
        "agent_call_log": [],
        "retry_counts": {},
        "data_result": {
            "historical_evidence": {"case_count": 0},
            "environment": {
                "available": True,
                "factors": {"air_temp_c": -8.4},
                "precipitation": {"window_hours": 72, "sum_window_mm": 0.4},
                "weather": {"air_temp_c": -8.4, "snow_depth_cm": 33.0, "new_snow_24h_cm": 0.0},
                "unavailable": [],
            },
            "terrain": {"available": False},
            "danger_zones": {},
        },
        "risk_result": {"formal_risk_level": "undetermined", "assessment_path": "qualitative", "qualitative": {"conditions": []}},
        "simulation_result": {},
        "warning_result": {},
        "feedback_result": {},
    }
    report = finalize_node(state)["final_report"]
    evidence = report["evidence_summary"]

    assert evidence["weather"]["air_temp_c"] == -8.4
    assert evidence["weather"]["snow_depth_cm"] == 33.0
