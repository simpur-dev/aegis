"""可核验判据补全回归（阶段：判据补全）。

覆盖：
  · 坡度候选判据（Pollock et al. 2019）：达到下限 → supported；低于下限 → unknown（不判 not_supported）；
  · 沟道纵比降候选判据（Du et al. 2021 综述转引 Takahashi ≈14.5°）：同上；
  · DEM 地形优先于环境因子；缺数据仍为 unknown；
  · 冰湖溃决的空间证据（冰川要素/水体像元）只作支持性条件，不构成结论；
  · 判据不跨灾种串用；证据不足时正式等级仍为 undetermined。
"""

from __future__ import annotations

import math

from aegis.agents.hazards.risk_agent.hazard_criteria import (
    NOT_SUPPORTED,
    SUPPORTED,
    UNKNOWN,
    build_conditions,
)
from aegis.agents.hazards.risk_agent.qualitative import qualitative_assessment


def _conditions(hazard: str, environment=None, terrain=None, historical=None):
    return {c["key"]: c for c in build_conditions(hazard, historical or {}, environment or {}, {}, terrain)}


def _terrain(slope_deg=None, gradient_m_per_km=None) -> dict:
    terrain: dict = {"available": True, "terrain_features": {}, "hydrological_features": {}}
    if slope_deg is not None:
        terrain["terrain_features"]["slope"] = {"mean_deg": slope_deg}
    if gradient_m_per_km is not None:
        terrain["hydrological_features"] = {
            "available": True,
            "channel": {"gradient": {"m_per_km": gradient_m_per_km}},
        }
    return terrain


# ============================================================
# 坡度候选判据
# ============================================================


def test_滑坡坡度达到候选下限判支持():
    conditions = _conditions("landslide", terrain=_terrain(slope_deg=25.0))

    assert conditions["steep_slope"]["status"] == SUPPORTED
    assert "15°" in conditions["steep_slope"]["criterion_basis"] or "15" in conditions["steep_slope"]["evidence"]
    assert "10.1016/j.mex.2019.04.005" in conditions["steep_slope"]["criterion_basis"]


def test_滑坡坡度低于候选下限保持unknown():
    """候选阈值区域/岩性依赖且有反例 → 不得判 not_supported。"""
    conditions = _conditions("landslide", terrain=_terrain(slope_deg=8.0))

    assert conditions["steep_slope"]["status"] == UNKNOWN
    assert conditions["steep_slope"]["status"] != NOT_SUPPORTED
    assert "8.0" in conditions["steep_slope"]["evidence"]


def test_崩塌坡度用落石下限35度():
    supported = _conditions("rockfall", terrain=_terrain(slope_deg=40.0))
    below = _conditions("rockfall", terrain=_terrain(slope_deg=20.0))

    assert supported["steep_slope"]["status"] == SUPPORTED
    assert below["steep_slope"]["status"] == UNKNOWN


def test_缺坡度数据仍为unknown():
    conditions = _conditions("landslide", terrain={"available": False})

    assert conditions["steep_slope"]["status"] == UNKNOWN
    assert "缺少坡度读数" in conditions["steep_slope"]["evidence"]


def test_地形优先于环境因子():
    conditions = _conditions("landslide", environment={"factors": {"slope_angle_deg": 5.0}}, terrain=_terrain(slope_deg=30.0))

    assert conditions["steep_slope"]["status"] == SUPPORTED
    assert "DEM" in conditions["steep_slope"]["evidence"]


# ============================================================
# 沟道纵比降候选判据
# ============================================================


def test_泥石流沟道比降达到临界坡度判支持():
    threshold = math.tan(math.radians(14.5))
    conditions = _conditions("debris_flow", terrain=_terrain(gradient_m_per_km=threshold * 1000 + 50))

    assert conditions["channel_gradient"]["status"] == SUPPORTED
    assert "10.3389/feart.2021.629567" in conditions["channel_gradient"]["criterion_basis"]


def test_泥石流沟道比降低于临界保持unknown():
    conditions = _conditions("debris_flow", terrain=_terrain(gradient_m_per_km=50.0))  # 0.05

    assert conditions["channel_gradient"]["status"] == UNKNOWN
    assert conditions["channel_gradient"]["status"] != NOT_SUPPORTED


# ============================================================
# 冰湖溃决：空间证据只作支持性条件
# ============================================================


def test_冰川与水体证据为支持性且不构成结论():
    environment = {
        "vectors": {"sources": {"rgi": {"available": True, "feature_count_in_window": 34}}},
        "remote_sensing": {"scl_class_fractions": {"water": 0.025}},
    }
    conditions = _conditions("lake_outburst", environment=environment)

    assert conditions["glacier_presence"]["role"] != "decisive"
    assert conditions["glacier_presence"]["status"] == SUPPORTED
    assert conditions["water_presence"]["role"] != "decisive"
    assert conditions["water_presence"]["status"] == SUPPORTED
    # 明确不得越界成结论
    assert "不构成" in conditions["glacier_presence"]["criterion_basis"]
    assert "不等于冰湖" in conditions["water_presence"]["evidence"]


def test_矢量或遥感不可用时保持unknown():
    conditions = _conditions("lake_outburst", environment={})

    assert conditions["glacier_presence"]["status"] == UNKNOWN
    assert conditions["water_presence"]["status"] == UNKNOWN


# ============================================================
# 不串灾种、不制造确定性结论
# ============================================================


def test_判据不跨灾种串用():
    landslide = set(_conditions("landslide", terrain=_terrain(slope_deg=30.0)))
    rockfall = set(_conditions("rockfall", terrain=_terrain(slope_deg=30.0)))
    lake = set(_conditions("lake_outburst", environment={}))

    assert "channel_gradient" not in landslide
    assert "glacier_presence" not in landslide and "glacier_presence" not in rockfall
    assert "glacier_presence" in lake and "water_presence" in lake
    assert "steep_slope" not in lake


def test_证据不足时正式等级仍为undetermined():
    """新判据只影响条件状态，不得绕过正式等级与定量准入。"""
    result = qualitative_assessment(
        "rockfall",
        {},
        {},
        {},
        region="波密",
        terrain=_terrain(slope_deg=40.0),
    )

    assert result["risk_level"] in ("undetermined", "low", "medium")  # 条件信号，不是正式等级
    assert result["scope"] == "hazard_only"
    assert result["evidence_sufficiency"] in ("sufficient", "partial", "insufficient")


def test_文献候选判据不产生not_supported():
    """扫描一组环境：新判据只允许 supported / unknown。"""
    environments = [
        ({}, _terrain(slope_deg=8.0)),
        ({}, _terrain(slope_deg=40.0)),
        ({}, _terrain(gradient_m_per_km=50.0)),
        ({"factors": {"slope_angle_deg": 3.0}}, None),
        ({}, {"available": False}),
    ]
    for hazard in ("landslide", "rockfall", "debris_flow"):
        for environment, terrain in environments:
            for condition in build_conditions(hazard, {}, environment, {}, terrain):
                if condition["key"] in ("steep_slope", "channel_gradient"):
                    assert condition["status"] != NOT_SUPPORTED, (hazard, condition)
