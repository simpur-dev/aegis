"""阶段 18 回归：区域本地化（产品化 P0-1）。

覆盖：
  - 研究区解析：层级与半径、乡镇降级警告、无法定位时不猜地点；
  - 目录过滤以**空间约束**为主口径：文本命中但落在研究区外的事件不得算本地；
  - 区域无法定位时不退化成全国目录；
  - 危险区：远距离事件被剔除并计数；全部区域证据不足时不得标"可用"；
  - 跨区候选池必须真的跨区（同编号、研究区内的候选被剔除）；
  - 只有空间口径的历史案例才算"本地史实印证"。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.data_agent.tools.danger_zones import identify_danger_zones
from aegis.agents.hazards.data_agent.tools.historical_evidence import build_historical_evidence
from aegis.agents.hazards.data_agent.tools.real_data_source import load_real_events
from aegis.agents.hazards.data_agent.tools.request_area import distance_km, resolve_study_area
from aegis.agents.hazards.risk_agent.hazard_criteria import SUPPORTED, UNKNOWN, _has_historical

# ============================================================
# 研究区解析
# ============================================================


def test_县级输入解析成明确的研究区():
    area = resolve_study_area("西藏林芝市波密县")

    assert area.resolved is True
    assert area.level == "county"
    assert area.radius_km == 50.0
    assert area.center_latitude is not None and area.center_longitude is not None
    assert "不是行政区面" in area.representativeness
    assert area.spatial_filter_active is True


def test_市级与乡镇级半径不同():
    city = resolve_study_area("林芝市")
    township = resolve_study_area("波密县易贡乡")

    assert city.level == "city" and city.radius_km > 50.0
    assert township.level == "township" and township.radius_km < 50.0


def test_乡镇查不到时退回县城并给警告():
    """地名录里没有这个乡镇时，只能落到县级——必须如实标近似并给警告（阶段 19 仍保留）。"""
    township = resolve_study_area("波密县不存在乡")

    assert township.level == "township"
    assert township.precision == "approximate"
    assert township.warnings, "退到县级处理乡镇时必须给警告"


def test_无法定位时不猜地点():
    """阶段 19 起省级已可定位（见 test_phase19_geocoding），这里用一个真正查不到的地名。"""
    area = resolve_study_area("火星上的某个地方")

    assert area.resolved is False
    assert area.reason
    assert area.center_latitude is None
    assert area.spatial_filter_active is False


def test_空地区不静默退化成全国():
    area = resolve_study_area("")

    assert area.resolved is False
    assert "不会退化成全国目录" in area.reason


def test_距离计算合理():
    # 波密县城（29.86N, 95.77E）到成都（30.67N, 104.06E）约 800 km
    assert 700 < distance_km(29.86, 95.77, 30.67, 104.06) < 900
    # 同一点距离为 0
    assert distance_km(29.86, 95.77, 29.86, 95.77) == 0.0


# ============================================================
# 目录过滤：空间为主口径
# ============================================================


@pytest.mark.parametrize(
    "hazard, expected_in_area_max",
    [("landslide", 3), ("debris_flow", 5), ("rockfall", 0), ("avalanche", 0), ("lake_outburst", 0)],
)
def test_波密县查询只保留研究区内事件(hazard, expected_in_area_max):
    area = resolve_study_area("西藏林芝市波密县")
    result = load_real_events(hazard, {"scope": "china", "region": "西藏林芝市波密县", "study_area": area.as_dict()})
    region_filter = result["region_filter"]

    assert region_filter["mode"] == "spatial"
    assert region_filter["matched"] <= expected_in_area_max
    # 文本命中的数量往往远大于空间命中——差额必须如实记录
    assert region_filter["text_matched"] >= region_filter["matched"]
    assert region_filter["text_matched_outside_area"] == region_filter["text_matched"] - region_filter["matched"]


def test_冰湖溃决在波密研究区内确实没有事件():
    """现状审计的坏例子：文本匹配命中 19 条，但没有一条在波密。"""
    area = resolve_study_area("西藏林芝市波密县")
    result = load_real_events("lake_outburst", {"scope": "china", "region": "西藏林芝市波密县", "study_area": area.as_dict()})

    assert result["region_filter"]["text_matched"] > 0
    assert result["total_count"] == 0
    assert result["region_filter"]["text_matched_outside_area"] == result["region_filter"]["text_matched"]


def test_区域无法定位时不产出事件也不退化全国():
    area = resolve_study_area("火星上的某个地方")
    result = load_real_events("landslide", {"scope": "china", "region": "火星上的某个地方", "study_area": area.as_dict()})

    assert result["data_source"] == "region_unresolved"
    assert result["total_count"] == 0
    assert result["region_filter"]["mode"] == "unresolved"
    assert "不退化成全国目录" in result["observation_note"]


def test_没传研究区时保持原有文本口径但如实标注():
    result = load_real_events("landslide", {"scope": "china", "region": "西藏林芝市波密县"})

    assert result["region_filter"]["mode"] == "text"
    assert "文本匹配" in result["observation_note"]
    assert result["region_filter"]["study_area"] is None


# ============================================================
# 危险区
# ============================================================


def _events_with_far() -> list[dict]:
    return [
        {"event_id": "near", "latitude": 29.90, "longitude": 95.70, "time": "2012-01-01", "trigger": "downpour"},
        {"event_id": "far", "latitude": 27.98, "longitude": 85.97, "time": "2010-01-01", "trigger": "unknown"},
    ]


def test_远距离事件不成为本区域历史灾害区():
    result = identify_danger_zones(
        "landslide",
        "西藏林芝市波密县",
        _events_with_far(),
        None,
        None,
        loader=lambda *args, **kwargs: (_ for _ in ()).throw(Exception("不取 DEM")),
    )

    assert result["dropped_far_events"] == 1
    for zone in result["zones"]:
        assert "far" not in zone["historical_event_ids"]


def test_全部区域证据不足时不得标可用():
    result = identify_danger_zones(
        "landslide",
        "西藏林芝市波密县",
        _events_with_far(),
        None,
        None,
        loader=lambda *args, **kwargs: (_ for _ in ()).throw(Exception("不取 DEM")),
    )

    assert result["zones"], "历史区仍应保留"
    assert result["all_zones_insufficient"] is True
    assert result["available"] is False


# ============================================================
# 跨区候选池必须真的跨区
# ============================================================


def test_与本区同编号或落在研究区内的候选被剔除():
    area = resolve_study_area("西藏林芝市波密县")
    events = [{"event_id": "local-1", "latitude": 29.87, "longitude": 95.76, "time": "2015-01-01"}]
    comparable = {"trigger": "rainfall", "elevation_m": 3000.0, "slope_deg": 30.0, "aspect_deg": 180.0}
    candidates = [
        {"case_id": "local-1", "latitude": 29.87, "longitude": 95.76, "time": "2015-01-01", **comparable},  # 同编号
        {"case_id": "in-area", "latitude": 29.90, "longitude": 95.70, "time": "2016-01-01", **comparable},  # 研究区内
        {"case_id": "far-away", "latitude": 46.80, "longitude": 9.83, "time": "2017-01-01", **comparable},  # 真跨区
    ]
    local_context = {
        "triggers": ["rainfall"],
        "terrain": {
            "available": True,
            "elevation_statistics": {"elevation_m": {"min": 2000.0, "max": 4000.0}},
            "terrain_features": {"slope": {"mean_deg": 30.0}, "aspect": {"dominant": 180.0}},
        },
    }

    evidence = build_historical_evidence(
        events,
        analog_candidates=candidates,
        local_context=local_context,
        study_area=area.as_dict(),
    )

    analog_ids = {item["case_id"] for item in evidence["cross_region_analogs"]}
    assert "local-1" not in analog_ids
    assert "in-area" not in analog_ids
    assert "far-away" in analog_ids
    assert any("已从跨区域参考中剔除" in note for note in evidence["analog_notes"])


# ============================================================
# 本地史实印证
# ============================================================


@pytest.mark.parametrize(
    "mode, expected_status",
    [("spatial", SUPPORTED), ("text", UNKNOWN), ("none", UNKNOWN), ("unresolved", UNKNOWN), ("unspecified", UNKNOWN)],
)
def test_只有空间口径的历史案例才算本地印证(mode, expected_status):
    status, evidence = _has_historical(
        {"case_count": 12, "time_span": {"earliest_year": 2000, "latest_year": 2020}, "region_scope": {"mode": mode}}
    )

    assert status == expected_status
    if mode != "spatial":
        assert "不能" in evidence or "无法" in evidence


def test_零案例始终是未知():
    status, _ = _has_historical({"case_count": 0, "region_scope": {"mode": "spatial"}})
    assert status == UNKNOWN


def test_历史证据默认标注区域口径未知():
    evidence = build_historical_evidence([{"event_id": "e1", "time": "2010-01-01"}])
    assert evidence["region_scope"]["mode"] == "unspecified"
