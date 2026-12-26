"""共享地形：五灾种路由、缺失值、流域指标与 DEM 缓存测试（不联网）。"""

from __future__ import annotations

import array
import gzip
import sys
from pathlib import Path

import pytest

from aegis.agents.hazards.data_agent.tools import terrain_analysis as ta
from aegis.agents.hazards.data_agent.tools import terrain_dem as td
from aegis.agents.hazards.data_agent.tools.terrain_dem import SubGrid, TileInfo
from aegis.agents.hazards.data_agent.tools.terrain_features import (
    build_terrain,
    list_terrain_capabilities,
    terrain_requirements,
)

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def _make_sub(width: int = 80, height: int = 80, voids: tuple[tuple[int, int], ...] = ()) -> SubGrid:
    values: list[int] = []
    for r in range(height):
        for c in range(width):
            if (r, c) in voids:
                values.append(td.VOID)
            else:
                values.append(4200 - c * 8 + abs(r - height // 2) * 12 + (c % 7) * 2)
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


def _build(hazard: str, sub: SubGrid | None = None) -> dict:
    sub = sub or _make_sub()
    return build_terrain(
        "波密",
        hazard,
        {"focus": "risk_level", "triggers": ["rainfall"]},
        radius=4,
        loader=lambda lat, lon, radius: sub,
    )


class TestRouting:
    def test_five_hazards_route_to_distinct_feature_sets(self) -> None:
        results = {h: _build(h) for h in HAZARDS}
        assert all(r["available"] for r in results.values()), {h: r.get("reason") for h, r in results.items()}

        landslide = results["landslide"]["terrain_features"]
        rockfall = results["rockfall"]["terrain_features"]
        debris = results["debris_flow"]
        avalanche = results["avalanche"]["terrain_features"]
        lake = results["lake_outburst"]["terrain_features"]

        assert "sliding_context" in landslide
        assert "cliff" in rockfall
        assert debris["hydrological_features"].get("basin")
        assert "high_altitude" in avalanche
        assert "lake_context" in lake

        # 专属指标不串台
        assert "cliff" not in landslide and "high_altitude" not in landslide and "lake_context" not in landslide
        assert "sliding_context" not in rockfall and "high_altitude" not in rockfall and "lake_context" not in rockfall
        assert not results["rockfall"]["hydrological_features"]
        assert not results["avalanche"]["hydrological_features"]
        assert not results["lake_outburst"]["hydrological_features"]
        assert "cliff" not in avalanche and "lake_context" not in avalanche
        assert "cliff" not in lake and "high_altitude" not in lake and "sliding_context" not in lake

    def test_requirements_registry_is_declared(self) -> None:
        caps = list_terrain_capabilities()
        assert set(caps["hazards"]) == set(HAZARDS)
        assert "hydrology" in terrain_requirements("debris_flow")
        assert "cliff" in terrain_requirements("rockfall")
        assert "cliff" not in terrain_requirements("landslide")

    def test_intent_adds_only_supported_features(self) -> None:
        sub = _make_sub()
        avalanche = build_terrain("波密", "avalanche", {"triggers": ["snowmelt"]}, radius=4, loader=lambda *a: sub)
        assert any("融雪" in note for note in avalanche["intent_adjustments"])
        debris = build_terrain("波密", "debris_flow", {"triggers": ["rainfall"]}, radius=4, loader=lambda *a: sub)
        assert any("降雨" in note for note in debris["intent_adjustments"])


class TestMissingData:
    def test_voids_are_not_filled_with_zero(self) -> None:
        voids = tuple((r, c) for r in range(5) for c in range(6))  # 30/6400
        sub = _make_sub(voids=voids)
        stats = ta.base_stats(sub)
        assert stats["missing_cells"] == 30
        assert stats["valid_cells"] == 6400 - 30
        assert stats["elevation_m"]["min"] > 0
        assert stats["missing_ratio"] == pytest.approx(30 / 6400, abs=1e-4)

    def test_excessive_voids_skip_hydrology_with_reason(self) -> None:
        voids = tuple((r, c) for r in range(8) for c in range(80))  # 10%
        sub = _make_sub(voids=voids)
        hydro = ta.hydrology(sub)
        assert hydro["available"] is False
        assert "空洞比例" in hydro["reason"]
        result = _build("debris_flow", sub)
        assert result["data_quality"]["hydrology"] == "unavailable"
        assert any(item["feature"] == "hydrology" for item in result["unavailable"])


class TestHydrology:
    def test_basin_and_channel_metrics_are_computed(self) -> None:
        result = _build("debris_flow")
        hydro = result["hydrological_features"]
        assert hydro["available"] is True
        assert hydro["basin"]["area_km2"] > 0
        assert hydro["basin"]["cell_count"] > 100
        assert hydro["channel"]["main_length_km"] > 0
        assert hydro["channel"]["gradient"] is not None
        assert hydro["channel"]["gradient"]["m_per_km"] > 0
        assert hydro["channel"]["profile"]
        assert result["data_quality"]["hydrology"] == "computed"

    def test_dem_slope_and_extremes_are_plausible(self) -> None:
        result = _build("landslide")
        slope = result["terrain_features"]["slope"]
        assert slope["mean_deg"] > 0
        assert slope["max_deg"] <= 90
        extremes = result["terrain_features"]["extremes"]
        assert extremes["height_diff_m"] > 0
        profile = result["terrain_features"]["sliding_context"]["profile"]
        assert profile["samples"]
        assert profile["min_m"] is not None and profile["max_m"] is not None
        assert profile["missing_points"] < len(profile["samples"])


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._sent = False
        self.status = 200

    def read(self, _size: int = -1) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_: object) -> None:
        return None


class TestDemCache:
    def test_tile_downloaded_once_then_reused(self, tmp_path, monkeypatch) -> None:
        size = 64
        monkeypatch.setattr(td, "SRTM_SIZE", size)
        monkeypatch.setenv("AEGIS_TERRAIN_CACHE_DIR", str(tmp_path))
        values = [((i * 37) % 4000) - 2000 for i in range(size * size)]
        raw = array.array("h", values)
        if sys.byteorder == "little":
            raw.byteswap()
        payload = gzip.compress(raw.tobytes())
        calls: list[str] = []

        def fake_urlopen(request, timeout=0):
            calls.append(getattr(request, "full_url", str(request)))
            return _FakeResponse(payload)

        monkeypatch.setattr(td.urllib.request, "urlopen", fake_urlopen)

        first = td.fetch_tile(29.5, 95.5)
        cold = td.load_grid(first)
        second = td.fetch_tile(29.5, 95.5)
        assert first.cache_hit is False
        assert second.cache_hit is True
        assert len(calls) == 1
        assert first.name == "N29E095"

        grid = td.load_grid(second)
        assert cold.info.cache_hit is False
        assert grid.info.cache_hit is True
        assert cold.values is grid.values
        assert grid.size == size
        assert grid.lat_north == 30.0
        assert grid.lon_west == 95.0
        assert grid.cell(0, 0) == values[0]
        assert td.load_grid(second) is grid

    def test_tile_name_for_west_and_south(self) -> None:
        assert td.tile_name(29.8, 95.7) == "N29E095"
        assert td.tile_name(-29.2, -95.7) == "S30W096"  # floor(-95.7) → -96


class TestPointResolutionFailure:
    def test_unknown_region_returns_reason_not_mock(self) -> None:
        result = build_terrain("火星基地", "debris_flow", loader=lambda *a: _make_sub())
        assert result["available"] is False
        assert "坐标点" in result["reason"]
        assert result["is_mock"] is False
