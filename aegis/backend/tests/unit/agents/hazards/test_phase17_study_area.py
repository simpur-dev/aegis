"""阶段 17 回归：研究区数据条件结论固化 + 跨区迁移标记。

覆盖：
  - 研究区（青藏高原）不具备定量建模数据条件的结论**不可被悄悄绕过**；
  - 研究区内负样本为 0，任何路线都不得标成"可用于研究区"；
  - 研究区外的数据集必须带跨区迁移标记与风险说明；
  - 研究区范围判定与项目判定西藏的口径一致。
"""

from __future__ import annotations

import json
from pathlib import Path

from aegis.agents.hazards import study_area as sa
from aegis.agents.hazards.model_routes import routes_status


# ============================================================
# 研究区范围
# ============================================================


def test_研究区范围与项目口径一致():
    assert sa.STUDY_AREA["lon_west"] == 76.0
    assert sa.STUDY_AREA["lon_east"] == 102.0
    assert sa.STUDY_AREA["lat_south"] == 26.0
    assert sa.STUDY_AREA["lat_north"] == 37.0


def test_研究区内外判定():
    assert sa.in_study_area(29.86, 95.77) is True  # 林芝
    assert sa.in_study_area(46.80, 9.83) is False  # 达沃斯
    assert sa.in_study_area(34.5, -118.4) is False  # 加州
    assert sa.in_study_area(None, None) is False


# ============================================================
# 结论固化
# ============================================================


def test_研究区不具备定量数据条件的结论写死():
    readiness = sa.study_area_readiness()

    assert readiness["quantitative_data_conditions_met"] is False
    assert "不具备定量建模的数据条件" in readiness["conclusion"]
    assert "不得用研究区外数据训练后直接声称适用于研究区" in readiness["rule"]
    assert readiness["blockers"]
    # 研究区内负样本必须为 0（同框数据集与目录数据集都不例外）
    assert readiness["negatives_in_study_area"] == 0
    assert readiness["same_frame_negatives_in_study_area"] == 0


def test_任何路线都不得标成可用于研究区():
    for route in routes_status():
        assert route["study_area_ready"] is False, route["route"]
        assert "不具备定量建模的数据条件" in route["study_area_conclusion"]


def test_跨区数据集必须带迁移风险标记():
    outside = {
        "samples": [{"spatial_extent": {"latitude": 46.8, "longitude": 9.83}}],
        "negatives": [{"spatial_extent": {"latitude": 46.8, "longitude": 9.83}}],
        "summary": {},
    }
    sa.mark_transfer_risk(outside)
    assert outside["summary"]["study_area_match"] is False
    assert "跨区迁移风险" in outside["summary"]["transfer_risk_note"]

    inside = {
        "samples": [{"spatial_extent": {"latitude": 29.86, "longitude": 95.77}}],
        "negatives": [{"spatial_extent": {"latitude": 30.0, "longitude": 96.0}}],
        "summary": {},
    }
    sa.mark_transfer_risk(inside)
    assert inside["summary"]["study_area_match"] is True
    assert inside["summary"]["transfer_risk_note"] == ""


def test_已落盘的同框数据集都带研究区标记():
    paths = sorted(Path("data/validation").glob("*_same_frame*_dataset.json"))
    if not paths:
        return  # 没有落盘数据集时跳过（不伪造）
    for path in paths:
        dataset = json.loads(path.read_text(encoding="utf-8"))
        summary = dataset.get("summary") or {}
        assert summary.get("study_area_match") is False, path.name
        assert summary.get("transfer_risk_note"), path.name
        coverage = summary.get("study_area_coverage") or {}
        assert coverage.get("positives_in_study_area") == 0, path.name
        assert coverage.get("negatives_in_study_area") == 0, path.name


def test_灾种固定为五类且不新增():
    from aegis.agents.hazards.hazard_registry import SUPPORTED_HAZARDS, normalize_hazard_type

    scope = sa.project_scope()
    assert tuple(scope["project_hazards"]) == tuple(SUPPORTED_HAZARDS)
    assert len(scope["project_hazards"]) == 5
    assert scope["new_hazard_types_allowed"] is False
    assert "不纳入" in scope["new_hazard_types_note"]
    # 研究区内的其他灾种（如热融滑塌）不得被识别成项目灾种
    assert normalize_hazard_type("thaw_slump") == ""
    assert normalize_hazard_type("热融滑塌") == ""


def test_研究区外数据可作参考但必须标注():
    readiness = sa.study_area_readiness()

    assert readiness["cross_region_reference_allowed"] is True
    policy = readiness["cross_region_policy"]
    assert "跨区参考" in policy
    assert "不得" in policy and "研究区" in policy
    assert readiness["new_hazard_types_allowed"] is False


def test_路线状态带上跨区参考与灾种政策():
    for route in routes_status():
        assert route["cross_region_reference_allowed"] is True
        assert "跨区参考" in route["cross_region_policy"]
        assert route["new_hazard_types_allowed"] is False


def test_调研记录存在时结论引用它():
    readiness = sa.study_area_readiness()
    evidence = readiness["evidence"]

    assert evidence["research_record"].endswith("study_area_same_frame_research.json")
    if Path("data/validation/study_area_same_frame_research.json").exists():
        assert evidence["research_loaded"] is True
        assert evidence["research_verdict"]
