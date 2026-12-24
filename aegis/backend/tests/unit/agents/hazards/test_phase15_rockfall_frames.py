"""阶段 15 回归：落石同框数据集（两种 Brienz 口径 + Séchilienne）与时间跨度口径修正。

覆盖：
  - 时间跨度按**实际间隔**计算（不是年份相减），门槛本身不变；
  - Brienz 两种口径（带空间交叉核对 / 仅逐日文件）差别只在核对强度，且都如实标注；
  - Séchilienne：只有 availability 覆盖达标的日子才算"被监测"；
    未知类型事件所在日期既不当正样本也不当负样本；R=落石才算正样本；
  - 落石数据集要么达标要么明确未通过，不下调门槛。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aegis.agents.hazards import sechilienne as sech
from aegis.agents.hazards.same_frame import build_brienz_same_frame, same_frame_dataset
from aegis.agents.hazards.validation_dataset import ADMISSION_CRITERIA, elapsed_years


# ============================================================
# 时间跨度口径
# ============================================================


def test_时间跨度按实际间隔而不是年份相减():
    samples = [
        {"time": "2018-01-01T00:00:00"},
        {"time": "2022-12-31T00:00:00"},
    ]
    span, start, end = elapsed_years(samples)

    assert start == "2018-01-01T00:00:00"
    assert end == "2022-12-31T00:00:00"
    # 1826 天 / 365.25 ≈ 4.999 年：整五个日历年，但实际间隔仍略小于 5.0
    assert 4.99 < span < 5.0
    assert ADMISSION_CRITERIA["min_time_span_years"] == 5.0


def test_单样本或空集不编造跨度():
    assert elapsed_years([])[0] == 0.0
    assert elapsed_years([{"time": "2020-01-01T00:00:00"}])[0] == 0.0


# ============================================================
# Brienz 两种口径
# ============================================================


def _write_brienz(tmp_path, daily_rows, spatial_rows=()):
    daily = tmp_path / "daily_rockfall.csv"
    daily.write_text("date;rockfall\n" + "\n".join(daily_rows) + "\n", encoding="utf-8")
    spatial = tmp_path / "spatial_rockfall_dataset.csv"
    spatial.write_text("timestamp;cat;GIS_class;lat;lon\n" + "\n".join(spatial_rows) + "\n", encoding="utf-8")
    return str(daily), str(spatial)


def test_两种口径都如实标注核对强度(tmp_path):
    daily_path, spatial_path = _write_brienz(
        tmp_path,
        [
            "2019-01-01 00:00:00+00:00;0",
            "2019-01-02 00:00:00+00:00;3",
            "2022-11-01 00:00:00;0",  # 无时区时间戳（文件后半段）
        ],
        ["2019-01-01 10:00:00+00;True;1;46.676;9.593"],  # 与逐日表矛盾的一天
    )

    with_check = build_brienz_same_frame(daily_path, spatial_path, cross_check=True)
    without_check = build_brienz_same_frame(daily_path, spatial_path, cross_check=False)

    assert with_check["frame_variant"] == "site_day_with_spatial_crosscheck"
    assert with_check["spatial_cross_check"] is True
    assert with_check["cross_file_conflicts"], "矛盾日必须被剔除并留档"
    assert without_check["frame_variant"] == "site_day_daily_file_only"
    assert without_check["spatial_cross_check"] is False
    assert without_check["outage_mask_available"] is False
    # 两种口径都不得声称有停机掩码
    assert with_check["outage_mask_available"] is False


def test_无时区时间戳不被默认当UTC(tmp_path):
    daily_path, spatial_path = _write_brienz(
        tmp_path,
        ["2019-01-02 00:00:00+00:00;3", "2022-11-01 00:00:00;0"],
    )
    frame = build_brienz_same_frame(daily_path, spatial_path, cross_check=False)

    by_day = {sample["time"][:10]: sample for sample in frame["positives"] + frame["negatives"]}
    assert by_day["2019-01-02"]["timestamp_timezone"] == "UTC+00:00"
    assert by_day["2022-11-01"]["timestamp_timezone"] == "unknown"


def test_落石同框数据集不达标时明确未通过(tmp_path):
    # 只有 1 天数据 → 跨度 0，必然未通过；不得为了通过而放宽
    daily_path, spatial_path = _write_brienz(tmp_path, ["2019-01-02 00:00:00+00:00;3"])
    dataset = same_frame_dataset(build_brienz_same_frame(daily_path, spatial_path, cross_check=False))

    assert dataset["admission"]["admitted"] is False
    assert "min_time_span_years" in dataset["admission"]["blocking"]
    assert dataset["admission"]["scope"] == "dataset_only"
    assert dataset["admission"]["model_admission"] == "not_granted"


# ============================================================
# Séchilienne
# ============================================================


def _spans(*pairs):
    return [
        (
            datetime.fromisoformat(start).replace(tzinfo=timezone.utc),
            datetime.fromisoformat(end).replace(tzinfo=timezone.utc),
        )
        for start, end in pairs
    ]


def test_只有覆盖达标的日期才算被监测():
    spans = _spans(
        ("2010-01-01T00:00:00", "2010-01-01T23:00:00"),  # 23 小时 → 达标
        ("2010-01-02T00:00:00", "2010-01-02T02:00:00"),  # 2 小时 → 不达标
    )
    coverage = sech.monitored_day_coverage(spans, min_coverage_hours=12.0)

    assert "2010-01-01" in coverage
    assert "2010-01-02" not in coverage


def test_未知类型事件所在日期既不当正样本也不当负样本():
    catalogue = [
        {"year": "2010", "month": "1", "day": "1", "type": "R"},  # 落石
        {"year": "2010", "month": "1", "day": "2", "type": "S"},  # 未知类型
        {"year": "2010", "month": "1", "day": "3", "type": "Q"},  # 微震（已核验非落石）
    ]
    spans = _spans(
        ("2010-01-01T00:00:00", "2010-01-04T00:00:00"),
    )
    frame = sech.build_sechilienne_same_frame(catalogue, spans)

    positive_days = {sample["time"][:10] for sample in frame["positives"]}
    negative_days = {sample["time"][:10] for sample in frame["negatives"]}

    assert positive_days == {"2010-01-01"}
    assert "2010-01-02" in frame["unknown_type_days"]
    assert "2010-01-02" not in negative_days
    # Q（微震）不是落石，且含义已核验 → 可以算未发生落石
    assert "2010-01-03" in negative_days


def test_没有波形支撑的事件日不进样本():
    catalogue = [{"year": "2009", "month": "2", "day": "1", "type": "R"}]
    spans = _spans(("2010-01-01T00:00:00", "2010-01-02T00:00:00"))
    frame = sech.build_sechilienne_same_frame(catalogue, spans)

    assert frame["positives"] == []
    assert frame["unmonitored_event_days"] == ["2009-02-01"]


def test_目录类型码只有已核验的才被当成落石():
    assert set(sech.CONFIRMED_TYPES) == {"R", "Q"}
    assert set(sech.UNVERIFIED_TYPES) == {"S", "N", "I"}
