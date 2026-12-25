"""Simulation professional 模式：模型准入、定性情景、五灾种隔离与数据传递测试。"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.simulation_agent.agent import ScenarioSimAgent
from aegis.agents.hazards.simulation_agent.professional import MODEL_REGISTRY, run_professional_simulation
from aegis.agents.hazards.simulation_agent.tools.hazard_model_router import professional_requirements

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def _data_result(hazard: str = "debris_flow") -> dict:
    return {
        "region": "波密",
        "research_intent": {"focus": "risk_level", "triggers": ["rainfall"], "time_window_days": 3},
        "historical_evidence": {
            "case_count": 2 if hazard == "debris_flow" else 0,
            "trigger_profile": {"rainfall": 2} if hazard == "debris_flow" else {},
            "reference_cases": [{"event_id": "6119"}, {"event_id": "5039"}],
        },
        "environment": {
            "precipitation": {
                "sum_24h_mm": 2.1,
                "sum_window_mm": 2.3,
                "max_hourly_mm": 0.2,
                "window_hours": 72,
                "complete": True,
                "data_kind": "recent_model_past",
                "source_url": "https://api.open-meteo.com/v1/forecast",
            }
        },
        "terrain": {
            "available": True,
            "elevation_statistics": {"elevation_m": {"min": 2688, "max": 5308, "relief_m": 2620}},
            "terrain_features": {"slope": {"mean_deg": 30.85, "max_deg": 75.68}},
            "hydrological_features": {
                "available": True,
                "basin": {"area_km2": 1.228},
                "channel": {"main_length_km": 2.34, "gradient": {"m_per_km": 473.6}},
            },
        },
        "danger_zones": {
            "available": True,
            "zone_counts": {"historical": 1, "terrain_focus": 2, "potential_impact": 0, "total": 3},
            "zones": [
                {
                    "area_id": "DF-H1",
                    "category": "historical",
                    "identification_method": "historical_debris_flow_cluster",
                    "center_coordinates": {"latitude": 29.79, "longitude": 95.80},
                    "geometry": {"type": "Point"},
                },
            ],
        },
    }


def _risk_result(hazard: str = "debris_flow") -> dict:
    return {
        "hazard_type": hazard,
        "risk_level": "undetermined",
        "formal_risk_level": "undetermined",
        "attention": {"level": "priority_attention" if hazard == "debris_flow" else "undetermined"},
        "professional_assessment": {
            "risk_level": "undetermined",
            "missing_data": ["sediment_supply", "channel_blockage"] if hazard == "debris_flow" else ["specialist_data"],
            "indicator_observations": [
                {"key": "rainfall_mm_h", "status": "observed", "value": 0.2},
                {"key": "basin_area_km2", "status": "observed", "value": 1.228},
            ],
        },
    }


class TestAdmission:
    def test_all_hazards_reject_quantitative_and_stay_qualitative(self) -> None:
        for hazard in HAZARDS:
            result = run_professional_simulation("task", _data_result(hazard), _risk_result(hazard), hazard)
            assert result["simulation_mode"] == "qualitative_scenario"
            assert result["model_version"] == "QUAL-SCENARIO-v1"
            assert result["is_mock"] is False
            assert result["candidate_model"]["integration_status"] == "candidate_not_integrated"
            assert result["candidate_model"]["admission"]["admitted"] is False
            assert result["candidate_model"]["admission"]["missing_inputs"]
            assert result["simulation_outputs"]["numeric_outputs"] is None

    def test_candidate_model_is_hazard_specific(self) -> None:
        for hazard in HAZARDS:
            result = run_professional_simulation("task", _data_result(hazard), _risk_result(hazard), hazard)
            assert result["candidate_model"]["model_id"] == MODEL_REGISTRY[hazard][0]["model_id"]
            assert result["candidate_model"]["model_id"] not in {
                MODEL_REGISTRY[other][0]["model_id"] for other in HAZARDS if other != hazard
            }

    def test_missing_parameters_are_reported_not_defaulted(self) -> None:
        result = run_professional_simulation("task", _data_result("debris_flow"), _risk_result("debris_flow"), "debris_flow")
        missing = result["candidate_model"]["admission"]["missing_inputs"]
        assert any(item.startswith("parameter:") for item in missing)
        assert "rheology" in " ".join(missing) or "roughness" in " ".join(missing)
        assert result["parameter_sources"] == []


class TestQualitativeScenarios:
    def test_scenarios_have_evidence_and_no_numeric_predictions(self) -> None:
        result = run_professional_simulation("task", _data_result(), _risk_result(), "debris_flow")
        assert result["scenarios"] if "scenarios" in result else result["scenario_definitions"]
        for sc in result["scenario_definitions"]:
            assert sc["premise"]
            assert sc["evidence"]
            assert sc["assumptions"]
            assert sc["evolution"]
            assert sc["missing_data"]
            assert sc["is_numeric_prediction"] is False
            assert "probability" not in {k.lower() for k in sc}
        assert result["simulation_outputs"]["numeric_outputs"] is None
        assert "不输出" in result["simulation_outputs"]["note"]

    def test_debris_has_blockage_scenario(self) -> None:
        result = run_professional_simulation("task", _data_result(), _risk_result(), "debris_flow")
        titles = " ".join(sc["title"] for sc in result["scenario_definitions"])
        assert "堵塞" in titles or "物源" in titles
        assert len(result["scenario_definitions"]) >= 3

    def test_lake_and_avalanche_have_chain_scenario(self) -> None:
        lake = run_professional_simulation("task", _data_result("lake_outburst"), _risk_result("lake_outburst"), "lake_outburst")
        av = run_professional_simulation("task", _data_result("avalanche"), _risk_result("avalanche"), "avalanche")
        assert any("链" in sc["title"] or "入湖" in sc["title"] for sc in lake["scenario_definitions"])
        assert any("链" in sc["title"] or "入湖" in sc["title"] for sc in av["scenario_definitions"])

    def test_research_focus_changes_scenarios(self) -> None:
        base = _data_result()
        base["research_intent"] = {"focus": "prevention", "triggers": ["rainfall"]}
        result = run_professional_simulation("task", base, _risk_result(), "debris_flow")
        text = " ".join(str(sc["monitoring_indicators"]) for sc in result["scenario_definitions"])
        assert "防范" in text

        comparison = _data_result()
        comparison["research_intent"] = {"focus": "case_comparison", "triggers": ["rainfall"]}
        result2 = run_professional_simulation("task", comparison, _risk_result(), "debris_flow")
        assert any("历史案例对比" in str(sc["evidence"]) for sc in result2["scenario_definitions"])

    def test_areas_are_candidates_not_simulated_extent(self) -> None:
        result = run_professional_simulation("task", _data_result(), _risk_result(), "debris_flow")
        for sc in result["scenario_definitions"]:
            for area in sc["possible_spatial_areas"]:
                assert "候选" in area["note"]
        assert "候选" in result["spatial_outputs"]["note"]


class TestEntryAndContract:
    def test_run_simulation_agent_professional_mode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from aegis.agents.hazards.simulation_agent.main import run_simulation_agent

        monkeypatch.setenv("AEGIS_SIMULATION_MODE", "professional")
        result = run_simulation_agent("task", _data_result(), _risk_result(), "debris_flow")
        assert result["simulation_mode"] == "qualitative_scenario"
        assert result["model_info"]["is_mock"] is False
        assert result["simulation_results"]

    def test_contract_keeps_mode_and_mock_flag(self) -> None:
        result = run_professional_simulation("task", _data_result(), _risk_result(), "debris_flow")
        contract = ScenarioSimAgent._to_contract(result, hazard_type="debris_flow")
        assert contract["is_mock"] is False
        assert contract["simulation_mode"] == "qualitative_scenario"
        assert contract["is_real_prediction"] is False
        assert contract["qualitative_scenarios"]

    def test_professional_router_metadata(self) -> None:
        meta = professional_requirements("debris_flow")
        assert meta["model_version"] == "QUAL-SCENARIO-v1"
        assert meta["simulation_mode"] == "qualitative_scenario"
        assert meta["is_mock"] is False
