"""阶段 15 回归：用户决策的落实情况。

覆盖：
  - ROSETTA 已授权安装：输出必须标为 **pedotransfer 估算**，不是实测、不是已标定参数；
  - ISD 降雨：标定/验证用途被闸门挡住，理由可追溯；
  - DEM：原始分辨率与处理后分辨率分开记，重采样不得冒充高分辨率，西藏路线如实标未解决；
  - 外部模拟软件本轮不安装：模型运行条件评估只描述条件，不改变准入状态；
  - 落石同框数据集维持 5 年门槛，不达标就明确未通过。
"""

from __future__ import annotations

import sys

from aegis.agents.hazards import elevation_sources as es
from aegis.agents.hazards import model_readiness as mrd
from aegis.agents.hazards import physical_parameters as pp
from aegis.agents.hazards import rainfall_sources as rs

# ============================================================
# ROSETTA：估算 ≠ 实测 ≠ 已标定
# ============================================================


def _fake_inputs(monkeypatch):
    monkeypatch.setattr(
        pp,
        "fetch_soil_texture",
        lambda *a, **k: {"parameter": "soil_texture", "available": True, "values_percent": {"sand": 45, "silt": 33, "clay": 22}},
    )
    monkeypatch.setattr(
        pp,
        "fetch_bulk_density",
        lambda *a, **k: {"parameter": "bulk_density", "available": True, "value_scaled": 1.09},
    )


def test_ROSETTA输出必须标为估算且非已标定(monkeypatch):
    _fake_inputs(monkeypatch)
    result = pp.soil_hydraulic_parameters(29.86, 95.77)

    assert result["available"] is True
    assert result["is_measured"] is False
    assert result["is_calibrated"] is False
    assert "pedotransfer" in result["estimation_method"]
    assert "不是已标定参数" in result["calibration_note"]
    assert result["source"]["package"] == "rosetta-soil"
    assert result["source"]["license"] == "CC0 1.0"
    # 每个输出参数都必须带标准差（不确定度）
    assert set(result["values"]) == set(result["stdev"])
    assert result["applicability"]
    assert result["uncertainty"]


def test_ROSETTA容重单位冲突时只用质地(monkeypatch):
    _fake_inputs(monkeypatch)
    density = {"available": True, "value_scaled": 1.09, "unit_conflict": True}
    monkeypatch.setattr(pp, "fetch_bulk_density", lambda *a, **kw: density)
    result = pp.soil_hydraulic_parameters(29.86, 95.77)
    assert result["available"] and result["codes"] == ["2"]
    assert result["used_inputs"] == ["texture"]
    assert result["inputs"]["bulk_density"] == density
    assert "单位" in result["input_source_note"]


def test_ROSETTA拒绝无效输入和无效输出(monkeypatch):
    import json

    _fake_inputs(monkeypatch)
    for clay in (None, 99):
        values = {"sand": 45, "silt": 33, "clay": clay}
        monkeypatch.setattr(pp, "fetch_soil_texture", lambda *a, values=values, **kw: {"available": True, "values_percent": values})
        result = pp.soil_hydraulic_parameters(29.86, 95.77)
        assert not result["available"]
        json.dumps(result, allow_nan=False)


def test_ROSETTA缺失时如实不可用(monkeypatch):
    _fake_inputs(monkeypatch)
    monkeypatch.setitem(sys.modules, "rosetta", None)
    result = pp.soil_hydraulic_parameters(29.86, 95.77)

    assert result["available"] is False
    assert "ROSETTA" in result["reason"]


def test_参数状态表如实反映ROSETTA是否可用():
    status = pp.parameter_status()
    assert "soil_hydraulic" in status
    if pp._rosetta_available():
        assert "pedotransfer" in status["soil_hydraulic"]
    else:
        assert "not_available" in status["soil_hydraulic"]


# ============================================================
# ISD：排除标定与验证用途
# ============================================================


def test_ISD被挡在标定与验证之外():
    verdict = rs.require_calibration_usable("ncei_isd")

    assert verdict["allowed"] is False
    assert "未核验" in verdict["reason"]
    rule = rs.USAGE_RULES["ncei_isd"]
    assert rule["calibration_usable"] is False
    assert rule["validation_usable"] is False


def test_再分析来源只允许在自身口径内标定():
    verdict = rs.require_calibration_usable("era5_open_meteo")

    assert verdict["allowed"] is True
    assert "不得迁移" in verdict["scope"]


def test_未登记来源不得用于标定():
    assert rs.require_calibration_usable("not_registered")["allowed"] is False


# ============================================================
# DEM：分辨率声明与西藏能力边界
# ============================================================


def test_重采样不得冒充高分辨率():
    statement = es.resolution_statement("copernicus_glo30", processed_resolution_m=10.0)

    assert statement["resampled"] is True
    assert statement["finest_original_resolution_m"] == 30.0
    assert statement["supports_site_level_hazard"] is False
    assert any("不得把它宣称为更高分辨率" in claim for claim in statement["claims"])
    assert statement["unresolved_constraint"]


def test_真高分辨率来源才支撑场地级结论():
    statement = es.resolution_statement("swisstopo_swissalti3d", processed_resolution_m=2.0)
    assert statement["supports_site_level_hazard"] is True
    assert statement["unresolved_constraint"] is None


def test_西藏路线如实标未解决():
    best = es.best_available_for(29.86, 95.77)
    assert best["meets_10m_target"] is False
    statement = es.resolution_statement(best["source_id"])
    assert statement["supports_site_level_hazard"] is False


# ============================================================
# 模型运行条件评估
# ============================================================


def test_运行条件评估覆盖全部候选方法():
    assessed = {item["method_id"]: item for item in mrd.assess_all()}
    assert len(assessed) == 10
    for item in assessed.values():
        assert item["verdict"] in (
            mrd.VERDICT_RUNNABLE_NOW,
            mrd.VERDICT_IN_HOUSE,
            mrd.VERDICT_NEEDS_AUTHORIZATION,
            mrd.VERDICT_RESEARCH_ONLY,
        )
        assert item["verdict_reason"]
        assert item["software"] is not None


def test_外部软件本轮不安装的结论如实():
    assessed = {item["method_id"]: item for item in mrd.assess_all()}
    for method_id in ("trigrs", "hec_ras", "basement"):
        assert assessed[method_id]["verdict"] == mrd.VERDICT_NEEDS_AUTHORIZATION
        assert assessed[method_id]["software"]["install_status"] == "not_installed_not_authorized"
    for method_id in ("rocfall", "ramms_rockfall", "ramms_debris", "flo2d", "samosat"):
        assert assessed[method_id]["verdict"] == mrd.VERDICT_RESEARCH_ONLY


def test_只有已跑过的开源替代算现在可运行():
    runnable = mrd.routes_able_to_run()
    assert len(runnable) == 1
    assert runnable[0]["actually_ran"] == "AvaFrame com1DFA"


def test_评估不改变准入状态():
    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    for hazard in ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst"):
        readiness = method_readiness(hazard, available_indicators=["DEM"])
        assert readiness["ready"] is False
        for method in readiness["methods"]:
            assert method["calibration_status"] == "not_calibrated"


def test_缺口清单包含本项目没有的输入():
    assessed = {item["method_id"]: item for item in mrd.assess_all()}
    hec = assessed["hec_ras"]
    assert any("本项目没有" in gap for gap in hec["gaps"])
