"""区域风险简报的纯规则口径：历史画像、地形摘要、文献选取与缺口标注。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from aegis.domain.provenance import DataProvenance
from aegis.domain.site import SiteAttribute, SiteProfile
from aegis.services.overview_brief import (
    TERRAIN_SCHEMA,
    UnknownRegionError,
    history_from_profile,
    literature_for,
    region_brief,
    terrain_for,
)
from aegis.services.overview_regions import County, RegionDirectory

ROOT = Path(__file__).resolve().parents[2] / "data"
CENSUS = "sciencedb-road-census"


def _profile(*attributes: SiteAttribute) -> SiteProfile:
    return SiteProfile(
        region_code="540402",
        name="林芝市巴宜区",
        hazard_types=["debris_flow", "rockfall"],
        attributes=list(attributes),
        provenance=DataProvenance(
            data_kind="derived",
            sources=[CENSUS],
            disclaimer="公路沿线台账统计（非全县面覆盖）；先验供研判参考，不得据此抬等级",
        ),
    )


def _attr(key: str, value: float | str, source: str = CENSUS) -> SiteAttribute:
    return SiteAttribute(key=key, value=value, source=source, surveyed_at="2026-11-21T10:46:44Z")


def test_history_keeps_original_figures_and_caveats() -> None:
    section = history_from_profile(
        _profile(
            _attr("history_rockfall_events_10y", 12.0),
            _attr("history_debris_flow_events_10y", 2.0),
            _attr("history_total_events_10y", 14.0),
            _attr("history_dominant_hazard", "崩塌"),
            _attr("history_peak_month", "7月"),
            _attr("history_peak_year", "2021年"),
            _attr("history_potential_sites_10y", 3.0),
        )
    )
    assert section.status == "ready" and section.data is not None
    history = section.data
    assert history.total_events == 14
    assert [(row.hazard, row.label, row.count) for row in history.events] == [("rockfall", "崩塌", 12), ("debris_flow", "泥石流", 2)]
    assert history.dominant_hazard == "崩塌"
    assert history.peak_month == "7月" and history.peak_year == "2021年"
    assert history.potential_sites == 3 and not history.zero_classified
    assert history.note == "年份和月份统计包含灾种未明确的已发生记录。"
    assert history.disclaimer.startswith("公路沿线台账统计")
    assert history.sources == [CENSUS]


def test_history_zero_classified_never_infers_season_or_dominant() -> None:
    section = history_from_profile(
        _profile(
            _attr("history_total_events_10y", 0.0),
            _attr("history_dominant_hazard", "崩塌"),
            _attr("history_peak_month", "7月"),
            _attr("history_peak_year", "2021年"),
        )
    )
    assert section.data is not None and section.data.zero_classified
    assert section.data.total_events == 0 and section.data.events == []
    assert section.data.dominant_hazard is None and section.data.peak_month is None and section.data.peak_year is None
    assert section.data.note is not None and "不能据此断定没有发生灾害" in section.data.note
    other = history_from_profile(
        _profile(_attr("history_total_events_10y", 0.0, "other-survey"), _attr("history_peak_month", "7月", "other-survey"))
    )
    assert other.data is not None and other.data.note is not None and "统计口径待核实" in other.data.note


def test_missing_profile_or_non_history_attributes_are_gaps_not_zeros() -> None:
    assert history_from_profile(None).status == "empty"
    assert "暂无历史灾害画像" in (history_from_profile(None).reason or "")
    demo = SiteProfile(
        region_code="540402",
        name="演示",
        attributes=[SiteAttribute(key="slope_angle_deg", value=38.0, source="demo_survey")],
    )
    section = history_from_profile(demo)
    assert section.status == "empty" and "不含历史灾害统计" in (section.reason or "")


def test_terrain_section_reads_real_asset_for_every_directory_county() -> None:
    points = json.loads((ROOT / "precip" / "county_points.json").read_text(encoding="utf-8"))["points"]
    for point in points:
        section = terrain_for(point["adcode"])
        assert section.status == "ready", point["adcode"]
        data = section.data
        assert data is not None
        assert 0 < data.radius_km <= 20
        assert data.elevation_m.min <= data.elevation_m.median <= data.elevation_m.max
        assert 0 <= data.slope_deg.mean_deg <= 60
        assert data.slope_deg.mean_deg <= data.slope_deg.p90_deg <= data.slope_deg.max_deg <= 90
        assert data.valid_cells > 0 and data.slope_cells > 0
        total = data.slope_bands.lt15 + data.slope_bands.b15_30 + data.slope_bands.b30_45 + data.slope_bands.ge45
        assert total == pytest.approx(1.0, abs=0.002)
        assert data.tiles and data.source and data.method and data.window_note
    assert terrain_for("999999").status == "empty"
    assert terrain_for("540402", ROOT / "overview" / "missing.json").status == "empty"


def test_corrupt_terrain_summary_is_unavailable(tmp_path: Path) -> None:
    broken = tmp_path / "terrain.json"
    broken.write_text("{", encoding="utf-8")
    assert terrain_for("540402", broken).status == "unavailable"
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"schema": "other", "counties": {}}), encoding="utf-8")
    assert terrain_for("540402", wrong).status == "unavailable"
    bad_entry = tmp_path / "entry.json"
    bad_entry.write_text(json.dumps({"schema": TERRAIN_SCHEMA, "counties": {"540402": {"center": {}}}}), encoding="utf-8")
    assert terrain_for("540402", bad_entry).status == "unavailable"


def test_literature_selection_is_bounded_hazard_matched_and_reference_only() -> None:
    refs = literature_for(["rockfall", "debris_flow", "landslide"], terrain_ready=True, precip_ready=True)
    assert len(refs) == 4
    assert refs[0].topic == "崩塌调查要素" and refs[1].topic == "泥石流调查要素" and refs[2].topic == "滑坡调查要素"
    assert refs[3].topic == "资料溯源"
    assert all(ref.scope == "reference_only" and ref.locator and ref.application for ref in refs)
    assert refs[0].locator == "转换版第 25 页"
    plain = literature_for([], terrain_ready=False, precip_ready=False)
    assert [ref.topic for ref in plain] == ["资料溯源", "隐患点来源"]
    with_terrain = literature_for([], terrain_ready=True, precip_ready=True)
    assert [ref.topic for ref in with_terrain] == ["资料溯源", "地貌尺度", "降雨资料", "隐患点来源"]
    avalanche = literature_for(["avalanche"], terrain_ready=True, precip_ready=False)
    assert any(ref.document == "avalanche" for ref in avalanche)
    assert all(ref.document != "lake_outburst" for ref in avalanche)


def test_region_brief_assembles_sections_sources_and_gaps(tmp_path: Path) -> None:
    directory = RegionDirectory(
        counties=[County(code="540402", name="巴宜区", prefecture="林芝市", latitude=29.65, longitude=94.36)],
        source="test-directory",
        as_of=date(2026, 12, 13),
        archive_available=True,
    )
    profile = _profile(_attr("history_rockfall_events_10y", 4.0), _attr("history_total_events_10y", 4.0))
    brief = region_brief("540402", profile=profile, directory=directory, terrain_path=tmp_path / "missing.json")
    assert brief.name == "巴宜区" and brief.code_conflict is False
    assert brief.history.status == "ready" and brief.terrain.status == "empty"
    assert brief.precip.status == "empty" and "历史降水" in (brief.precip.reason or "")
    assert any("地形" in gap for gap in brief.gaps) and any("历史降水" in gap for gap in brief.gaps)
    assert [source.name for source in brief.sources] == ["区划目录", "历史灾害画像", "方法参考"]
    with pytest.raises(UnknownRegionError):
        region_brief("999999", profile=profile, directory=directory, terrain_path=tmp_path / "missing.json")


def test_profile_read_failure_only_marks_history_unavailable() -> None:
    directory = RegionDirectory(
        counties=[County(code="540402", name="巴宜区", prefecture="林芝市", latitude=29.65, longitude=94.36)],
        source="test-directory",
        as_of=date(2026, 12, 13),
        archive_available=True,
    )
    brief = region_brief("540402", profile=None, profile_error=True, directory=directory)
    assert brief.history.status == "unavailable" and "暂不可读" in (brief.history.reason or "")
    assert brief.terrain.status == "ready" and brief.literature.status == "ready"
