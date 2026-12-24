"""阶段 1 回归：可靠性与协作闭环（返工不丢结果 / 不可重试不重试 / 静态目录不空转 / 失败转人工）。

对应 2026-12-20 阶段 1 的 P1-A、P1-B、P1-C、P1-D（P1-E 未执行）。
本文件只加断言，不放宽既有断言；不联网（conftest 已关在线降水/地形/重点区域）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from aegis.agents.hazards.manager_agent import dispatcher
from aegis.agents.hazards.manager_agent.main import run_manager_agent
from aegis.agents.hazards.manager_agent.state import (
    AGENT_DATA,
    AGENT_FEEDBACK,
    AGENT_RISK,
    AGENT_SIMULATION,
    AGENT_WARNING,
)

HAZARD = "debris_flow"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _data_deliverable(hazard: str, marker: str = "v1") -> dict:
    return {
        "status": "success",
        "hazard_type": hazard,
        "processed_data": {
            "events": [{"event_id": f"E1-{marker}", "time": _now_iso(), "region": "波密"}],
            "data_source": "mock",
            "is_mock": True,
            "fetch_timestamp": _now_iso(),
        },
        "data_quality": {"is_valid": True},
        "data_sufficiency": {"sufficient": True, "reason": "x"},
        "missing_data": [],
    }


def _risk_deliverable(hazard: str) -> dict:
    return {
        "status": "success",
        "hazard_type": hazard,
        "risk_level": "high",
        "assessment": {"R": 68.0},
        "model_info": {"is_mock": True, "rule_version": "MOCK-v0.1"},
        "evidence": [{"source": "x"}],
    }


def _sim_deliverable(hazard: str) -> dict:
    return {
        "status": "success",
        "hazard_type": hazard,
        "simulation_results": [{"scenario_id": "SC-01"}],
        "model_info": {"is_real_prediction": False, "model_version": "MOCK-v0.1"},
    }


def _warn_deliverable(hazard: str) -> dict:
    return {"status": "draft", "hazard_type": hazard, "alert": {"warning_level": "none", "mock_only": True}}


def _fb_rerun_data(hazard: str) -> dict:
    """Feedback 建议高置信重跑 data（触发全链返工）。"""
    return {
        "status": "issues_found",
        "hazard_type": hazard,
        "feedback_items": [
            {"category": "data_quality_issue", "agent": "data", "severity": "critical", "confidence": 0.95}
        ],
        "manager_actions": [
            {"agent": "data", "recommended_action": "rerun_suggested", "evidence_high_confidence": True}
        ],
        "summary": {},
    }


def _fb_pass(hazard: str) -> dict:
    return {"status": "no_issues", "hazard_type": hazard, "feedback_items": [], "manager_actions": [], "summary": {}}


@pytest.fixture
def runners():
    """装/卸 mock runner，避免污染其他测试。"""
    yield
    dispatcher.restore_runners()


# ============================================================
# P1-A：返工失败不得销毁先前成功的成果
# ============================================================


def test_返工失败后上一版成果仍可追溯(runners):
    """实测缺陷：返工前清空交付物 + 返工失败 → 五份成果全空、results_present 全 False。"""
    calls = {"data": 0}

    def data(state):
        calls["data"] += 1
        if calls["data"] > 1:
            raise RuntimeError("返工时取数失败")
        return _data_deliverable(state["hazard_type"])

    dispatcher.set_runner(AGENT_DATA, data)
    dispatcher.set_runner(AGENT_RISK, lambda s: _risk_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_SIMULATION, lambda s: _sim_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_WARNING, lambda s: _warn_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_FEEDBACK, lambda s: _fb_rerun_data(s["hazard_type"]))

    r = run_manager_agent(HAZARD, task_type="full_analysis", region="波密", event_id="EVT-P1-A")
    report = r["final_report"]

    assert calls["data"] > 1, "本用例必须真的进入返工"
    superseded = report["superseded_results"]
    # 返工前成功过的交付物必须都还在存档里
    for agent in (AGENT_DATA, AGENT_RISK, AGENT_SIMULATION, AGENT_WARNING):
        assert agent in superseded, f"{agent} 的上一版交付物丢失：{sorted(superseded)}"
        assert superseded[agent]["result"], "存档不能是空壳"
    assert superseded[AGENT_DATA]["result"]["processed_data"]["events"][0]["event_id"] == "E1-v1"
    # 顶层 payload 也要能拿到（接口层/前端不必翻 final_report）；
    # 顶层是原始交付物，报告里是包了 status/superseded_by 的审计块，键集合必须一致。
    assert set(r["superseded_results"]) == set(superseded), "顶层 payload 必须带同样的存档键"
    assert r["superseded_results"][AGENT_DATA]["processed_data"]["events"][0]["event_id"] == "E1-v1"
    # 未解决问题里必须指明成果在哪
    assert any(i["type"] == "REWORK_RESULT_SUPERSEDED" for i in report["unresolved_issues"]), report["unresolved_issues"]
    # P1-D：返工失败属生产环节最终失败 → 必须转人工
    assert r["human_review_required"] is True


def test_返工成功后旧版只作存档(runners):
    """返工跑成：当前交付物是新结果，旧版仍在存档里但不进未解决问题。"""
    calls = {"data": 0}

    def data(state):
        calls["data"] += 1
        return _data_deliverable(state["hazard_type"], marker=f"v{calls['data']}")

    fb_calls = {"n": 0}

    def feedback(state):
        fb_calls["n"] += 1
        return _fb_rerun_data(state["hazard_type"]) if fb_calls["n"] == 1 else _fb_pass(state["hazard_type"])

    dispatcher.set_runner(AGENT_DATA, data)
    dispatcher.set_runner(AGENT_RISK, lambda s: _risk_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_SIMULATION, lambda s: _sim_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_WARNING, lambda s: _warn_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_FEEDBACK, feedback)

    r = run_manager_agent(HAZARD, task_type="full_analysis", region="波密", event_id="EVT-P1-A2")
    report = r["final_report"]

    assert r["task_status"] == "completed", r["error_message"]
    assert r["data_result"]["processed_data"]["events"][0]["event_id"] == "E1-v2", "当前结果必须是返工后的新版本"
    assert AGENT_DATA in report["superseded_results"], "旧版仍应留档供审计"
    assert not any(i["type"] == "REWORK_RESULT_SUPERSEDED" for i in report["unresolved_issues"])


# ============================================================
# P1-B：不可重试的错误不再重试
# ============================================================


class _NonRetryable(RuntimeError):
    """平台错误对象会带 retryable（aegis.errors.AegisError 同名字段）。"""

    retryable = False


def test_不可重试错误不重试(runners):
    calls = {"risk": 0}

    def risk(state):
        calls["risk"] += 1
        raise _NonRetryable("输入结构非法，重试无意义")

    dispatcher.set_runner(AGENT_DATA, lambda s: _data_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_RISK, risk)
    dispatcher.set_runner(AGENT_SIMULATION, lambda s: _sim_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_WARNING, lambda s: _warn_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_FEEDBACK, lambda s: _fb_pass(s["hazard_type"]))

    r = run_manager_agent(HAZARD, task_type="full_analysis", region="波密", event_id="EVT-P1-B1")

    assert calls["risk"] == 1, f"retryable=False 不得重试，实际调用 {calls['risk']} 次"
    types = [e["error_type"] for e in r["final_report"]["error_history"]]
    assert "MAX_RETRIES_EXCEEDED" not in types, "不可重试不是'重试耗尽'，不应记 MAX_RETRIES"
    assert "AGENT_EXECUTION_ERROR" in types, f"错误原因必须保留：{types}"
    assert r["human_review_required"] is True, "生产环节最终失败必须转人工复核"


def test_未标注retryable的错误仍按原逻辑重试(runners):
    """回归护栏：本地异常没有 retryable 字段 → 仍按 error_type 重试到上限。"""
    calls = {"risk": 0}

    def risk(state):
        calls["risk"] += 1
        raise RuntimeError("瞬时故障")

    dispatcher.set_runner(AGENT_DATA, lambda s: _data_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_RISK, risk)
    dispatcher.set_runner(AGENT_SIMULATION, lambda s: _sim_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_WARNING, lambda s: _warn_deliverable(s["hazard_type"]))
    dispatcher.set_runner(AGENT_FEEDBACK, lambda s: _fb_pass(s["hazard_type"]))

    run_manager_agent(HAZARD, task_type="full_analysis", region="波密", event_id="EVT-P1-B2")

    from aegis.agents.hazards.config import MANAGER_RETRY_CONFIG

    assert calls["risk"] == MANAGER_RETRY_CONFIG["risk_agent"] + 1, calls["risk"]


# ============================================================
# P1-C：静态目录不做无意义回环
# ============================================================


def _run_data_graph(monkeypatch, retrieve_counter: list) -> dict:
    """现编一张图（绕开 lru_cache 单例），统计 retrieve 次数。"""
    import importlib

    from aegis.agents.hazards.data_agent.graph import build_data_agent_graph

    graph_mod = importlib.import_module("aegis.agents.hazards.data_agent.graph")
    original = graph_mod.data_retrieve_node

    def counting(state):
        retrieve_counter.append(1)
        return original(state)

    monkeypatch.setattr(graph_mod, "data_retrieve_node", counting)
    graph = build_data_agent_graph()
    return graph.invoke(
        {
            "task": "取数",
            "hazard_type": HAZARD,
            "region": "波密",
            "research_intent": {},
            "data_requirement": {},
            "processing_plan": "",
            "raw_data": {},
            "processed_data": {},
            "data_quality": {},
            "missing_data": [],
            "data_sufficiency": {},
            "retry_count": 0,
            "next": "",
            "error_message": "",
            "status": "pending",
        }
    )


def test_静态目录只取数一次(monkeypatch):
    """历史目录是静态文件，重试不可能改变结果；旧实现空转 3 次并把 retry_count 虚增到 3。"""
    from aegis.agents.hazards.data_agent.tools import real_data_source as rds

    if not (rds.EXTRACT_ROOT / "泥石流").is_dir():
        pytest.skip("本机没有历史目录数据（data/zip_extract 未挂载）")
    counter: list = []
    final = _run_data_graph(monkeypatch, counter)

    assert len(counter) == 1, f"静态目录只应取数一次，实际 {len(counter)} 次"
    assert final.get("retry_count") == 0, f"retry_count 不应虚增：{final.get('retry_count')}"
    assert (final.get("processed_data") or {}).get("data_source") == "historical_catalog"


def test_目录缺失同样不空转(monkeypatch, tmp_path):
    from aegis.agents.hazards.data_agent.tools import real_data_source as rds

    monkeypatch.setattr(rds, "EXTRACT_ROOT", tmp_path)
    counter: list = []
    final = _run_data_graph(monkeypatch, counter)

    assert len(counter) == 1, f"目录缺失也不应回环重试，实际 {len(counter)} 次"
    assert final.get("retry_count") == 0
    assert (final.get("processed_data") or {}).get("data_source") == "catalog_missing"
    assert (final.get("data_sufficiency") or {}).get("sufficient") is False
