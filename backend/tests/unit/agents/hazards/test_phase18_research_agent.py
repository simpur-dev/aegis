"""阶段 18 回归：独立的研究腿（产品化 P0-5）。

覆盖：
  - 四类依据**分开**呈现：本地证据／跨区参考／学术依据／未核实，不混成一个列表；
  - 只有空间口径的历史案例才算本地证据（文本口径/全国口径一律不算）；
  - 跨区参考逐条 is_local=false（上游标错也要纠正）；
  - 判据带来源与适用限制，且只支持、不否定；
  - 没有文献检索能力必须如实写进缺口（不编造引用）；
  - 灾种只能是注册表的五类；
  - 这条腿确实被编排进了 Manager（计划、调度、核验、报告）。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.hazard_registry import SUPPORTED_HAZARDS, UnsupportedHazardError
from aegis.agents.hazards.manager_agent import dispatcher
from aegis.agents.hazards.manager_agent.planner import TASK_TYPE_PLANS
from aegis.agents.hazards.manager_agent.state import (
    AGENT_DATA,
    AGENT_FEEDBACK,
    AGENT_ORDER,
    AGENT_RESEARCH,
    AGENT_RESULT_KEY,
    AGENT_RISK,
    SUCCESS_STATUSES,
)
from aegis.agents.hazards.research_agent import run_research_agent


def _data_result(scope_mode: str = "spatial", case_count: int = 2, analogs: list | None = None) -> dict:
    return {
        "historical_evidence": {
            "case_count": case_count,
            "region_scope": {"mode": scope_mode, "region": "西藏林芝市波密县"},
            "time_span": {"earliest_year": 2000, "latest_year": 2020},
            "reference_cases": [{"event_id": f"E-{i}", "time": "2015-01-01"} for i in range(case_count)],
            "cross_region_analogs": analogs if analogs is not None else [],
        }
    }


# ============================================================
# 四类依据分开
# ============================================================


def test_四类依据都在且彼此分开():
    result = run_research_agent("研究滑坡", "landslide", "西藏林芝市波密县", data_result=_data_result())

    classes = result["evidence_classes"]
    # 阶段 19 / P5 起多了外部文献一类（与研究区证据分开，scope=reference_only）
    assert set(classes) == {"local", "cross_region", "academic", "unverified", "literature"}
    assert classes["literature"]["scope"] == "reference_only"
    assert result["status"] == "success"
    assert result["is_mock"] is False


def test_空间口径才算本地证据():
    spatial = run_research_agent("", "landslide", "波密县", data_result=_data_result("spatial", 2))
    assert spatial["evidence_classes"]["local"]["available"] is True

    text = run_research_agent("", "landslide", "波密县", data_result=_data_result("text", 22))
    assert text["evidence_classes"]["local"]["available"] is False, "文本匹配的案例不是本地证据"
    assert text["evidence_classes"]["local"]["case_count"] == 22, "计数如实保留，只是不能当本地证据"
    assert any("不是空间过滤后的研究区口径" in gap for gap in text["gaps"])


def test_零案例不等于没有依据但必须记缺口():
    result = run_research_agent("", "landslide", "波密县", data_result=_data_result("spatial", 0))

    assert result["evidence_classes"]["local"]["available"] is False
    assert any("没有检索到同类历史案例" in gap for gap in result["gaps"])
    assert "不等于该区域不会发生" in "".join(result["gaps"])


def test_跨区参考逐条标为非本地():
    analogs = [
        {"case_id": "a1", "is_local": False},
        {"case_id": "a2"},  # 上游没标
        {"case_id": "a3", "is_local": True},  # 上游标错
    ]
    result = run_research_agent("", "landslide", "波密县", data_result=_data_result("spatial", 1, analogs))

    cases = result["evidence_classes"]["cross_region"]["cases"]
    assert cases and all(case["is_local"] is False for case in cases)
    assert any("重新标注" in note for note in result["notes"])


def test_跨区参考不得混入本地证据():
    analogs = [{"case_id": "a1", "is_local": False}]
    result = run_research_agent("", "landslide", "波密县", data_result=_data_result("spatial", 1, analogs))

    local_ids = {case.get("event_id") for case in result["evidence_classes"]["local"]["cases"]}
    cross_ids = {case.get("case_id") for case in result["evidence_classes"]["cross_region"]["cases"]}
    assert not (local_ids & cross_ids)


# ============================================================
# 学术依据与未核实
# ============================================================


def test_已核验条目进学术依据_未核验条目单列():
    result = run_research_agent("", "avalanche", "波密县", data_result=_data_result())

    academic = result["evidence_classes"]["academic"]["entries"]
    unverified = result["evidence_classes"]["unverified"]["entries"]
    assert academic, "雪崩有已核验的知识库条目"
    for entry in academic:
        status = str(entry.get("verification_status") or "")
        assert "verified" in status and "pending" not in status
    for entry in unverified:
        status = str(entry.get("verification_status") or "")
        source_type = str(entry.get("source_type") or "")
        assert not (
            "verified" in status and "pending" not in status and source_type in ("literature", "standard", "international_framework")
        )


def test_判据带来源与适用限制且只支持不否定():
    result = run_research_agent("", "landslide", "波密县", data_result=_data_result())

    criteria = result["criteria"]
    assert criteria, "滑坡有登记的文献判据"
    for item in criteria:
        assert item["support_only"] is True
        assert item["citation"] or item["url"] or item["doi"], "判据必须带来源"
        assert item["limitations"], "判据必须带适用限制"
        assert item["applies_to"]


def test_判据按灾种取用_不串灾种():
    result = run_research_agent("", "avalanche", "波密县", data_result=_data_result())
    ids = {item["id"] for item in result["criteria"]}

    assert "NHESS_2023_NEW_SNOW" in ids
    assert "CAINE_1980" not in ids, "降雨判据不适用于雪崩"


def test_没有文献检索能力如实记缺口(monkeypatch):
    monkeypatch.setenv("AEGIS_LITERATURE_ENABLED", "0")
    result = run_research_agent("", "landslide", "波密县", data_result=_data_result())
    assert any("没有文献检索能力" in gap for gap in result["gaps"])


def test_机制描述标注为转引而非实测():
    result = run_research_agent("", "debris_flow", "波密县", data_result=_data_result())
    for item in result["mechanisms"]:
        assert item["source"] == "hazard_data_registry"
        assert "非本项目实测" in item["note"]


# ============================================================
# 灾种范围
# ============================================================


def test_五类灾种都能跑():
    for hazard in SUPPORTED_HAZARDS:
        result = run_research_agent("", hazard, "波密县", data_result=_data_result())
        assert result["hazard_type"] == hazard
        assert result["status"] in SUCCESS_STATUSES[AGENT_RESEARCH] | {"partial"}


def test_范围外灾种被拒绝():
    with pytest.raises(UnsupportedHazardError):
        run_research_agent("", "volcano", "波密县")


# ============================================================
# 已接进 Manager 编排
# ============================================================


def test_研究腿在调度顺序里位于取数之后风险之前():
    order = AGENT_ORDER
    assert order.index(AGENT_DATA) < order.index(AGENT_RESEARCH) < order.index(AGENT_RISK)
    assert AGENT_RESULT_KEY[AGENT_RESEARCH] == "research_result"


def test_风险研判类任务必须先跑研究腿并过证据核查():
    assert TASK_TYPE_PLANS["risk_only"] == [AGENT_DATA, AGENT_RESEARCH, AGENT_RISK, AGENT_FEEDBACK]
    assert AGENT_RESEARCH in TASK_TYPE_PLANS["full_analysis"]


def test_调度器注册了研究腿且它不走总线():
    assert AGENT_RESEARCH in dispatcher.AGENT_RUNNERS
    assert AGENT_RESEARCH not in dispatcher.BUS_LEGS
    assert AGENT_RESEARCH in dispatcher.LOCAL_ONLY_LEGS


def test_总线接法遇到本地腿退本地直调():
    """没有总线映射的腿不得硬发一条注定 no_agent 的请求。"""
    calls: list[str] = []

    def _fake_runner(state):
        calls.append("local")
        return {"status": "success", "hazard_type": state["hazard_type"], "evidence_classes": {}}

    original = dispatcher.AGENT_RUNNERS[AGENT_RESEARCH]
    dispatcher.AGENT_RUNNERS[AGENT_RESEARCH] = _fake_runner
    try:
        out = dispatcher.dispatch_over_bus(AGENT_RESEARCH, {"hazard_type": "landslide"}, object(), trace_id="trc_x")  # type: ignore[arg-type]
    finally:
        dispatcher.AGENT_RUNNERS[AGENT_RESEARCH] = original

    assert calls == ["local"]
    assert out["status"] == "success"
