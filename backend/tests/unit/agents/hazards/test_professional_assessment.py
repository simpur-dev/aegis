"""专业评价层：定量准入、五灾种指标隔离、定性关注度与数据传递测试。"""

from __future__ import annotations

from aegis.agents.hazards.risk_agent.professional import build_professional_assessment
from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def _context() -> dict:
    return {
        "terrain": {
            "available": True,
            "elevation_statistics": {"elevation_m": {"min": 2700, "max": 5300, "relief_m": 2600, "mean": 3700}},
            "terrain_features": {
                "slope": {"mean_deg": 30.85, "max_deg": 75.68},
                "aspect": {"dominant": "N"},
                "curvature": {"mean_per_m": 0.0001},
            },
            "hydrological_features": {
                "available": True,
                "basin": {"area_km2": 1.228, "outlet": {"latitude": 29.93, "longitude": 95.83, "elevation_m": 3864}},
                "channel": {"main_length_km": 2.34, "gradient": {"m_per_km": 473.6}},
            },
        },
        "environment": {
            "precipitation": {
                "sum_24h_mm": 2.1,
                "sum_window_mm": 2.3,
                "max_hourly_mm": 0.2,
                "window_hours": 72,
                "complete": True,
                "data_kind": "recent_model_past",
                "is_observation": False,
                "is_forecast": False,
                "source_url": "https://api.open-meteo.com/v1/forecast",
            },
            "unavailable": [],
        },
        "danger_zones": {
            "available": True,
            "zone_counts": {"historical": 2, "terrain_focus": 2, "potential_impact": 0, "total": 4},
            "zones": [
                {"area_id": "DF-H1", "category": "historical", "terrain_evidence": {"elevation_m": 2927}},
                {"area_id": "DF-T1", "category": "terrain_focus", "terrain_evidence": {"cell_count": 10}},
            ],
        },
        "historical_evidence": {
            "case_count": 2,
            "trigger_profile": {"rainfall": 2},
            "matched_trigger_events": 2,
            "reference_cases": [{"event_id": "6119"}, {"event_id": "5039"}],
        },
    }


def _qualitative(hazard: str, context: dict, *, rain: bool = True) -> dict:
    environment = dict(context["environment"])
    if not rain:
        environment = {"precipitation": {}, "unavailable": [{"name": "precip_hourly_live", "reason": "不可用"}]}
    return qualitative_assessment(
        hazard,
        context["historical_evidence"],
        environment,
        {"focus": "risk_level", "triggers": ["rainfall"]},
        region="波密",
        danger_zones=context["danger_zones"],
        terrain=context["terrain"],
    )


class TestQuantitativeGate:
    def test_all_five_keep_undefined_without_qualified_method(self) -> None:
        context = _context()
        for hazard in HAZARDS:
            result = build_professional_assessment(hazard, region="波密", context=context, qualitative=_qualitative(hazard, context))
            assert result["assessment_mode"] == "qualitative"
            assert result["risk_level"] == "undetermined"
            assert result["quantitative"]["method_ready"] is False
            assert result["quantitative"]["status"] == "method_unavailable"
            assert result["quantitative"]["missing_requirements"], hazard
            assert "undetermined" in result["risk_level_basis"]

    def test_standard_sources_are_hazard_specific(self) -> None:
        context = _context()
        cases = {
            "landslide": {"DZ/T 0438-2023", "GB/T 40112-2021"},
            "rockfall": {"DZ/T 0438-2023", "GB/T 40112-2021"},
            "debris_flow": {"DZ/T 0438-2023", "DZ/T 0220-2006", "DZ/T 0449-2023"},
            "avalanche": {"DZ/T 0438-2023"},
            "lake_outburst": {"DZ/T 0438-2023"},
        }
        for hazard, expected in cases.items():
            result = build_professional_assessment(hazard, region="波密", context=context, qualitative=_qualitative(hazard, context))
            codes = {s.get("code") for s in result["standard_or_model_source"] if s.get("code")}
            assert expected <= codes, hazard

    def test_indicators_do_not_cross_hazards(self) -> None:
        context = _context()
        debris = build_professional_assessment("debris_flow", context=context, qualitative=_qualitative("debris_flow", context))
        landslide = build_professional_assessment("landslide", context=context, qualitative=_qualitative("landslide", context))
        lake = build_professional_assessment("lake_outburst", context=context, qualitative=_qualitative("lake_outburst", context))
        debris_keys = {row["key"] for row in debris["indicator_observations"]}
        landslide_keys = {row["key"] for row in landslide["indicator_observations"]}
        lake_keys = {row["key"] for row in lake["indicator_observations"]}
        assert "basin_area_km2" in debris_keys
        assert "basin_area_km2" not in landslide_keys
        assert "lake_area" in lake_keys
        assert "channel_gradient" not in lake_keys
        assert "sediment_supply" in debris_keys


