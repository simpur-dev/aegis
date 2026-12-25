"""阶段 19 回归：正式报告导出与人工审核单（产品化 P6）。

覆盖：
  · 八段式报告能导出 Markdown / HTML，且**不新增结论**；
  · 建议段如实印出审核状态（AI 草稿 ≠ 正式建议）；
  · 未定级在导出件里仍然是"未定级"，不会被写成低风险；
  · 审核单里看得到：研判结果、证据来源、不确定性、待人工确认的问题；
  · 任务未完成时导出一律 409。
"""

from __future__ import annotations

from pathlib import Path

from aegis.agents.hazards.manager_agent.report_export import render_html, render_markdown
from aegis.api.routers.hazards import _review_analysis


def _document() -> dict:
    return {
        "schema": "aegis.report_document.v1",
        "disclaimer": "本报告只重排上游交付物中的事实",
        "capability_limits": ["历史案例是经验证据"],
        "sections": [
            {
                "id": "overview",
                "title": "一、任务概览",
                "hazard_type": "landslide",
                "region": "波密县",
                "research_goal": "分析波密县滑坡风险",
                "task_status": "completed",
                "finished_at": "2026-12-22T00:00:00Z",
                "human_review_required": False,
                "key_points": ["任务终态：completed"],
            },
            {
                "id": "study_area",
                "title": "二、研究区基本情况",
                "region_filter": {"mode": "spatial", "matched": 1, "text_matched": 22, "text_matched_outside_area": 21},
                "location": {
                    "precision": "exact",
                    "note": "精确=行政中心点表",
                    "source_name": "DataV",
                    "warnings": ["边缘区域可能落在研究区外"],
                },
                "map": {"available": True},
            },
            {
                "id": "hazard_assessment",
                "title": "三、风险研判",
                "formal_level": "undetermined",
                "formal_level_note": "证据不足时不给等级",
                "assessment_outcome": {"outcome": "insufficient_evidence", "label": "证据不足，无法判断", "reason": "决定性条件缺数据"},
                "evidence_sufficiency_label": "证据不足",
                "scope": "hazard_only",
                "conditions": [
                    {
                        "label": "当前降雨触发",
                        "role": "decisive",
                        "status": "unknown",
                        "evidence": "缺少降雨观测",
                        "criterion_basis": "Caine 1980",
                    }
                ],
                "uncertainties": ["缺少降雨观测"],
                "missing_key_data": ["当前降雨触发"],
            },
            {
                "id": "reasoning",
                "title": "四、风险推理过程",
                "steps": [{"signal": "unknown", "detail": "当前降雨触发：缺少降雨观测"}],
                "note": "没有依据的推断不写进推理链",
            },
            {
                "id": "advice",
                "title": "五、防灾减灾建议",
                "review_status": "ai_draft",
                "items": [
                    {"kind": "巡查", "text": "加强巡查", "basis_label": "依据：某规范", "hazard_factors": ["rainfall"], "is_formal": False}
                ],
                "notices": [],
            },
            {
                "id": "evidence",
                "title": "六、证据与数据来源",
                "local": {"available": True, "note": "空间口径"},
                "cross_region": {"available": False, "note": "仅供机理对照"},
                "academic": {"count": 2},
                "unverified": {"count": 4},
                "literature": {
                    "available": True,
                    "scope": "reference_only",
                    "records": [
                        {
                            "title": "Rainfall thresholds",
                            "year": 2021,
                            "doi": "10.1/x",
                            "source": "crossref",
                            "abstract_available": True,
                            "full_text_available": False,
                        }
                    ],
                },
                "gaps": ["本项目没有文献检索能力"],
            },
            {
                "id": "agent_records",
                "title": "七、智能体执行记录",
                "records": [{"cn_name": "数据智能体", "status": "completed", "attempts": 1, "summary": "命中 1 条"}],
            },
            {"id": "export", "title": "八、导出", "formats": [{"label": "Markdown"}]},
        ],
    }


# ============================================================
# 导出
# ============================================================


def test_markdown包含八段且不新增结论():
    text = render_markdown(_document())

    for title in ("任务概览", "研究区基本情况", "风险研判", "风险推理过程", "防灾减灾建议", "证据与数据来源", "智能体执行记录", "导出"):
        assert title in text
    assert "证据不足，无法判断" in text
    assert "undetermined" in text
    # 未定级不得被写成低风险
    assert "低风险" not in text.split("正式等级")[1].split("\n")[0]


def test_建议段如实印出审核状态():
    draft = render_markdown(_document())
    reviewed = render_markdown(_document(), review={"status": "published"})

    assert "AI 草稿" in draft and "不是正式建议" in draft
    assert "已发布（正式建议）" in reviewed


def test_文献记录带可追溯字段():
    text = render_markdown(_document())

    assert "Rainfall thresholds" in text
    assert "10.1/x" in text
    assert "crossref" in text
    assert "scope=reference_only" in text


def test_html可导出且含表格():
    html = render_html(_document())

    assert html.startswith("<!doctype html>")
    assert "<table>" in html
    assert "证据不足，无法判断" in html


# ============================================================
# 审核单
# ============================================================


