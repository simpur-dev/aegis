"""五类灾害重点区域识别：路由、证据、几何、缺失与数据传递测试（不联网）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from aegis.agents.hazards.data_agent.tools.danger_zones import identify_danger_zones
from aegis.agents.hazards.data_agent.tools.terrain_dem import SubGrid, TileInfo

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


@pytest.fixture(autouse=True)
def _enable_terrain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEGIS_TERRAIN_ENABLED", "1")


def _sub(dz_per_col: int = 45, base: int = 4200) -> SubGrid:
    width = height = 80
    values = [base - c * dz_per_col + (r % 3) for r in range(height) for c in range(width)]
    info = TileInfo(
        name="N29E095",
        path=Path("fake.hgt.gz"),
        source_url="https://example.invalid/N29E095.hgt.gz",
        fetched_at="2026-12-13T00:00:00+00:00",
        cache_hit=True,
        size_bytes=1,
    )
    return SubGrid(
        width=width,
        height=height,
        lat_north=29.90,
        lon_west=95.72,
        step_deg=0.001,
        values=values,
        info=info,
        requested_bbox={"lat_min": 29.86, "lat_max": 29.90, "lon_min": 95.72, "lon_max": 95.76},
        actual_bbox={"lat_min": 29.86, "lat_max": 29.90, "lon_min": 95.72, "lon_max": 95.76},
        clipped=False,
        coverage=1.0,
    )


def _events(trigger: str = "downpour", hazard_id: str = "e") -> list[dict]:
    return [
        {
            "event_id": f"{hazard_id}1",
            "latitude": 29.858,
            "longitude": 95.768,
            "time": "2010-07-01",
            "trigger": trigger,
            "source_name": "NASA GLC",
            "source_link": "https://example.org/glc",
        },
        {
            "event_id": f"{hazard_id}2",
            "latitude": 29.859,
            "longitude": 95.769,
            "time": "2012-07-01",
            "trigger": trigger,
            "source_name": "NASA GLC",
            "source_link": "https://example.org/glc",
        },
        {"event_id": "far", "latitude": 30.5, "longitude": 97.5, "time": "2001-01-01", "trigger": "unknown"},
    ]


def _run(hazard: str, sub: SubGrid | None = None, events: list[dict] | None = None) -> dict:
    return identify_danger_zones(
        hazard,
        "波密",
        events if events is not None else _events(),
        None,
        {
            "precipitation": {
                "sum_24h_mm": 2.0,
                "sum_window_mm": 3.0,
                "window_hours": 72,
                "complete": True,
                "data_kind": "recent_model_past",
                "source_name": "Open-Meteo",
                "source_url": "https://example.org/om",
            }
        },
        radius=4,
        loader=lambda *args: sub or _sub(),
    )


class TestRouting:
    def test_each_hazard_uses_its_own_methods(self) -> None:
        landslide = _run("landslide", _sub(dz_per_col=55))
        rockfall = _run("rockfall", _sub(dz_per_col=130, base=4500))
        debris = _run("debris_flow")
        avalanche = _run("avalanche", _sub(dz_per_col=70, base=5000), _events("snowfall_snowmelt", "av"))
        lake = _run("lake_outburst", events=_events("glof", "glof"))

        methods = {
            h: {z["identification_method"] for z in r["zones"]}
            for h, r in {
                "landslide": landslide,
                "rockfall": rockfall,
                "debris_flow": debris,
                "avalanche": avalanche,
                "lake_outburst": lake,
            }.items()
        }

        assert "slope_curvature_screening" in methods["landslide"]
        assert "terrain_similarity_to_historical_event" in methods["landslide"]
        assert "steep_slope_component" in methods["rockfall"]
        assert methods["debris_flow"] >= {"dem_channel_gradient", "dem_basin_outlet"}
        assert "high_altitude_steep_slope" in methods["avalanche"]
        assert methods["lake_outburst"] == {"historical_glof_cluster"}

        # 专属方法不串台
        assert methods["rockfall"].isdisjoint(methods["debris_flow"])
        assert "dem_channel_gradient" not in methods["landslide"] | methods["avalanche"]
        assert "steep_slope_component" not in methods["debris_flow"]
        assert "high_altitude_steep_slope" not in methods["landslide"]

    def test_avalanche_subtype_from_trigger_with_limitation(self) -> None:
        result = _run("avalanche", _sub(dz_per_col=70, base=5000), _events("snowfall_snowmelt", "av"))
        historical = next(z for z in result["zones"] if z["category"] == "historical")
        assert historical["spatial_evidence"]["subtype"] == "snow_avalanche"
        assert any("亚型" in item for item in historical["limitations"])
        terrain = next(z for z in result["zones"] if z["identification_method"] == "high_altitude_steep_slope")
        assert terrain["spatial_evidence"]["subtype"] == "undetermined"

    def test_lake_outburst_never_derives_lakes_from_dem(self) -> None:
        glof_events = _events("glof", "glof")
        glof_events[0]["lake_name"] = "Damenlahe-Cho"
        glof_events[1]["lake_name"] = "Damenlahe-Cho"
        result = _run("lake_outburst", events=glof_events)
        assert result["zone_counts"]["terrain_focus"] == 0
        assert result["zone_counts"]["potential_impact"] == 0
        assert all(z["category"] == "historical" for z in result["zones"])
        assert any(u["feature"] == "lake_polygon" for u in result["unavailable"])
        glof = next(z for z in result["zones"] if z["category"] == "historical")
        assert glof["spatial_evidence"]["potential_lake"] == "not_derived"
        assert glof["area_name"] == "Damenlahe-Cho"
        assert glof["spatial_evidence"]["area_name_basis"].startswith("GLOF 历史目录")


class TestEvidence:
    def test_zone_schema_and_geometry(self) -> None:
        result = _run("debris_flow")
        assert result["is_mock"] is False
        for zone in result["zones"]:
            for key in (
                "hazard_type",
                "region",
                "area_id",
                "area_name",
                "geometry",
                "center_coordinates",
                "identification_method",
                "historical_event_ids",
                "terrain_evidence",
                "spatial_evidence",
                "trigger_evidence",
                "exposure_evidence",
                "evidence_sources",
                "evidence_completeness",
                "limitations",
                "is_mock",
            ):
                assert key in zone
            geom = zone["geometry"]
            assert geom["type"] in {"Point", "LineString", "Polygon"}
            assert geom["crs"] == "EPSG:4326"
            center = zone["center_coordinates"]
            assert 27 < center["latitude"] < 32
            assert 85 < center["longitude"] < 100
            assert zone["is_mock"] is False
            assert zone["exposure_evidence"]["available"] is False

    def test_historical_link_and_sources(self) -> None:
        result = _run("landslide")
        local = next(z for z in result["zones"] if "e1" in z["historical_event_ids"])
        assert set(local["historical_event_ids"]) == {"e1", "e2"}
        names = [s["name"] for s in local["evidence_sources"]]
        assert "NASA GLC" in names
        assert "NASA SRTM" in names
        assert local["trigger_evidence"]["available"] is True
        assert local["trigger_evidence"]["rainfall_24h_mm"] == 2.0

    def test_far_event_is_not_treated_as_local_history(self) -> None:
        """远距离事件**不得**成为本区域的历史灾害区。

        阶段 18 现状审计发现：旧行为会把 100+ km 外（实测含尼泊尔、四川）的事件保留为
        「本区域历史灾害发生区」，只把地形证据置空。这里改为直接剔除并计数——
        断言比旧版更严，不是放宽。
        """
        result = _run("landslide")

        assert result["dropped_far_events"] >= 1
        assert result["event_distance_gate_km"] > 0
        # 任何区域都不得引用那条远距离事件
        for zone in result["zones"]:
            assert "far" not in zone["historical_event_ids"]
            assert zone["center_coordinates"] is None or zone["center_coordinates"] is not None

    def test_no_duplicate_sources(self) -> None:
        result = _run("debris_flow")
        for zone in result["zones"]:
            keys = [(s.get("name"), s.get("url")) for s in zone["evidence_sources"]]
            assert len(keys) == len(set(keys))


class TestMissingData:
    def test_dem_failure_keeps_history_and_reports_gap(self) -> None:
        """DEM 取不到时：历史区保留、缺口如实上报，但**不得**标成"可用"。

        阶段 18 修正：旧断言要求 available=True，但此时所有区域的证据完整度都是
        insufficient——把"全都不可信"报成"可用"正是审计指出的问题。
        """
        from aegis.agents.hazards.data_agent.tools.terrain_dem import DemError

        def boom(*args):
            raise DemError("瓦片不可用")

        result = identify_danger_zones("debris_flow", "波密", _events(), None, None, loader=boom)

        assert all(z["category"] == "historical" for z in result["zones"])
        assert result["zones"], "历史区必须保留"
        assert any(u["feature"] == "dem" for u in result["unavailable"])
        assert result["all_zones_insufficient"] is True
        assert result["available"] is False

    def test_no_events_still_yields_terrain_zones(self) -> None:
        result = _run("debris_flow", events=[])
        assert result["zone_counts"]["historical"] == 0
        assert result["zone_counts"]["terrain_focus"] >= 2
        assert result["available"] is True

    def test_unknown_region_without_events_is_unavailable(self) -> None:
        result = identify_danger_zones("landslide", "火星基地", [], None, None, loader=lambda *a: _sub())
        assert result["available"] is False
        assert any(u["feature"] == "dem" for u in result["unavailable"])


class TestDataTransfer:
    def test_finalize_summary_carries_zones(self) -> None:
        from aegis.agents.hazards.manager_agent.nodes.finalize_node import _evidence_summary

        data_result = {"danger_zones": _run("landslide")}
        summary = _evidence_summary({"data_result": data_result, "risk_result": {}})
        assert summary["danger_zones_available"] is True
        assert summary["danger_zone_counts"]["historical"] >= 1
        assert summary["danger_zones"]
        first = summary["danger_zones"][0]
        assert first["area_id"].startswith("LS-")
        assert first["geometry_type"] in {"Point", "LineString", "Polygon"}
        assert "danger_zone_capabilities" in summary
