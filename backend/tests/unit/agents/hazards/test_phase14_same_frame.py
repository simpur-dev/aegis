"""阶段 14 回归：正负样本同框数据集 + 两项预先声明的新准入标准。

覆盖：
  - 负样本必须自带单位口径三要素（sample_unit / observation_system / time_window_granularity）；
  - 正负样本单位一致性检查；
  - 负样本最小数量门槛（总量与测试集）；
  - 同框数据集（Brienz 落石 / 达沃斯雪崩）的构建、划分与准入评估；
  - 区域级数据集把不适用项（空间泄漏、点值协变量匹配、点匹配率）列为**未评估**而不是通过；
  - **数据集侧达标不等于模型可用**（注册表 ready 仍为 False）。
"""

from __future__ import annotations

import json

import pytest

from aegis.agents.hazards import negative_samples as ns
from aegis.agents.hazards.same_frame import (
    build_brienz_same_frame,
    build_davos_same_frame,
    same_frame_dataset,
)
from aegis.agents.hazards.validation_dataset import ADMISSION_CRITERIA

BRIENZ_SOURCE = ns.source_by_id("brienz_doppler_radar")
DAVOS_SOURCE = ns.source_by_id("slf_davos_daily")


def _davos_rows(positive_days: int, zero_days: int, start_year: int = 2010, day_step: int = 1) -> list[str]:
    """造一份达沃斯格式的逐日表：正负样本日**交替**出现，保证两者覆盖同一时间跨度。"""
    from datetime import date, timedelta

    rows = []
    total = positive_days + zero_days
    positives_left, zeros_left = positive_days, zero_days
    current = date(start_year, 1, 1)
    for index in range(total):
        take_positive = positives_left > 0 and (zeros_left == 0 or index % 2 == 0)
        if take_positive:
            rows.append(f"{current.isoformat()};{current.year};3;0.5;2;1")
            positives_left -= 1
        else:
            rows.append(f"{current.isoformat()};{current.year};2;0;0;0")
            zeros_left -= 1
        current += timedelta(days=day_step)
    return rows