class TestNoFakeValues:
    def test_missing_indicators_are_none_not_zero(self) -> None:
        context = _context()
        context["environment"] = {"precipitation": {}, "unavailable": []}
        result = build_professional_assessment("debris_flow", context=context, qualitative=_qualitative("debris_flow", context, rain=False))
        rows = {row["key"]: row for row in result["indicator_observations"]}
        assert rows["rainfall_mm_h"]["status"] == "missing"
        assert rows["rainfall_mm_h"]["value"] is None
        assert rows["sediment_supply"]["value"] is None
        assert result["indicator_coverage"]["observed"] < result["indicator_coverage"]["total"]


class TestAttention:
    def test_无判据时不得把有读数当成条件成立(self) -> None:
        """判据语义修正后的期望（2026-12-20 阶段 0）。

        修正前：`_debris_flow_conditions` 把"历史案例由降雨触发"当作**决定性**条件判
        SUPPORTED，`_attention_level` 于是升到 `priority_attention`。
        修正后：历史触发分布只是**关于历史**的证据（降为支持性条件），当前降雨触发在
        没有可核验本地阈值时一律 unknown → 决定性条件无法判定 → 关注程度只能是
        `undetermined`，不得用"优先关注"暗示条件已成立。

        断言没有放宽：仍要求降雨/历史/空间信号**如实可见**（flags），只是不再允许
        它们冒充"决定性条件成立"。
        """
        context = _context()
        q = _qualitative("debris_flow", context)
        assert q["attention"]["level"] == "undetermined"
        assert "current_rainfall_signal" in q["attention"]["flags"]
        assert "historical_cases_in_region" in q["attention"]["flags"]
        assert "decisive_conditions_unknown" in q["attention"]["flags"]
        assert q["risk_level_semantics"].startswith("qualitative_condition_signal")

    def test_without_rainfall_is_not_priority(self) -> None:
        context = _context()
        q = _qualitative("debris_flow", context, rain=False)
        assert q["attention"]["level"] != "priority_attention"

    def test_no_decisive_data_is_undetermined(self) -> None:
        q = qualitative_assessment("avalanche", {}, {}, {"triggers": []}, region="波密")
        assert q["attention"]["level"] == "undetermined"
        assert q["risk_level"] in ("undetermined", "low", "medium")

    def test_historical_comparison_reports_similarity_and_gap(self) -> None:
        q = _qualitative("debris_flow", _context())
        comparison = q["historical_comparison"]
        assert any("rainfall" in item for item in comparison["similarities"])
        assert comparison["differences"]
        assert "概率" in comparison["basis"]


class TestOutputContract:
    def test_risk_output_carries_professional_fields(self) -> None:
        from aegis.agents.hazards.risk_agent.nodes.risk_output_node import risk_output_node

        context = _context()
        q = _qualitative("debris_flow", context)
        state = {
            "hazard_type": "debris_flow",
            "region_code": "波密",
            "research_intent": {"focus": "risk_level", "triggers": ["rainfall"]},
            "historical_evidence": context["historical_evidence"],
            "environment": context["environment"],
            "terrain": context["terrain"],
            "danger_zones": context["danger_zones"],
            "risk_result": {
                "limited_assessment": True,
                "assessment_path": "qualitative",
                "risk_level": q["risk_level"],
                "risk_level_semantics": q["risk_level_semantics"],
                "level_reason": q["level_reason"],
                "qualitative": q,
                "evidence_sufficiency": q["evidence_sufficiency"],
                "evidence_sufficiency_label": q["evidence_sufficiency_label"],
                "scope": q["scope"],
            },
            "calculation_result": {},
            "evidence": [],
            "validation_result": {},
            "data_provenance": {"data_kind": "reported", "sources": ["historical_catalog"], "method": "unknown", "is_mock": False},
            "uncertainties": [],
            "retry_count": 0,
            "error_message": "",
        }
        out = risk_output_node(state)["risk_result"]
        assert out["formal_risk_level"] == "undetermined"
        assert out["assessment_mode"] == "qualitative"
        assert out["professional_assessment"]["quantitative"]["status"] == "method_unavailable"
        assert out["professional_assessment"]["indicator_coverage"]["total"] > 0
        assert out["model_info"]["is_mock"] is False
        assert out["data_provenance"]["method"] == "qualitative_evidence"
        # 判据语义修正后（见 TestAttention 同名说明）：没有可核验阈值时不得升到
        # priority_attention；信号仍须如实透传到 attention.flags。
        assert out["attention"]["level"] == "undetermined"
        assert "current_rainfall_signal" in out["attention"]["flags"]
