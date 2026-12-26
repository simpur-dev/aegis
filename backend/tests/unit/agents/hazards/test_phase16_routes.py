"""阶段 16 回归：路线输入核验、许可闸门与 AvaFrame 验证证据。

覆盖：
  - 雪崩场地级输入评估：西藏**不可运行**（缺 DEM 分辨率/释放区/雪深/重现期/验证事件），
    阿尔卑斯可运行但仍缺雪深与重现期；
  - 滑坡参数计划：只能做相对易发性，不能出绝对安全系数；
  - 滑坡负样本研究结论：没有合格的空间型同框负样本，无事件记录不得当负样本；
  - 冰湖溃决四项关键输入：坝体几何是硬阻塞、负样本数据集不存在；
  - Séchilienne 许可闸门：正式发布/训练前必须抛错；
  - AvaFrame 验证证据文件存在且明确写着"安装成功≠验证成功"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis.agents.hazards import route_inputs as ri
from aegis.agents.hazards.same_frame import assert_formal_use_allowed, formal_use_status

# ============================================================
# 雪崩场地级输入
# ============================================================


def test_西藏场地级运行不可行且逐项写明阻塞():
    result = ri.assess_site_inputs("avalanche", "tibet")

    assert result["site_level_runnable"] is False
    blockers = " ".join(result["blockers"])
    assert "DEM" in blockers or "≤10 m" in blockers
    assert "释放区" in blockers or "雪崩路径" in blockers
    # 每一项都必须带数据口径标签
    for item in result["items"]:
        assert item["data_kind"] in (
            ri.DATA_KIND_MEASURED,
            ri.DATA_KIND_REANALYSIS,
            ri.DATA_KIND_ESTIMATED,
            ri.DATA_KIND_ASSUMED,
            ri.DATA_KIND_MISSING,
        )


def test_阿尔卑斯可运行但仍缺雪深与重现期():
    result = ri.assess_site_inputs("avalanche", "swiss_alps")

    assert result["site_level_runnable"] is False
    missing = {item["input"] for item in result["items"] if item["data_kind"] == ri.DATA_KIND_MISSING}
    assert {"snow_depth_density", "return_period"} <= missing


def test_未知区域不编造可用性():
    result = ri.assess_site_inputs("avalanche", "nowhere")
    assert result["site_level_runnable"] is False
    assert all(item["data_kind"] == ri.DATA_KIND_MISSING for item in result["items"])


# ============================================================
# 滑坡
# ============================================================


def test_滑坡只能做相对易发性():
    plan = ri.landslide_parameter_plan()

    assert plan["feasible_analysis"]["relative_susceptibility"] is True
    assert plan["feasible_analysis"]["absolute_factor_of_safety"] is False
    assert plan["missing_inputs"]
    for entry in plan["strength_parameters"]:
        assert entry["is_measured"] is False
        assert entry["declared_range"][0] < entry["declared_range"][1]
    # 降雨必须标为再分析
    assert plan["available_inputs"]["rainfall"]["data_kind"] == ri.DATA_KIND_REANALYSIS


def test_滑坡负样本研究结论是不接入():
    research = ri.landslide_negative_research()

    assert "没有找到" in research["conclusion"]
    assert research["closest_candidate"]["negative_unit"].startswith("**仅时间域**")
    assert research["rule"]
    assert any("无记录" in item["reason"] for item in research["rejected"])


# ============================================================
# 冰湖溃决
# ============================================================


def test_冰湖溃决关键输入如实标注():
    sources = ri.glof_input_sources()

    assert sources["volume_level_curve"]["status"] == "可获得"
    assert "硬阻塞" in sources["dam_geometry"]["status"]
    assert sources["dam_geometry"]["sources"] == []
    finding = sources["breach_parameters"]["finding"]
    assert "溃口宽度" in finding and "土石坝" in finding
    assert "3 个" in sources["validation_cases"]["sources"][0]["finding"]
    assert "不存在" in sources["negatives"]["status"]
    assert "不是" in sources["negatives"]["constructible_route"]["caveats"][0]


def test_冰湖溃决不得运行伪定量模拟():
    sources = ri.glof_input_sources()
    assert "不运行" in sources["rule"]
    assert "不得伪造" in sources["rule"]


# ============================================================
# 许可闸门
# ============================================================


def test_Sechilienne许可未确认时正式使用被挡住():
    status = formal_use_status("sechilienne_omiv_resif")
    assert status["formal_use_allowed"] is False
    assert "CC BY-NC-SA" in status["reason"]

    with pytest.raises(PermissionError):
        assert_formal_use_allowed("sechilienne_omiv_resif")


def test_许可已确认的来源不被误挡():
    assert formal_use_status("slf_davos_daily")["formal_use_allowed"] is True
    assert_formal_use_allowed("slf_davos_daily")


def test_未登记来源不得用于正式用途():
    with pytest.raises(PermissionError):
        assert_formal_use_allowed("not_registered")


# ============================================================
# AvaFrame 验证证据
# ============================================================


def test_验证报告存在且写明三级结论():
    path = Path("data/avaframe_runs/avaframe_verification_report.json")
    if not path.exists():
        pytest.skip("尚未生成 AvaFrame 验证报告")
    report = json.loads(path.read_text(encoding="utf-8"))

    levels = report["verification_levels"]
    assert "已验证" in levels["installation_and_run"]
    assert "已验证" in levels["benchmark_validation"]
    assert "未验证" in levels["tibet_site_level_validation"]
    assert "≠" in report["rule"]
    # 敏感性分析必须给出多组结果
    assert len(report["sensitivity_avaArzl"]["rows"]) >= 3
    assert report["tibet_site_inputs"]["site_level_runnable"] is False


def test_基准收敛表随分辨率收敛():
    path = Path("data/avaframe_runs/avaframe_verification_report.json")
    if not path.exists():
        pytest.skip("尚未生成 AvaFrame 验证报告")
    report = json.loads(path.read_text(encoding="utf-8"))
    rows = report["benchmark_dam_break"]["convergence"]
    if not rows:
        pytest.skip("基准收敛表为空")
    errors = [row["h_error_L2"] for row in rows]
    assert errors[0] > errors[-1], "误差应随粒子数增加而下降"


def test_verify_rejects_incomplete_or_nonconverging_evidence(tmp_path):
    from tools.avaframe_run import verification_report

    def write(name, kind, **data):
        payload = {"run_kind": kind, "route": "avalanche", **data}
        (tmp_path / name).write_text(json.dumps(payload), encoding="utf-8")

    def benchmark(errors):
        write(
            "dambreak_result.json",
            "solver_benchmark",
            sim_rows=3,
            metrics={"nPart": [30, 10, 20], "hErrorL2": errors, "vhErrorL2": [0.2, 0.6, 0.5]},
        )

    benchmark([0.7, 0.5, 0.6])
    write("avaArzl_result.json", "scenario_simulation", sim_rows=2, input_layout=["DEM"])
    runs = [{"variant": key, "overrides": [key], "metrics": []} for key in ("A", "B", "C")]
    write("avaArzl_sensitivity.json", "parameter_sensitivity", runs=runs)
    with pytest.raises(ValueError, match="端点误差"):
        verification_report(tmp_path)
    benchmark([0.3, 0.7, 0.5])
    with pytest.raises(ValueError, match="峰值栅格"):
        verification_report(tmp_path)
    for run in runs:
        run["metrics"] = [{"max_peak_flow_thickness_m": 1.2}]
    write("avaArzl_sensitivity.json", "parameter_sensitivity", runs=runs)
    result = verification_report(tmp_path)
    assert result["benchmark_dam_break"]["convergence"][0]["particles"] == 10
    assert result["tibet_site_inputs"]["site_level_runnable"] is False