def _write_davos(tmp_path, rows) -> str:
    path = tmp_path / "davos.csv"
    path.write_text("date;year;max.danger.corr;AAI_all;SIZE_1234;NATURAL.SIZE_1234\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return str(path)


def _write_brienz(tmp_path, daily_rows, spatial_rows=()) -> tuple[str, str]:
    daily = tmp_path / "daily_rockfall.csv"
    daily.write_text("date;rockfall\n" + "\n".join(daily_rows) + "\n", encoding="utf-8")
    spatial = tmp_path / "spatial_rockfall_dataset.csv"
    spatial.write_text("timestamp;cat;GIS_class;lat;lon\n" + "\n".join(spatial_rows) + "\n", encoding="utf-8")
    return str(daily), str(spatial)


# ============================================================
# 两项预先声明的标准
# ============================================================


def test_两项新标准在模块里预先声明():
    assert ADMISSION_CRITERIA["min_negative_samples"] == 200
    assert ADMISSION_CRITERIA["min_negative_test_samples"] == 50


def _base_negative(**overrides) -> dict:
    sample = {
        "source_id": "slf_davos_daily",
        "hazard_type": "avalanche",
        "time_start": "2016-01-01T00:00:00",
        "time_end": "2016-01-01T23:59:59",
        "spatial_extent": {"kind": "observation_region", "region_id": "SLF-Davos", "area_km2": 300.0},
        "observation_basis": "该日观测网未记录到雪崩",
        "observation_record_ref": "doi:10.16904/ENVIDAT.134#2016-01-01",
        "confidence": "medium",
        "evidence_class": ns.EVIDENCE_CONFIRMED,
        "sample_unit": "region_day",
        "observation_system": "SLF-Davos-observer-network",
        "time_window_granularity": "day",
    }
    sample.update(overrides)
    return sample


@pytest.mark.parametrize(
    "overrides, keyword",
    [
        ({"sample_unit": ""}, "样本单位"),
        ({"observation_system": ""}, "观测系统"),
        ({"time_window_granularity": ""}, "时间窗口粒度"),
        ({"time_window_granularity": "week"}, "时间窗口粒度"),
    ],
)
def test_负样本缺单位口径三要素一律拒绝(overrides, keyword):
    verdict = ns.admit_negative(_base_negative(**overrides))

    assert verdict["admitted"] is False
    assert any(keyword in reason for reason in verdict["reasons"]), verdict["reasons"]


def test_单位口径齐备的负样本可以通过():
    assert ns.admit_negative(_base_negative())["admitted"] is True


def test_单位一致性检查能识别口径不同():
    positive = [
        {
            "sample_unit": "point_event",
            "time_window_granularity": "day",
            "observation_system": "NASA_Global_Landslide_Catalog",
            "spatial_extent": {"kind": "point_radius"},
        }
    ]
    negative = [_base_negative()]

    result = ns.unit_consistency(positive, negative)

    assert result["consistent"] is False
    assert len(result["mismatches"]) >= 3


def test_单位一致性检查在同口径时通过():
    positive = [
        {
            "sample_unit": "region_day",
            "time_window_granularity": "day",
            "observation_system": "SLF-Davos-observer-network",
            "spatial_extent": {"kind": "observation_region", "region_id": "SLF-Davos", "area_km2": 300.0},
        }
    ]
    result = ns.unit_consistency(positive, [_base_negative()])

    assert result["consistent"] is True
    assert result["mismatches"] == []


# ============================================================
# 同框数据集
# ============================================================


def test_达沃斯同框数据集满足数据集侧条件(tmp_path):
    path = _write_davos(tmp_path, _davos_rows(positive_days=400, zero_days=400, start_year=2005, day_step=4))
    dataset = same_frame_dataset(build_davos_same_frame(path))
    summary = dataset["summary"]
    admission = dataset["admission"]

    assert summary["event_samples"] == 400
    assert summary["admitted_negative_samples"] == 400
    assert summary["unit_consistency"]["consistent"] is True
    assert summary["negative_frame_overlap"]["overlap_ratio"] == 1.0
    assert summary["time_span_years"] >= 5
    # 单区域：只做时间切分，不做空间清洗
    assert dataset["split"]["strategy"] == "time_ordered_split_single_region"
    assert dataset["split"]["purged_count"] == 0
    assert dataset["split"]["leaked_spatial_cells"] is None
    assert admission["admitted"] is True
    assert admission["blocking"] == []
    # 区域级样本不做点值协变量匹配：相关项必须写成"未评估"而不是通过
    not_evaluated = {item["metric"] for item in admission["not_evaluated"]}
    assert {"min_covariate_match_ratio", "min_reliable_covariate_match_ratio", "min_point_matchable_ratio"} <= not_evaluated
    assert "max_leaked_spatial_cells" in not_evaluated


def test_负样本数量不足时不得通过(tmp_path):
    path = _write_davos(tmp_path, _davos_rows(positive_days=400, zero_days=60, start_year=2005))
    admission = same_frame_dataset(build_davos_same_frame(path))["admission"]

    assert admission["admitted"] is False
    assert "min_negative_samples" in admission["blocking"]


def test_时间跨度不足时不得通过(tmp_path):
    # 正负样本都在同一年内 → 时间跨度 0 年
    rows = _davos_rows(positive_days=400, zero_days=400, start_year=2015, day_step=1)
    path = _write_davos(tmp_path, rows)
    admission = same_frame_dataset(build_davos_same_frame(path))["admission"]

    assert admission["admitted"] is False
    assert "min_time_span_years" in admission["blocking"]


def test_Brienz同框数据集正负样本同源(tmp_path):
    # 1 月 3 日逐日表为 0，但空间表当天有事件 → 必须判为矛盾并剔除
    daily_rows = [f"2019-01-{day:02d} 00:00:00+00:00;{0 if day in (1, 2, 3) else 2}" for day in range(1, 29)]
    daily_path, spatial_path = _write_brienz(
        tmp_path,
        daily_rows,
        # 空间表里给一条与逐日表矛盾的日子（逐日 0、空间有事件）
        ["2019-01-03 10:00:00+00;True;1;46.676;9.593"],
    )
    frame = build_brienz_same_frame(daily_path, spatial_path)
    dataset = same_frame_dataset(frame)

    assert frame["cross_file_conflicts"], "矛盾日必须被剔除并留档"
    assert dataset["summary"]["unit_consistency"]["consistent"] is True
    assert dataset["summary"]["negative_frame_overlap"]["overlap_ratio"] == 1.0
    # 正样本必须来自同一雷达系统
    assert all(sample["observation_system"] == "Brienz-Doppler-radar" for sample in dataset["samples"])
    assert all(sample["label"] == "event" for sample in dataset["samples"])
    assert all(sample["label"] == "non_event" for sample in dataset["negatives"])
    # 只有 4 年数据 → 时间跨度不足
    assert "min_time_span_years" in dataset["admission"]["blocking"]


def test_零检出与有事件的日子互为对照且语义写明(tmp_path):
    daily_rows = ["2019-01-01 00:00:00+00:00;0", "2019-01-02 00:00:00+00:00;5"]
    daily_path, spatial_path = _write_brienz(tmp_path, daily_rows)
    frame = build_brienz_same_frame(daily_path, spatial_path)

    positive = frame["positives"][0]
    negative = frame["negatives"][0]
    assert positive["event_count"] == 5
    assert negative["event_count"] == 0
    assert "不等于" in negative["semantics"]
    assert positive["sample_unit"] == negative["sample_unit"] == "site_day"


# ============================================================
# 数据集侧达标 ≠ 模型可用
# ============================================================


def test_同框数据集达标也不会让方法变成可用(tmp_path, monkeypatch):
    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    (tmp_path / "avalanche_same_frame_summary.json").write_text(
        json.dumps(
            {
                "hazard_type": "avalanche",
                "dataset_kind": "same_frame_monitoring",
                "summary": {"event_samples": 400, "admitted_negative_samples": 400},
                "admission": {"admitted": True, "blocking": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    readiness = method_readiness("avalanche", available_indicators=["DEM"])

    assert readiness["ready"] is False
    assert readiness["same_frame_evidence"] is not None
    assert readiness["same_frame_evidence"]["admission"]["admitted"] is True
    assert "不改变任何方法的标定/验证状态" in readiness["same_frame_note"]
    for method in readiness["methods"]:
        assert method["calibration_status"] == "not_calibrated"
        assert method["validation_status"] == "not_validated_in_project"


def test_同框数据集落盘与读取(tmp_path, monkeypatch):
    from aegis.agents.hazards.same_frame import load_same_frame_evidence, save_same_frame_dataset

    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = _write_davos(tmp_path, _davos_rows(positive_days=30, zero_days=30, start_year=2010))
    dataset = same_frame_dataset(build_davos_same_frame(path))
    saved = save_same_frame_dataset(dataset)

    evidence = load_same_frame_evidence("avalanche")
    assert "same_frame" in saved
    assert evidence["dataset_kind"] == "same_frame_monitoring"
    assert evidence["summary"]["event_samples"] == 30
