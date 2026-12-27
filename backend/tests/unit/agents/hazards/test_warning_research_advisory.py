"""Warning 研究性风险提示、知识库检索、正式/研究区分与审核测试。"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.response_kb import search_knowledge
from aegis.agents.hazards.warning_agent.main import run_warning_agent
from aegis.agents.hazards.warning_agent.research_advisory import build_research_advisory
from aegis.services.review.store import DRAFT, PENDING, PUBLISHED, REVIEWED, ReviewConflict, ReviewPublished, ReviewStore

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def _state(hazard: str = "debris_flow", risk_level: str = "undetermined") -> dict:
    return {
        "hazard_type": hazard,
        "task": "分析波密县近期强降雨条件下泥石流风险",
        "risk_result": {
            "status": "success",
            "hazard_type": hazard,
            "risk_level": risk_level,
            "formal_risk_level": risk_level,
            "limited_assessment": True,
            "assessment": {"assessment_status": "insufficient_data"},
            "missing_info": ["sediment_supply", "channel_blockage"],
            "professional_assessment": {
                "risk_level": risk_level,
                "missing_data": ["sediment_supply", "channel_blockage"],
                "indicator_coverage": {"ratio": 0.7, "observed": 7, "total": 10},
            },
            "uncertainty": ["没有本地降雨阈值"],
        },
        "data_result": {
            "region": "波密",
            "research_intent": {"focus": "risk_level", "triggers": ["rainfall"], "time_window_days": 3},
            "historical_evidence": {
                "case_count": 2,
                "trigger_profile": {"rainfall": 2},
                "matched_trigger_events": 2,
                "reference_cases": [{"event_id": "6119"}, {"event_id": "5039"}],
            },
            "environment": {
                "precipitation": {
                    "sum_24h_mm": 2.1,
                    "sum_window_mm": 2.3,
                    "window_hours": 72,
                    "complete": True,
                    "data_kind": "recent_model_past",
                    "is_observation": False,
                    "source_url": "https://api.open-meteo.com/v1/forecast",
                },
                "unavailable": [],
            },
            "terrain": {
                "available": True,
                "elevation_statistics": {"elevation_m": {"min": 2688, "max": 5308}},
                "terrain_features": {"slope": {"mean_deg": 30.85}},
                "hydrological_features": {"available": True, "basin": {"area_km2": 1.228}},
            },
            "danger_zones": {
                "available": True,
                "zone_counts": {"historical": 2, "terrain_focus": 2, "potential_impact": 0, "total": 4},
                "zones": [
                    {
                        "area_id": "DF-H1",
                        "category": "historical",
                        "identification_method": "historical_debris_flow_cluster",
                        "center_coordinates": {"latitude": 29.79, "longitude": 95.80},
                    },
                    {
                        "area_id": "DF-T1",
                        "category": "terrain_focus",
                        "identification_method": "dem_channel_gradient",
                        "center_coordinates": {"latitude": 29.92, "longitude": 95.83},
                    },
                ],
            },
            "processed_data": {"events": [], "data_source": "historical_catalog", "is_mock": False},
        },
        "simulation_result": {
            "status": "success",
            "simulation_mode": "qualitative_scenario",
            "simulation_status": "completed_qualitative",
            "scenario_definitions": [
                {"scenario_id": "SC-02", "title": "降雨持续增强", "premise": "在现有降雨基础上继续增强"},
                {"scenario_id": "SC-04", "title": "降雨增强 + 沟道堵塞/物源补给", "premise": "假设沟道堵塞"},
            ],
            "missing_data": ["parameter:rheology"],
            "simulation_outputs": {"numeric_outputs": None},
        },
    }


class TestKnowledgeBase:
    def test_each_hazard_has_four_entries(self) -> None:
        for hazard in HAZARDS:
            entries = search_knowledge(hazard, "降雨 监测 沟道 冰湖", limit=20)
            assert len(entries) >= 4, hazard
            assert all(hazard in e["hazard_types"] for e in entries)

    def test_no_cross_hazard_entries(self) -> None:
        debris = search_knowledge("debris_flow", "", limit=20)
        assert all("debris_flow" in e["hazard_types"] for e in debris)
        assert all("landslide" not in e["hazard_types"] for e in debris)

    def test_entries_have_required_contract_fields(self) -> None:
        required = {
            "knowledge_id",
            "hazard_type",
            "disaster_stage",
            "applicable_scenario",
            "applicable_conditions",
            "monitoring_indicators",
            "prevention_measures",
            "applicable_region",
            "source_name",
            "source_document",
            "source_url",
            "publication_date",
            "version",
            "limitations",
            "verification_status",
        }
        for hazard in HAZARDS:
            entries = search_knowledge(hazard, "", limit=20)
            assert entries
            for entry in entries:
                assert required <= set(entry)


class TestResearchAdvisory:
    def test_undetermined_yields_research_advisory_not_official(self) -> None:
        result = run_warning_agent(
            "分析",
            "debris_flow",
            risk_result=_state()["risk_result"],
            data_result=_state()["data_result"],
            simulation_result=_state()["simulation_result"],
        )
        assert result["status"] == "draft"
        assert result["warning_type"] == "research_advisory"
        assert result["official_warning_level"] is None
        assert result["alert"]["is_official"] is False
        assert result["is_mock"] is False
        assert result["review_status"] == "draft"
        assert result["prevention_advice"]
        assert result["matched_knowledge"]
        assert result["advice_sources"]
        assert result["missing_data"]
        required_fields = [
            "region",
            "research_focus",
            "evidence_summary",
            "historical_evidence",
            "environmental_evidence",
            "spatial_evidence",
            "simulation_evidence",
            "matched_knowledge",
            "prevention_advice",
            "advice_sources",
            "unsupported_claims",
            "missing_data",
            "uncertainty",
            "review_status",
            "review_history",
            "is_mock",
        ]
        assert all(key in result for key in required_fields)

    def test_advice_contains_real_evidence_and_no_official_orders(self) -> None:
        advisory = build_research_advisory(_state())
        text = " ".join(item["text"] for item in advisory["prevention_advice"])
        assert "DF-H1" in text or "DF-T1" in text
        assert "2.3" in text or "72h" in text
        assert "降雨持续增强" in text
        for forbidden in ("红色预警", "一级预警", "立即撤离", "封闭道路", "强制转移"):
            assert forbidden not in text
        assert all(item["kb_ref"] for item in advisory["prevention_advice"])
        known_ids = {e["knowledge_id"] for e in advisory["matched_knowledge"]}
        assert all(item["kb_ref"] in known_ids for item in advisory["prevention_advice"])

    def test_user_focus_changes_query_and_advice(self) -> None:
        base = _state()
        base["data_result"]["research_intent"] = {"focus": "risk_level", "triggers": ["rainfall"]}
        prevention = build_research_advisory(base)
        base2 = _state()
        base2["data_result"]["research_intent"] = {"focus": "case_comparison", "triggers": ["rainfall"]}
        comparison = build_research_advisory(base2)
        assert prevention["research_focus"] == "risk_level"
        assert comparison["research_focus"] == "case_comparison"
        assert prevention["knowledge_query"] != comparison["knowledge_query"]

    def test_no_evidence_returns_insufficient(self) -> None:
        result = run_warning_agent(
            "分析",
            "debris_flow",
            risk_result={
                "status": "success",
                "hazard_type": "debris_flow",
                "risk_level": "undetermined",
                "limited_assessment": True,
                "assessment": {"assessment_status": "insufficient_data"},
            },
            data_result={},
            simulation_result={},
        )
        assert result["status"] == "insufficient_data"
        assert "research_advisory" not in str(result.get("warning_type"))


@pytest.mark.parametrize("hazard", HAZARDS)
def test_each_hazard_gets_its_own_advisory_and_knowledge(hazard: str) -> None:
    advisory = build_research_advisory(_state(hazard=hazard))
    assert advisory["warning_type"] == "research_advisory"
    assert advisory["official_warning_level"] is None
    assert advisory["matched_knowledge"]
    assert advisory["prevention_advice"]
    assert all(e["hazard_types"] == [hazard] for e in advisory["matched_knowledge"])
    assert all(e["kb_ref"] for e in advisory["prevention_advice"])


class TestFormalDraftPath:
    def test_rule_based_draft_is_not_official(self) -> None:
        state = _state(risk_level="medium")
        risk = state["risk_result"]
        risk["limited_assessment"] = False
        risk["assessment"] = {"assessment_status": "scored"}
        result = run_warning_agent(
            "分析", "debris_flow", risk_result=risk, data_result=state["data_result"], simulation_result=state["simulation_result"]
        )
        # 规则映射仍是草稿，official_warning_level 不得冒充正式等级
        assert result["status"] in ("draft", "validation_failed")
        assert result.get("warning_type") == "rule_based_draft"
        assert result.get("official_warning_level") is None
        required_fields = [
            "region",
            "research_focus",
            "evidence_summary",
            "historical_evidence",
            "environmental_evidence",
            "spatial_evidence",
            "simulation_evidence",
            "matched_knowledge",
            "prevention_advice",
            "advice_sources",
            "unsupported_claims",
            "missing_data",
            "uncertainty",
            "review_status",
            "review_history",
            "is_mock",
        ]
        assert all(key in result for key in required_fields)


class TestReviewStore:
    def test_api_registers_warning_advisory(self) -> None:
        from aegis.api.routers.hazards import _register_review
        from aegis.services.review import get_review_store

        payload: dict = {"event_id": "E-WARN", "hazard_type": "debris_flow", "region": "波密"}
        advisory = build_research_advisory(_state())
        payload["warning_result"] = advisory
        _register_review(payload)
        warning = payload["warning_result"]
        assert warning["warning_type"] == "research_advisory"
        assert warning["review_id"]
        assert warning["review_status"] == "ai_draft"
        assert get_review_store().list(status="ai_draft")
        actions = get_review_store().list(status="ai_draft")[0]["history"]
        assert any(h["action"] == "created" for h in actions)

    def test_review_lifecycle_and_records(self) -> None:
        store = ReviewStore()
        item = store.create(
            event_id="E1",
            hazard_type="debris_flow",
            region="波密",
            ai_analysis={"risk": "undetermined"},
            ai_advice={"advice": [{"text": "巡查沟口"}], "knowledge_refs": [{"id": "kb_debris_monitor"}]},
        )
        assert item["status"] == DRAFT
        assert item["ai_advice"]["advice"][0]["text"] == "巡查沟口"
        pending = store.act(item["review_id"], action="request_more_evidence", reviewer="reviewer-a", note="缺物源")
        assert pending["status"] == PENDING
        assert pending["history"][-1]["action"] == "request_more_evidence"
        reviewed = store.act(item["review_id"], action="approve", reviewer="reviewer-a", note="通过")
        assert reviewed["status"] == REVIEWED
        published = store.act(item["review_id"], action="publish", reviewer="reviewer-a")
        assert published["status"] == PUBLISHED
        for action in ("reject", "regenerate", "approve", "publish", "request_more_evidence", "modify"):
            with pytest.raises(ReviewPublished):
                store.act(item["review_id"], action=action, reviewer="reviewer-b")
        with pytest.raises(ReviewConflict):
            store.act(item["review_id"], action="reject", reviewer="reviewer-b", expected_revision=1)
        revision = store.act(item["review_id"], action="revise", reviewer="reviewer-b")
        assert revision["revision_of"] == item["review_id"]
        assert revision["status"] == DRAFT and not revision["published_at"] and not revision["reviewed_at"]
        assert store.act(item["review_id"], action="revise", reviewer="reviewer-b") == revision
        assert store.get(item["review_id"]) == published

    def test_draft_cannot_publish(self) -> None:
        store = ReviewStore()
        item = store.create(
            event_id="E2",
            hazard_type="debris_flow",
            region="波密",
            ai_analysis={},
            ai_advice={"advice": [{"text": "x"}], "knowledge_refs": []},
        )
        result = store.act(item["review_id"], action="publish", reviewer="r")
        assert result["status"] == DRAFT
        assert result["history"][-1]["action"] == "publish_rejected"
