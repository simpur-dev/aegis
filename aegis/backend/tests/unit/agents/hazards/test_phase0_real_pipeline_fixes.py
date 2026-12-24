"""阶段 0 回归：真实数据链路的系统性误报、错误判据与静默降级修复。

覆盖四件事（对应 2026-12-20 阶段 0 任务）：
  1. Feedback 规则按数据口径区分（历史目录 / 实时观测 / 再分析 / 静态环境），
     目录缺失与区域零命中分开，定性 Risk 版本不再与 MOCK-v0.1 硬比；
  2. 历史目录文件缺失必须标 catalog_missing，不得伪装成"真实目录 0 条"；
  3. 定性判据：有读数 ≠ 条件成立；缺可核验判据一律 unknown；unknown 不得落成 low；
  4. finalize 同一次请求只生成一份建议。

【红线】本文件只加断言，不放宽任何既有断言；不联网（conftest 已关在线降水/地形/重点区域）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

import aegis.agents.hazards.advice as advice_module
from aegis.agents.hazards.data_agent.tools import real_data_source as rds
from aegis.agents.hazards.feedback_agent.tools.feedback_check_tool import (
    CATEGORY_MODEL_VERSION,
    run_deterministic_checks,
)
from aegis.agents.hazards.manager_agent.nodes.finalize_node import finalize_node
from aegis.agents.hazards.risk_agent.hazard_criteria import (
    NOT_SUPPORTED,
    SUPPORTED,
    UNKNOWN,
    build_conditions,
)
from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment

HAZARD = "landslide"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _catalog_event(event_id: str = "684") -> dict:
    """一条真实历史目录事件：时间是史实时刻，且天然不含监测矩阵字段。"""
    return {
        "event_id": event_id,
        "time": "2008-08-01T00:00:00",
        "latitude": 32.5625,
        "longitude": 107.45,
        "region": "Shaanxi",
        "trigger": "rain",
        "size": "large",
        "fatality_count": 11,
    }


def _data_result(source: str, events: list, **processed_extra) -> dict:
    processed = {
        "events": events,
        "data_source": source,
        "is_mock": False,
        "fetch_timestamp": _now_iso(),
    }
    processed.update(processed_extra)
    return {
        "hazard_type": HAZARD,
        "processed_data": processed,
        "data_quality": {"is_valid": True},
        "data_sufficiency": {"sufficient": True},
        "status": "partial",
    }


def _descriptions(issues: list) -> list[str]:
    return [str(i.get("description", "")) for i in issues]


# ============================================================
# 1. Feedback：数据口径区分
# ============================================================


def test_历史目录不判过期也不判缺监测字段():
    """历史事件时间是史实时刻、目录天然不含降雨/位移字段——两者都不是数据异常。"""
    data_result = _data_result("historical_catalog", [_catalog_event()], catalog_status="ok")
    issues = run_deterministic_checks("EVT-P0-1", HAZARD, data_result, {})

    assert not any("过期" in d for d in _descriptions(issues)), _descriptions(issues)
    assert not any("必需字段" in d for d in _descriptions(issues)), _descriptions(issues)
    # 事实仍要留痕：有一条 info 说明"该数据源不含监测矩阵字段"
    assert any(i["severity"] == "info" and "监测矩阵字段" in str(i["description"]) for i in issues)


def test_实时观测仍判过期():
    """回归护栏：实时观测口径的过期检查不能被本次修复一起关掉。"""
    event = _catalog_event("OBS-1")
    event["time"] = "2020-01-01T00:00:00Z"
    data_result = _data_result("real_station", [event])
    issues = run_deterministic_checks("EVT-P0-2", HAZARD, data_result, {})

    assert any("过期" in d for d in _descriptions(issues)), _descriptions(issues)


def test_区域零命中只出info不触发返工():
    """区域检索零命中是证据稀缺，不是数据异常；旧实现判 critical → 高置信 rerun_suggested
    → Manager 清空五份交付物整链重跑。"""
    data_result = _data_result(
        "historical_catalog",
        [],
        catalog_status="ok",
        region_filter={
            "region": "波密",
            "applied": True,
            "tokens": ["波密", "bomi"],
            "matched": 0,
            "catalog_candidates": 341,
        },
    )
    issues = run_deterministic_checks("EVT-P0-3", HAZARD, data_result, {})

    assert all(i["severity"] != "critical" for i in issues), _descriptions(issues)
    zero_hit = [i for i in issues if "零命中" in str(i["description"])]
    assert len(zero_hit) == 1
    assert zero_hit[0]["severity"] == "info"


def test_目录缺失报major且须人工复核():
    """目录文件根本没装：是真问题，但重跑修不好 → major + 人工复核，不进 critical。"""
    data_result = _data_result(
        "catalog_missing",
        [],
        catalog_status="missing",
        unavailable=[{"name": "historical_catalog:滑坡/02_标准化表格/滑坡事件_NASA_GLC.csv", "reason": "文件不存在"}],
        observation_note="历史目录文件全部缺失（catalog_missing）",
    )
    issues = run_deterministic_checks("EVT-P0-4", HAZARD, data_result, {})

    missing = [i for i in issues if "catalog_missing" in str(i["description"])]
    assert len(missing) == 1
    assert missing[0]["severity"] == "major"
    assert missing[0]["requires_human_review"] is True
    assert all(i["severity"] != "critical" for i in issues)


def test_目录存在但为空报minor():
    data_result = _data_result("historical_catalog", [], catalog_status="empty")
    issues = run_deterministic_checks("EVT-P0-5", HAZARD, data_result, {})

    empty = [i for i in issues if "没有任何事件记录" in str(i["description"])]
    assert len(empty) == 1
    assert empty[0]["severity"] == "minor"


# ============================================================
# 2. Feedback：Risk 版本号
# ============================================================


def _risk_result(**overrides) -> dict:
    base = {
        "status": "success",
        "hazard_type": HAZARD,
        "risk_level": "undetermined",
        "assessment": {"assessment_status": "not_run"},
        "model_info": {"rule_version": "QUALITATIVE-v1.0", "implementation_status": "qualitative", "is_mock": False},
        "evidence": [],
    }
    base.update(overrides)
    return base


def test_定性研判版本不与MOCK比对():
    risk = _risk_result(limited_assessment=True, assessment_path="qualitative")
    issues = run_deterministic_checks("EVT-P0-6", HAZARD, _data_result("historical_catalog", [_catalog_event()]), risk)

    assert not any(i["category"] == CATEGORY_MODEL_VERSION for i in issues), _descriptions(issues)


def test_定量路径旧版本仍然报警():
    """回归护栏：定量路径的版本比对不能被本次修复一起关掉。"""
    risk = _risk_result(
        risk_level="high",
        limited_assessment=False,
        assessment_path="quantitative",
        assessment={"assessment_status": "scored", "R": 68.0, "factor_scores": {"rainfall_mm_h": {}}},
        model_info={"rule_version": "OLD-v0.0", "implementation_status": "mock", "is_mock": True},
    )
    issues = run_deterministic_checks("EVT-P0-7", HAZARD, _data_result("mock", [_catalog_event()]), risk)

    assert any(i["category"] == CATEGORY_MODEL_VERSION for i in issues), _descriptions(issues)


# ============================================================
# 3. 历史目录缺失识别（real_data_source）
# ============================================================


def test_目录文件缺失必须标catalog_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(rds, "EXTRACT_ROOT", tmp_path)
    result = rds.load_real_events(HAZARD, {"region": "波密"})

    assert result["data_source"] == "catalog_missing"
    assert result["catalog_status"] == "missing"
    assert result["events"] == []
    assert result["unavailable"], "缺失文件必须逐条列出原因"
    assert "catalog_missing" in result["observation_note"]


def test_区域零命中与目录缺失可区分():
    if not (rds.EXTRACT_ROOT / "滑坡").is_dir():
        pytest.skip("本机没有历史目录数据（data/zip_extract 未挂载），跳过真实目录断言")
    result = rds.load_real_events(HAZARD, {"region": "不存在的地名XYZ"})

    assert result["data_source"] == "historical_catalog"
    assert result["catalog_status"] == "ok"
    assert result["region_filter"]["applied"] is True
    assert result["region_filter"]["matched"] == 0
    assert result["region_filter"]["catalog_candidates"] > 0
    assert result["unavailable"] == []


def test_data_agent在目录缺失时自报不足(tmp_path, monkeypatch):
    """静默降级护栏：目录缺失不能被判成"数据充分"继续往下游研判。"""
    from aegis.agents.hazards.data_agent.main import run_data_agent

    monkeypatch.setattr(rds, "EXTRACT_ROOT", tmp_path)
    state = run_data_agent("取数", hazard_type=HAZARD, region="波密")

    assert (state.get("processed_data") or {}).get("data_source") == "catalog_missing"
    assert (state.get("processed_data") or {}).get("catalog_status") == "missing"
    assert (state.get("data_sufficiency") or {}).get("sufficient") is False


# ============================================================
# 4. 定性判据：有读数 ≠ 条件成立
# ============================================================


def test_有读数不等于条件成立():
    environment = {"factors": {"rainfall_mm_h": 0.0, "slope_angle_deg": 5.0, "soil_moisture_ratio": 0.1}}
    conditions = build_conditions(HAZARD, {}, environment, {})
    by_key = {c["key"]: c for c in conditions}

    assert by_key["rainfall_now"]["status"] == UNKNOWN
    assert by_key["steep_slope"]["status"] == UNKNOWN
    assert by_key["soil_moisture"]["status"] == UNKNOWN
    # 读数仍要如实写进证据，只是不能据此判成立
    assert "5" in by_key["steep_slope"]["evidence"]
    assert "0" in by_key["rainfall_now"]["evidence"]


def test_雪崩陡坡带保留三态判定():
    """唯一带文献出处区间值的判据不能被一起降成 unknown。"""
    in_band = build_conditions("avalanche", {}, {"factors": {"slope_angle_deg": 35.0}}, {})
    out_band = build_conditions("avalanche", {}, {"factors": {"slope_angle_deg": 20.0}}, {})
    by_key_in = {c["key"]: c for c in in_band}
    by_key_out = {c["key"]: c for c in out_band}

    assert by_key_in["slope_band"]["status"] == SUPPORTED
    assert by_key_out["slope_band"]["status"] == NOT_SUPPORTED


def test_字符串型因子能读到值():
    conditions = build_conditions("avalanche", {}, {"factors": {"aspect": "N"}}, {})
    by_key = {c["key"]: c for c in conditions}

    assert "N" in by_key["aspect"]["evidence"]
    assert by_key["aspect"]["status"] == UNKNOWN  # 读得到值，但没有可核验判据


def test_部分决定性条件具备不得判低风险():
    """雪崩：陡坡带成立（supported）+ 新雪加载无法判定（unknown）→ 旧实现返回 low，
    把证据不足转成了低风险。"""
    result = qualitative_assessment("avalanche", {}, {"factors": {"slope_angle_deg": 35.0}}, {}, region="波密")

    assert result["risk_level"] != "low"
    assert result["risk_level"] == "undetermined"


# ============================================================
# 5. finalize：同一次请求只生成一份建议
# ============================================================


def test_finalize只生成一份建议(monkeypatch):
    calls: list[dict] = []

    def _fake_generate_advice(**kwargs):
        calls.append(kwargs)
        return {
            "advice": [{"text": "示例建议", "kb_ref": "KB-1", "basis_label": "依据：测试"}],
            "knowledge_refs": [{"id": "KB-1", "cited": True}],
            "generated_by": "template",
            "llm_used": False,
            "notices": [],
            "kb_version": "test",
        }

    monkeypatch.setattr(advice_module, "generate_advice", _fake_generate_advice)

    state = {
        "event_id": "EVT-P0-FINAL",
        "hazard_type": HAZARD,
        "task_type": "full_analysis",
        "region": "波密",
        "user_request": "测试请求",
        "research_intent": {"analyzed": True, "triggers": []},
        "execution_plan": ["data_agent"],
        "completed_agents": ["data_agent"],
        "failed_agents": [],
        "skipped_agents": [],
        "agent_status": {"data_agent": "success"},
        "data_result": {},
        "risk_result": {},
        "simulation_result": {},
        "warning_result": {},
        "feedback_result": {},
        "error_history": [],
        "agent_call_log": [],
        "retry_counts": {},
    }
    out = finalize_node(state)
    report = out["final_report"]

    assert len(calls) == 1, f"generate_advice 应只调用一次，实际 {len(calls)} 次"
    assert (
        report["user_report"]["monitoring_and_prevention"]["advice"]
        == report["response_advice"]["advice"]
    ), "user_report 与 response_advice 必须是同一份建议"