def test_审核单看得到证据不确定性与待确认问题():
    payload = {
        "hazard_type": "landslide",
        "human_review_required": True,
        "risk_result": {"uncertainties": ["缺少降雨观测"]},
        "feedback_result": {
            "feedback_items": [
                {"category": "advice_factor_mismatch", "severity": "minor", "description": "建议未挂钩"},
                {"category": "data_quality_issue", "severity": "info", "description": "提示"},
            ]
        },
    }
    final_report = {
        "evidence_summary": {"missing_key_data": ["当前降雨触发"], "decisive_missing": ["当前降雨触发"], "cross_region_analogs": []},
        "research_evidence": {
            "local": {"region_scope": {"mode": "spatial"}},
            "academic": {"count": 2},
            "unverified": {"count": 4},
            "literature": {"records": [{"title": "T"}]},
            "gaps": ["没有文献检索能力"],
        },
        "assessment_outcome": {"outcome": "insufficient_evidence", "label": "证据不足，无法判断"},
        "unresolved_issues": [{"agent": "risk_agent", "type": "MISSING_DATA", "message": "缺降雨"}],
    }
    advice = {"review_analysis": {"risk_level": "undetermined", "conditions": []}}

    analysis = _review_analysis(payload, final_report, advice)

    assert analysis["assessment_outcome"]["outcome"] == "insufficient_evidence"
    assert analysis["uncertainties"] == ["缺少降雨观测"]
    assert analysis["missing_key_data"] == ["当前降雨触发"]
    assert analysis["evidence_sources"]["academic_count"] == 2
    assert analysis["evidence_sources"]["literature_count"] == 1
    # 只把可行动问题列为待确认（info 级提示不算）
    assert len(analysis["open_questions"]) == 1
    assert analysis["open_questions"][0]["category"] == "advice_factor_mismatch"
    assert analysis["unresolved_issues"]
    assert analysis["human_review_required"] is True


# ============================================================
# 导出端点
# ============================================================


async def test_任务未完成时导出409(tmp_path: Path):
    import httpx
    from fastapi import FastAPI

    from aegis.api.deps import get_container
    from aegis.api.routers.hazards import build_router
    from aegis.services.runs import RunService, RunStore, reset_run_service

    service = RunService(RunStore(tmp_path / "runs.sqlite"))
    record = service.store.create(request={})
    reset_run_service(service)

    class _Container:
        gateway = None

    app = FastAPI()
    app.include_router(build_router())
    app.dependency_overrides[get_container] = lambda: _Container()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/api/v1/hazards/runs/{record['run_id']}/export")
    reset_run_service(None)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "RUN_NOT_FINISHED"


async def test_报告文档导出端点():
    import httpx
    from fastapi import FastAPI

    from aegis.api.deps import get_container
    from aegis.api.routers.hazards import build_router

    class _Container:
        gateway = None

    app = FastAPI()
    app.include_router(build_router())
    app.dependency_overrides[get_container] = lambda: _Container()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/api/v1/hazards/reports/export", json={"report_document": _document(), "review": {"status": "reviewed"}}
        )

    assert response.status_code == 200
    body = response.json()
    assert "证据不足，无法判断" in body["markdown"]
    assert "已人工审核" in body["markdown"]
    assert body["html"].startswith("<!doctype html>")


def test_run_review_survives_restart_and_refreshes_report_and_export(tmp_path, monkeypatch):
    from aegis.api.routers.hazards import _register_review
    from aegis.services.review import store as reviews
    from aegis.services.runs import RunService, RunStore

    path = tmp_path / "runs.sqlite"
    runs = RunService(RunStore(path))
    run_id = runs.store.create(request={})["run_id"]
    payload = {
        "run_id": run_id,
        "event_id": "evt_test",
        "region": "波密",
        "hazard_type": "debris_flow",
        "final_report": {
            "assessment_outcome": {"label": "待复核"},
            "report_document": _document(),
            "response_advice": {"advice": [{"text": "原始建议"}]},
        },
        "warning_result": {
            "warning_type": "research_advisory",
            "alert": {},
            "prevention_advice": [{"text": "风险提示"}],
        },
    }
    first = reviews.ReviewStore(path)
    monkeypatch.setattr(reviews, "_review_store", first)
    _register_review(payload)
    _register_review(payload)
    assert len(first.list()) == 2
    runs.store.set_result(run_id, payload)
    advice = payload["final_report"]["response_advice"]["review_id"]
    warning = payload["warning_result"]["review_id"]
    assert first.get(warning)["ai_analysis"]["assessment_outcome"]["label"] == "待复核"
    assert first.get(warning)["kind"] == "warning"
    assert first.get(advice)["run_id"] == run_id
    first.act(advice, action="modify", reviewer="reviewer", advice=[{"text": "审核修订文本"}])
    first.act(warning, action="reject", reviewer="reviewer")
    first.close()

    reopened = reviews.ReviewStore(path)
    monkeypatch.setattr(reviews, "_review_store", reopened)
    try:
        result = runs.report(run_id)
        assert result["warning_result"]["alert"]["review_status"] == "rejected"
        assert result["final_report"]["response_advice"]["review_status"] == "reviewed"
        markdown = render_markdown(result["final_report"]["report_document"])
        assert "已人工审核" in markdown and "审核修订文本" in markdown
        assert runs.store.get(run_id)["result"]["final_report"]["response_advice"]["advice"][0]["text"] == "原始建议"
        assert reopened.get(advice)["ai_advice"]["advice"][0]["text"] == "原始建议"
        other = runs.store.create(request={})["run_id"]
        runs.store.set_result(other, payload)
        assert runs.report(other)["final_report"]["response_advice"]["review_status"] == "unavailable"
    finally:
        reopened.close()
