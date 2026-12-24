"""系统级不变量守卫（阶段 11：巩固全绿基线）。

【为什么需要】
  阶段 0–10 修的都是"某一处会误报/会编造/会丢数据"的缺陷；它们散落在各模块，
  靠各自的单元测试守着。这里再从**系统视角**钉一遍：跑一次真实闭环（在线源关闭、
  走真实历史目录），断言那些"无论如何都不许发生"的事。

【离线保证】conftest 默认关闭在线降水/气象/遥感/地形/重点区域，本文件不联网。

【红线】本文件只加断言，不放宽任何既有断言；不 mock 任何 Agent。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.manager_agent.main import run_manager_agent

HAZARD = "debris_flow"
REGION = "西藏波密"


@pytest.fixture(scope="module")
def report() -> dict:
    # 其他测试模块会用 dispatcher.set_runner 注入 mock 子图，且不一定还原；
    # 本文件必须跑**真实 Agent**，否则守卫会对着假数据"通过"或误报。
    from aegis.agents.hazards.manager_agent import dispatcher

    dispatcher.restore_runners()
    try:
        return run_manager_agent(
            HAZARD,
            task_type="full_analysis",
            region=REGION,
            user_request="评估降雨诱发泥石流风险并给出防范建议",
            event_id="EVT-INVARIANT",
        )
    finally:
        dispatcher.restore_runners()


def test_数据源不得为mock(report):
    processed = (report.get("data_result") or {}).get("processed_data") or {}

    assert processed.get("is_mock") is False
    assert processed.get("data_source") == "historical_catalog"
    assert "catalog_status" in processed, "目录可用性必须显式给出（缺失/为空/零命中要能区分）"


def test_跨区域案例不得计入本区统计(report):
    evidence = (report.get("data_result") or {}).get("historical_evidence") or {}
    events = ((report.get("data_result") or {}).get("processed_data") or {}).get("events") or []

    assert evidence.get("case_count") == len(events), "本区案例数必须等于本区事件数"
    for item in evidence.get("cross_region_analogs") or []:
        assert item.get("is_local") is False


def test_正式等级必须未定且定量被门控(report):
    risk = report.get("risk_result") or {}
    gate = risk.get("quantitative_gate") or {}

    assert risk.get("formal_risk_level") == "undetermined"
    assert risk.get("assessment_path") == "qualitative"
    assert gate.get("blocked") is True, "未通过准入时必须拦住定量引擎"
    assert gate.get("reasons"), "门控必须写明原因"
    assert (risk.get("assessment") or {}).get("assessment_status") != "scored"


def test_不得出现正式预警(report):
    warning = report.get("warning_result") or {}

    assert warning.get("official_warning_level") in (None, "")
    assert warning.get("warning_type") == "research_advisory"
    alert = warning.get("alert") or {}
    assert alert.get("is_official") is False


def test_建议不得冒充正式(report):
    advice = (report.get("final_report") or {}).get("response_advice") or {}

    assert advice.get("is_formal") is False
    assert advice.get("review_status") in ("ai_draft", "", None)


def test_叙述引用必须可解析且来源不编造(report):
    user_report = (report.get("final_report") or {}).get("user_report") or {}
    index = user_report.get("evidence_index") or []
    refs = {item.get("ref") for item in index}
    used = {ref for section in user_report.get("narrative") or [] for ref in (section.get("evidence_refs") or [])}

    assert used <= refs, f"悬空引用：{sorted(used - refs)}"
    for item in index:
        url = str(item.get("url") or "")
        assert url == "" or url.startswith("http"), f"来源链接不合法：{item.get('ref')} → {url}"


def test_报告必须带前端读取的键(report):
    final = report.get("final_report") or {}
    evidence = final.get("evidence_summary") or {}
    user_report = final.get("user_report") or {}

    # 这几个键各漏过一次（阶段 7 的 weather、阶段 9 的 remote_sensing），这里钉死
    assert "weather" in evidence
    assert "remote_sensing" in evidence
    assert isinstance(user_report.get("narrative"), list)
    assert isinstance(user_report.get("evidence_index"), list)
    assert isinstance(report.get("superseded_results"), dict)
    assert isinstance(report.get("region_filter"), dict)


def test_历史目录不得被当成监测数据告警(report):
    feedback = report.get("feedback_result") or {}
    bad = [
        item
        for item in feedback.get("feedback_items") or []
        if item.get("severity") in ("major", "critical")
    ]

    assert not bad, f"历史目录口径不得产生 major/critical 误报：{[i.get('description') for i in bad]}"


def test_执行记录与终态一致(report):
    final = report.get("final_report") or {}
    summary = final.get("execution_summary") or {}
    agent_status = final.get("agent_status") or {}
    completed = set(summary.get("completed_agents") or [])
    skipped = set(summary.get("skipped_agents") or [])
    failed = set(summary.get("failed_agents") or [])

    for agent, status in agent_status.items():
        if status == "skipped":
            assert agent in skipped, f"{agent} 标为 skipped 但未登记"
        if status == "failed":
            assert agent in failed, f"{agent} 标为 failed 但未登记"
        if status in ("success", "draft", "no_issues", "issues_found", "partial"):
            assert agent in completed, f"{agent} 状态 {status} 但未登记 completed"
    assert report.get("task_status") in {
        "completed",
        "partially_completed",
        "needs_human_review",
        "insufficient_data",
        "failed",
    }


def test_未解决问题必须可追溯到环节(report):
    for issue in (report.get("final_report") or {}).get("unresolved_issues") or []:
        assert issue.get("agent"), "未解决问题必须标明环节"
        assert issue.get("type"), "未解决问题必须标明类型"
        assert issue.get("message"), "未解决问题必须写明内容"
