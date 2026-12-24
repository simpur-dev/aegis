"""阶段 13 回归：负样本框架 + 验证数据集质量审查修复。

覆盖：
  - 负样本三分类：只有 confirmed_non_event 且证据齐备、可信度够的样本能进集合；
  - 目录"无记录"不得当负样本；不可判定不得当负样本；
  - 落盘的负样本文件在读取时**重新校验**（改坏的文件进不来）；
  - GLOF 目录顶部的列说明行不再被当成事件；
  - 事件时间不确定度、协变量可信度分级、可信匹配率（新准入检查）；
  - 划分诊断与空间备选划分；小样本灾种不适合独立建模；
  - 准入结论仍然是不通过（不得因为框架建好就变"可用"）。
"""

from __future__ import annotations

import json

import pytest

from aegis.agents.hazards import negative_samples as ns
from aegis.agents.hazards.data_agent.tools import real_data_source as rds
from aegis.agents.hazards.validation_dataset import (
    ADMISSION_CRITERIA,
    build_event_samples,
    build_validation_dataset,
    enrich_rainfall,
    modeling_feasibility,
    split_diagnostics,
)

CONFIRMED = ns.NegativeSource(
    source_id="demo_confirmed",
    name="演示监测站",
    provider="演示机构",
    url="https://example.invalid/monitor",
    hazard_types=("debris_flow",),
    observation_basis="沟道流量计与雨量计连续运行，事件清单明确记录该场次无泥石流",
    monitored_extent="站点控制的流域范围",
    observation_period="2015-01-01 至 2020-12-31",
    evidence_class=ns.EVIDENCE_CONFIRMED,
    evidence_note="站点逐场次记录了『无泥石流』",
    machine_accessible=True,
    confidence="high",
    verified_at="2026-12-21",
    verified_via="unit test fixture",
)

NO_RECORD = ns.NegativeSource(
    source_id="demo_catalog",
    name="演示事件目录",
    provider="演示机构",
    url="https://example.invalid/catalog",
    hazard_types=("debris_flow", "landslide"),
    observation_basis="只登记发生过的事件",
    monitored_extent="无监测范围定义",
    observation_period="不定期",
    evidence_class=ns.EVIDENCE_NO_RECORD,
    evidence_note="没有记录≠未发生",
    machine_accessible=True,
    confidence="high",
)

UNDETERMINABLE = ns.NegativeSource(
    source_id="demo_sparse_satellite",
    name="演示稀疏影像",
    provider="演示机构",
    url="https://example.invalid/sat",
    hazard_types=("debris_flow",),
    observation_basis="重访周期 16 天的光学影像",
    monitored_extent="影像覆盖区",
    observation_period="2018-2020",
    evidence_class=ns.EVIDENCE_UNDETERMINABLE,
    evidence_note="重访间隔无法排除短历时事件",
    machine_accessible=True,
    confidence="medium",
)


def _sample(**overrides) -> dict:
    base = {
        "source_id": "demo_confirmed",
        "hazard_type": "debris_flow",
        "time_start": "2016-07-01T00:00:00",
        "time_end": "2016-07-03T00:00:00",
        "spatial_extent": {"kind": "point_radius", "latitude": 30.0, "longitude": 96.0, "radius_km": 2.0},
        "observation_basis": "该场次降雨期间站点连续监测，未记录到泥石流",
        "observation_record_ref": "station-record-2016-07-02",
        "confidence": "high",
        # 阶段 14 起必填的单位口径三要素
        "sample_unit": "site_event",
        "observation_system": "demo-monitoring-network",
        "time_window_granularity": "day",
    }
    base.update(overrides)
    return base


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(ns, "NEGATIVE_SOURCES", (CONFIRMED, NO_RECORD, UNDETERMINABLE))
    return ns


# ============================================================
# 负样本三分类
# ============================================================


def test_证据齐备的确认未发生样本可以进集合(registry):
    verdict = registry.admit_negative(_sample())
    assert verdict["admitted"] is True, verdict["reasons"]


def test_目录无记录不得作为负样本(registry):
    verdict = registry.admit_negative(_sample(source_id="demo_catalog"))

    assert verdict["admitted"] is False
    assert any("no_record_only" in reason for reason in verdict["reasons"])


def test_不可判定的观测不得作为负样本(registry):
    verdict = registry.admit_negative(_sample(source_id="demo_sparse_satellite"))

    assert verdict["admitted"] is False
    assert any("undeterminable" in reason for reason in verdict["reasons"])


def test_样本自称确认但来源不是确认类仍被拒(registry):
    verdict = registry.admit_negative(
        _sample(source_id="demo_catalog", evidence_class=ns.EVIDENCE_CONFIRMED)
    )

    assert verdict["admitted"] is False
    assert any("不产出负样本" in reason for reason in verdict["reasons"])


def test_未登记来源一律拒绝(registry):
    verdict = registry.admit_negative(_sample(source_id="not_registered"))

    assert verdict["admitted"] is False
    assert any("注册表" in reason for reason in verdict["reasons"])


def test_灾种不匹配一律拒绝(registry):
    verdict = registry.admit_negative(_sample(hazard_type="landslide"))

    assert verdict["admitted"] is False
    assert any("不覆盖灾种" in reason for reason in verdict["reasons"])


@pytest.mark.parametrize(
    "overrides, keyword",
    [
        ({"observation_basis": ""}, "观测依据"),
        ({"observation_record_ref": ""}, "观测记录引用"),
        ({"time_start": ""}, "观测时段"),
        ({"time_end": "2016-06-30T00:00:00"}, "time_end"),
        ({"spatial_extent": {"kind": "point_radius", "latitude": 30.0}}, "空间范围"),
        ({"spatial_extent": {"kind": "unknown_kind"}}, "空间范围"),
        ({"confidence": "low"}, "可信度"),
    ],
)
def test_证据不完整的样本逐条给出拒绝原因(registry, overrides, keyword):
    verdict = registry.admit_negative(_sample(**overrides))

    assert verdict["admitted"] is False
    assert any(keyword in reason for reason in verdict["reasons"]), verdict["reasons"]


def test_空注册表时不产出任何负样本(monkeypatch):
    monkeypatch.setattr(ns, "NEGATIVE_SOURCES", ())
    availability = ns.negative_availability("debris_flow")

    assert availability["negatives_available"] is False
    assert availability["admitted_negative_samples"] == 0
    assert "不构造负样本" in availability["reason"]


def test_只有无记录与不可判定来源时如实说明(registry):
    registry.NEGATIVE_SOURCES = (NO_RECORD, UNDETERMINABLE)
    availability = registry.negative_availability("debris_flow")

    assert availability["negatives_available"] is False
    assert availability["confirmed_non_event_source_count"] == 0
    assert "confirmed_non_event" in availability["reason"]


# ============================================================
# 落盘读取时重新校验
# ============================================================


def test_落盘文件在读取时重新校验(tmp_path, registry, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = registry.negative_sample_path("debris_flow")
    path.parent.mkdir(parents=True, exist_ok=True)
    # 文件里混进一条伪造的"已确认"样本（来源其实是事件目录）
    path.write_text(
        json.dumps({"samples": [_sample(), _sample(source_id="demo_catalog")]}, ensure_ascii=False),
        encoding="utf-8",
    )

    loaded = registry.load_negative_samples("debris_flow")

    assert loaded["admitted_count"] == 1
    assert loaded["rejected_count"] == 1
    assert any("no_record_only" in reason for reason in loaded["rejected"][0]["reasons"])


def test_负样本文件损坏时不抛异常且不产出样本(tmp_path, registry, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = registry.negative_sample_path("debris_flow")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    loaded = registry.load_negative_samples("debris_flow")

    assert loaded["admitted_count"] == 0
    assert loaded["loaded"] is False


def test_有通过校验的负样本时可用性为真(tmp_path, registry, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = registry.negative_sample_path("debris_flow")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"samples": [_sample()]}, ensure_ascii=False), encoding="utf-8")

    availability = registry.negative_availability("debris_flow")

    assert availability["negatives_available"] is True
    assert availability["admitted_negative_samples"] == 1


# ============================================================
# 目录数据质量修复
# ============================================================


def test_GLOF列说明行被识别且不算事件():
    description = {
        "ID": "running number (regionally)",
        "Date": "Reported date of GLOF",
        "Latitude": "Y coordinate",
        "Longitude": "X coordinate",
        "Country": "Source location of the GLOF",
    }
    example = {"ID": "", "Date": "YYYY-MM-DD", "Latitude": "XX.XX°", "Country": "e.g. Pakistan"}
    real_event = {"ID": "12", "Date": "1972-08-04", "Latitude": "29.5", "Longitude": "95.5", "Country": "China"}

    assert rds._glof_is_description_row(description) is True
    assert rds._glof_is_description_row(example) is True
    assert rds._glof_is_description_row(real_event) is False


def test_真实GLOF目录不再把说明行当事件():
    if not rds.EXTRACT_ROOT.is_dir():
        pytest.skip("本机未安装历史事件目录")

    result = rds.load_real_events("glacial_lake_outburst", {"scope": "global", "region": ""})
    files = result["catalog_files"]

    assert files[0]["skipped_description_rows"] > 0
    # 说明行没有坐标；跳过它们之后，事件里不应再出现坐标列是说明文字的记录
    for event in result["events"]:
        assert not isinstance(event.get("latitude"), str)
        assert event.get("location_accuracy_status") == "not_provided_by_catalog"


def test_真实GLOF事件带目录自带的时间范围与确定性():
    if not rds.EXTRACT_ROOT.is_dir():
        pytest.skip("本机未安装历史事件目录")

    result = rds.load_real_events("glacial_lake_outburst", {"scope": "global", "region": ""})
    events = result["events"]

    assert any(event.get("date_min") and event.get("date_max") for event in events)
    assert any(event.get("certainty_level_before") for event in events)
    # 原始串必须保留（目录里有只给年份的写法）
    assert any(event.get("date_min_raw") for event in events)


# ============================================================
# 样本质量口径
# ============================================================


def _fake_loader(events, detail="FAKE_CATALOG"):
    def loader(hazard_type, query_params=None):
        return {
            "events": list(events),
            "data_source": "historical_catalog",
            "data_source_detail": detail,
            "catalog_status": "ok",
            "catalog_files": [{"file": "fake.csv", "status": "ok"}],
            "unavailable": [],
            "is_mock": False,
        }

    return loader


def _event(event_id, time, lat, lon, **extra):
    base = {
        "event_id": event_id,
        "time": time,
        "latitude": lat,
        "longitude": lon,
        "region": "某地",
        "source_name": "测试来源",
        "source_link": "",
    }
    base.update(extra)
    return base


@pytest.fixture
def patched_catalog(monkeypatch):
    def install(events):
        monkeypatch.setattr(rds, "load_real_events", _fake_loader(events))

    return install


def test_时间不确定度按目录口径记录(patched_catalog):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5),  # 只有日精度 → 1 天
            _event("2", "2010-06-01T00:00:00", 29.6, 95.6, date_min="2010-05-25", date_max="2010-06-05"),
        ]
    )
    dataset = build_event_samples("landslide")
    quality = [s["quality"] for s in dataset["samples"]]

    assert quality[0]["time_uncertainty_days"] == 1.0
    assert quality[1]["time_uncertainty_days"] == 11.0
    # 时区目录没给，如实标 unknown
    assert all(item["event_timezone"] == "unknown" for item in quality)


def test_协变量可信度分级(patched_catalog):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="exact"),
            _event("2", "2010-06-02T00:00:00", 29.6, 95.6, location_accuracy="5km"),
            _event("3", "2010-06-03T00:00:00", 29.7, 95.7, location_accuracy="50km"),
            _event("4", "2010-06-04T00:00:00", 29.8, 95.8),
        ]
    )
    dataset = build_event_samples("landslide")
    tiers = [s["quality"]["covariate_reliability"] for s in dataset["samples"]]

    assert tiers == ["high", "medium", "low", "unknown"]
    summary = dataset["summary"]
    assert summary["reliability_high_samples"] == 1
    assert summary["reliability_medium_samples"] == 1
    assert summary["reliability_low_samples"] == 1
    assert summary["reliability_unknown_samples"] == 1


def test_降雨匹配额外给出窗口内最大连续24h与时区未知(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="1km")])
    # 事件日（最后 24 个值）无雨，但前两天有雨：错位会把雨量整体低估
    series = [5.0] * 48 + [0.0] * 48
    monkeypatch.setattr(
        "aegis.agents.hazards.validation_dataset._fetch_archive_precipitation",
        lambda *args, **kwargs: {"hourly": {"precipitation": series}},
    )
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=5)

    covariates = dataset["samples"][0]["covariates"]
    assert covariates["rainfall_sum_24h_mm"] == 0.0
    assert covariates["rainfall_max_rolling_24h_mm"] == 120.0
    assert covariates["rainfall_event_timezone"] == "unknown"
    assert covariates["rainfall_reliability"] == "high"


def test_时间错位被量化披露而不是只写一句说明(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="1km")])
    # 事件日无雨、前两天有雨：事件日窗口会低估
    series = [5.0] * 48 + [0.0] * 48
    monkeypatch.setattr(
        "aegis.agents.hazards.validation_dataset._fetch_archive_precipitation",
        lambda *args, **kwargs: {"hourly": {"precipitation": series}},
    )
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=5)
    summary = dataset["summary"]

    assert summary["rainfall_rolling_exceeds_event_day_count"] == 1
    assert summary["rainfall_rolling_vs_event_day_ratio_median"] is None  # 事件日为 0，比值不可算


def test_可信匹配率是独立准入检查且未匹配时未通过(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = build_validation_dataset("landslide")["admission"]

    assert "min_reliable_covariate_match_ratio" in admission["blocking"]
    assert ADMISSION_CRITERIA["min_reliable_covariate_match_ratio"] == ADMISSION_CRITERIA["min_covariate_match_ratio"]


def test_定位精度差的匹配不计入可信匹配(patched_catalog, monkeypatch):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="exact"),
            _event("2", "2010-06-02T00:00:00", 29.6, 95.6, location_accuracy="50km"),
        ]
    )
    monkeypatch.setattr(
        "aegis.agents.hazards.validation_dataset._fetch_archive_precipitation",
        lambda *args, **kwargs: {"hourly": {"precipitation": [1.0] * 96}},
    )
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=5)
    from aegis.agents.hazards.validation_dataset import evaluate_admission, split_samples

    split_samples(dataset)
    admission = evaluate_admission(dataset)

    assert dataset["summary"]["rainfall_matched"] == 2
    assert dataset["summary"]["rainfall_matched_reliable"] == 1
    check = next(item for item in admission["checks"] if item["check"] == "min_reliable_covariate_match_ratio")
    assert check["ok"] is False
    assert "1/2" in check["detail"]


# ============================================================
# 划分诊断与小样本
# ============================================================


def test_划分诊断给出清洗比例与备选空间划分(patched_catalog):
    events = [_event(f"a{i}", f"20{10 + i:02d}-06-01T00:00:00", 29.5, 95.5) for i in range(6)]
    events += [_event(f"b{i}", f"20{10 + i:02d}-06-01T00:00:00", 31.5, 97.5) for i in range(6)]
    patched_catalog(events)

    dataset = build_validation_dataset("landslide")
    diagnostics = dataset["split_diagnostics"]

    assert diagnostics["purged_fraction"] > 0
    assert "清洗" in diagnostics["representativeness_note"]
    # 备选空间划分一并留档，且同样不泄漏
    assert dataset["split_spatial"]["leaked_spatial_cells"] == 0
    assert dataset["split_diagnostics_spatial"]["purged_fraction"] == 0.0


def test_格网整组按时间排序的划分不丢样本且无泄漏(patched_catalog):
    # 同一格网里放多个年份的事件（复发热点）：时间切分会整格清洗掉，cell_time 不会
    events = [_event(f"a{i}", f"20{10 + i:02d}-06-01T00:00:00", 29.5, 95.5) for i in range(6)]
    events += [_event(f"b{i}", f"20{10 + i:02d}-06-01T00:00:00", 31.5, 97.5) for i in range(6)]
    events += [_event(f"c{i}", f"20{10 + i:02d}-06-01T00:00:00", 33.5, 99.5) for i in range(6)]
    patched_catalog(events)

    dataset = build_validation_dataset("landslide")
    split = dataset["split_cell_time"]

    assert split["strategy"] == "cell_group_split_ordered_by_cell_time"
    assert split["leaked_spatial_cells"] == 0
    assert split["purged_count"] == 0
    total = len(split["train"]) + len(split["validation"]) + len(split["test"])
    assert total == len(dataset["samples"]), "整组划分不得丢样本"
    # 训练/测试不得共享格网
    by_id = {s["sample_id"]: s for s in dataset["samples"]}
    test_cells = {by_id[i]["spatial_cell"] for i in split["test"]}
    train_cells = {by_id[i]["spatial_cell"] for i in split["train"] + split["validation"]}
    assert not (test_cells & train_cells)
    assert dataset["split_diagnostics_cell_time"]["purged_fraction"] == 0.0


def test_清洗密度比被披露(patched_catalog):
    events = [_event(f"a{i}", f"20{10 + i:02d}-06-01T00:00:00", 29.5, 95.5) for i in range(8)]
    events += [_event(f"b{i}", f"20{10 + i:02d}-06-01T00:00:00", 31.5, 97.5) for i in range(2)]
    patched_catalog(events)

    diagnostics = build_validation_dataset("landslide")["split_diagnostics"]

    assert diagnostics["purged_fraction"] > 0
    assert diagnostics["purged_density_ratio_vs_train"] is not None
    assert "密度" in diagnostics["representativeness_note"]


def test_小样本灾种判定为不适合独立建模(patched_catalog):
    patched_catalog([_event(str(i), f"20{10 + i:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(10)])
    dataset = build_validation_dataset("avalanche")

    feasibility = dataset["modeling_feasibility"]
    assert feasibility["independent_modeling_feasible"] is False
    assert any("可用事件样本" in reason for reason in feasibility["blockers"])


def test_划分诊断在空数据集上不抛异常():
    diagnostics = split_diagnostics({"samples": [], "split": {}})
    assert diagnostics["purged_fraction"] == 0.0
    assert modeling_feasibility({"summary": {}, "split": {}})["independent_modeling_feasible"] is False


# ============================================================
# 准入仍然严格
# ============================================================


def test_框架建好不等于准入通过(patched_catalog, monkeypatch):
    monkeypatch.setattr(ns, "NEGATIVE_SOURCES", (CONFIRMED,))
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(400)])

    admission = build_validation_dataset("landslide")["admission"]

    assert admission["admitted"] is False
    assert "require_negatives" in admission["blocking"]


def test_来源可达性探测如实返回结果():
    class _Response:
        status = 200
        headers = {"Content-Type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    ok = ns.probe_source_access("https://example.invalid/a", opener=lambda request, timeout=None: _Response())
    assert ok["reachable"] is True
    assert ok["status"] == 200

    def boom(request, timeout=None):
        raise OSError("connection refused")

    failed = ns.probe_source_access("https://example.invalid/b", opener=boom)
    assert failed["reachable"] is False
    assert "OSError" in failed["note"]


# ============================================================
# 负样本接入（达沃斯逐日雪崩活动）
# ============================================================


def _davos_csv(tmp_path, rows) -> str:
    header = "date;year;max.danger.corr;AAI_all;SIZE_1234;NATURAL.SIZE_1234"
    path = tmp_path / "davos.csv"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return str(path)


def test_只有零活动日才成为候选负样本(tmp_path):
    path = _davos_csv(
        tmp_path,
        [
            "2016-01-05;2016;2;0;0;0",  # 零活动 → 候选
            "2016-01-06;2016;3;0.4;2;1",  # 有雪崩 → 不是
            "2016-01-07;2016;2;0;1;0",  # 规模计数非零 → 不是
            ";2016;2;0;0;0",  # 没有日期 → 不是
        ],
    )
    from aegis.agents.hazards.negative_ingest import build_davos_negatives, parse_davos_rows

    candidates = build_davos_negatives(parse_davos_rows(path))

    assert len(candidates) == 1
    sample = candidates[0]
    assert sample["time_start"] == "2016-01-05T00:00:00"
    assert sample["sample_unit"] == "region_day"
    assert sample["spatial_extent"]["kind"] == "observation_region"
    assert sample["spatial_extent"]["area_is_approximate"] is True
    # 语义必须写明"未记录到"不等于"确认未发生"
    assert "未记录到" in sample["observation_basis"]
    assert "不等于" in sample["semantics"]
    assert sample["observation_record_ref"].endswith("#2016-01-05")


def test_候选负样本通过逐条校验并落盘后重新校验(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path / "validation"))
    path = _davos_csv(tmp_path, ["2016-01-05;2016;2;0;0;0", "2016-01-08;2016;1;0;0;0"])
    from aegis.agents.hazards.negative_ingest import ingest_davos

    result = ingest_davos(path, save=True)
    assert result["admitted_count"] == 2
    assert result["rejected_count"] == 0

    loaded = ns.load_negative_samples("avalanche")
    assert loaded["admitted_count"] == 2
    assert loaded["loaded"] is True


def test_注册表覆盖五类灾害且无记录来源不产出负样本():
    for hazard in ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst"):
        sources = ns.sources_for(hazard)
        assert sources, f"{hazard} 没有任何已核验的候选来源记录"

    by_class = {}
    for source in ns.NEGATIVE_SOURCES:
        by_class.setdefault(source.evidence_class, []).append(source.source_id)
    assert by_class.get(ns.EVIDENCE_NO_RECORD), "必须留档『只有事件记录』的来源"
    assert by_class.get(ns.EVIDENCE_UNDETERMINABLE), "必须留档『不可判定』的来源"
    # 本项目自己的事件目录必须被明确标成 no_record_only
    assert ns.source_by_id("nasa_glc_catalog").evidence_class == ns.EVIDENCE_NO_RECORD
    assert ns.source_by_id("glof_database_v4").evidence_class == ns.EVIDENCE_NO_RECORD
    # 每个来源都必须写明观测依据与核验时点
    for source in ns.NEGATIVE_SOURCES:
        assert source.observation_basis.strip(), source.source_id
        assert source.verified_at, source.source_id
        assert source.url.startswith("http"), source.source_id


def test_负样本与事件目录矛盾时不得算作可用(tmp_path, monkeypatch, patched_catalog):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = ns.negative_sample_path("avalanche")
    path.parent.mkdir(parents=True, exist_ok=True)
    # 达沃斯附近（46.80N, 9.83E）当天既有"未记录到雪崩"又有事件 → 矛盾
    sample = {
        "source_id": "slf_davos_daily",
        "hazard_type": "avalanche",
        "time_start": "2016-01-05T00:00:00",
        "time_end": "2016-01-05T23:59:59",
        "spatial_extent": {"kind": "observation_region", "region_id": "SLF-Davos", "area_km2": 300.0},
        "observation_basis": "该日观测网未记录到雪崩",
        "observation_record_ref": "doi:10.16904/ENVIDAT.134#2016-01-05",
        "confidence": "medium",
        "evidence_class": ns.EVIDENCE_CONFIRMED,
        "sample_unit": "region_day",
        "observation_system": "SLF-Davos-observer-network",
        "time_window_granularity": "day",
    }
    path.write_text(json.dumps({"samples": [sample]}, ensure_ascii=False), encoding="utf-8")
    patched_catalog([_event("x1", "2016-01-05T00:00:00", 46.81, 9.84, source_name="测试")])

    dataset = build_event_samples("avalanche")
    summary = dataset["summary"]

    assert summary["negative_event_conflicts"] == 1
    assert summary["negatives_available"] is False
    assert "矛盾" in summary["negatives_reason"]


def test_有负样本也不会自动把方法改成已标定(tmp_path, monkeypatch, patched_catalog):
    landslide_source = ns.NegativeSource(
        source_id="demo_confirmed_landslide",
        name="演示滑坡监测",
        provider="演示机构",
        url="https://example.invalid/landslide-monitor",
        hazard_types=("landslide",),
        observation_basis="监测期内未记录到滑坡",
        monitored_extent="监测区",
        observation_period="2010-2020",
        evidence_class=ns.EVIDENCE_CONFIRMED,
        evidence_note="逐期记录了未发生",
        machine_accessible=True,
        confidence="high",
    )
    monkeypatch.setattr(ns, "NEGATIVE_SOURCES", (landslide_source,))
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    path = ns.negative_sample_path("landslide")
    path.parent.mkdir(parents=True, exist_ok=True)
    sample = _sample(hazard_type="landslide", source_id="demo_confirmed_landslide")
    path.write_text(json.dumps({"samples": [sample] * 3}, ensure_ascii=False), encoding="utf-8")
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(400)])

    dataset = build_validation_dataset("landslide")
    assert dataset["summary"]["negatives_available"] is True
    assert dataset["summary"]["admitted_negative_samples"] == 3

    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    readiness = method_readiness("landslide", available_indicators=["DEM"])
    assert readiness["ready"] is False
    for method in readiness["methods"]:
        assert method["calibration_status"] == "not_calibrated"
        assert method["validation_status"] == "not_validated_in_project"


# ============================================================
# 采样框匹配（阶段 13 新增）与"数据集达标≠模型可用"
# ============================================================


def _write_negative_file(tmp_path, samples):
    path = ns.negative_sample_path("avalanche")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"samples": samples}, ensure_ascii=False), encoding="utf-8")
    return path


def _davos_sample(day: str) -> dict:
    return {
        "source_id": "slf_davos_daily",
        "hazard_type": "avalanche",
        "time_start": f"{day}T00:00:00",
        "time_end": f"{day}T23:59:59",
        "spatial_extent": {"kind": "observation_region", "region_id": "SLF-Davos", "area_km2": 300.0},
        "observation_basis": "该日观测网未记录到雪崩",
        "observation_record_ref": f"doi:10.16904/ENVIDAT.134#{day}",
        "confidence": "medium",
        "evidence_class": ns.EVIDENCE_CONFIRMED,
        "sample_unit": "region_day",
        "observation_system": "SLF-Davos-observer-network",
        "time_window_granularity": "day",
    }


def test_负样本与正样本不同框时不得通过(tmp_path, monkeypatch, patched_catalog):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    _write_negative_file(tmp_path, [_davos_sample("2016-01-05")])
    # 事件全部在西藏，离达沃斯十万八千里
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(400)])

    dataset = build_validation_dataset("avalanche")
    admission = dataset["admission"]

    assert dataset["summary"]["negative_frame_overlap"]["overlap_ratio"] == 0.0
    assert "min_negative_frame_overlap_ratio" in admission["blocking"]
    assert admission["admitted"] is False


def test_负样本与正样本同框时该项通过(tmp_path, monkeypatch, patched_catalog):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    _write_negative_file(tmp_path, [_davos_sample("2016-01-05")])
    # 事件就在达沃斯附近（46.80N, 9.83E），但不在负样本那一天
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 46.8 + i * 0.01, 9.83) for i in range(400)])

    dataset = build_validation_dataset("avalanche")
    check = next(item for item in dataset["admission"]["checks"] if item["check"] == "min_negative_frame_overlap_ratio")

    assert check["ok"] is True
    assert dataset["summary"]["negative_frame_overlap"]["overlap_ratio"] == 1.0


def test_没有负样本时该项列为未评估而不是通过(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = build_validation_dataset("landslide")["admission"]

    assert all(item["check"] != "min_negative_frame_overlap_ratio" for item in admission["checks"])
    assert any(item["metric"] == "min_negative_frame_overlap_ratio" for item in admission["not_evaluated"])


def test_数据集结论永远只覆盖数据集层面(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = build_validation_dataset("landslide")["admission"]

    assert admission["scope"] == "dataset_only"
    assert admission["model_admission"] == "not_granted"
    assert "不等于" in admission["note"]


def test_数据集侧达标也不会让方法变成可用(tmp_path, monkeypatch):
    """即使证据文件写着数据集侧全部通过，注册表也必须继续拦下未标定/未验证的方法。"""
    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    (tmp_path / "rockfall_validation_summary.json").write_text(
        json.dumps({"hazard_type": "rockfall", "admission": {"admitted": True, "blocking": []}}, ensure_ascii=False),
        encoding="utf-8",
    )

    readiness = method_readiness("rockfall", available_indicators=["DEM", "slope_profile"])

    assert readiness["ready"] is False
    assert any("仅数据集层面" in reason for reason in readiness["reasons"])
    for method in readiness["methods"]:
        assert method["calibration_status"] == "not_calibrated"


# ============================================================
# 落石负样本接入（Brienz 多普勒雷达）
# ============================================================


def _brienz_files(tmp_path, daily_rows, spatial_rows=()):
    daily = tmp_path / "daily_rockfall.csv"
    daily.write_text("date;rockfall\n" + "\n".join(daily_rows) + "\n", encoding="utf-8")
    spatial = tmp_path / "spatial_rockfall_dataset.csv"
    spatial.write_text(
        "timestamp;cat;GIS_class;lat;lon\n" + "\n".join(spatial_rows) + "\n", encoding="utf-8"
    )
    return str(daily), str(spatial)


def test_零检出日成为候选且矛盾日被剔除(tmp_path):
    from aegis.agents.hazards.negative_ingest import build_brienz_negatives, parse_brienz_daily, parse_brienz_spatial

    daily_path, spatial_path = _brienz_files(
        tmp_path,
        [
            "2019-01-05 00:00:00+00:00;0",  # 零检出 → 候选
            "2019-01-06 00:00:00+00:00;3",  # 有事件 → 不是
            "2019-01-07 00:00:00+00:00;0",  # 逐日说 0，但空间表当天有事件 → 矛盾
        ],
        [
            # 空间表覆盖窗口从 2019-01-04 开始（这是一条非正常事件，不构成矛盾）
            "2019-01-04 09:00:00+00;False;0;46.676;9.593",
            "2019-01-07 10:00:00+00;True;1;46.676;9.593",
        ],
    )

    samples, conflicts = build_brienz_negatives(parse_brienz_daily(daily_path), parse_brienz_spatial(spatial_path))

    assert [s["time_start"][:10] for s in samples] == ["2019-01-05"]
    assert [c["date"] for c in conflicts] == ["2019-01-07"]
    sample = samples[0]
    assert sample["hazard_type"] == "rockfall"
    assert sample["spatial_extent"]["region_id"] == "Brienz-Brinzauls-radar"
    assert sample["cross_checked_with_spatial"] is True
    assert "未检出" in sample["semantics"]


def test_空间表覆盖不到的日子如实标注未交叉核对(tmp_path):
    from aegis.agents.hazards.negative_ingest import build_brienz_negatives, parse_brienz_daily, parse_brienz_spatial

    daily_path, spatial_path = _brienz_files(
        tmp_path,
        ["2018-01-05 00:00:00+00:00;0", "2020-01-05 00:00:00+00:00;0"],
        [
            "2019-12-30 10:00:00+00;False;0;46.676;9.593",
            "2020-01-07 10:00:00+00;True;1;46.676;9.593",
        ],
    )
    samples, _ = build_brienz_negatives(parse_brienz_daily(daily_path), parse_brienz_spatial(spatial_path))
    flags = {s["time_start"][:10]: s["cross_checked_with_spatial"] for s in samples}

    assert flags["2018-01-05"] is False  # 空间表从 2020 年才有
    assert flags["2020-01-05"] is True


def test_落石负样本落盘后重新校验(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path / "validation"))
    from aegis.agents.hazards.negative_ingest import ingest_brienz

    daily_path, spatial_path = _brienz_files(tmp_path, ["2019-01-05 00:00:00+00:00;0"])
    result = ingest_brienz(daily_path, spatial_path, save=True)

    assert result["admitted_count"] == 1
    loaded = ns.load_negative_samples("rockfall")
    assert loaded["admitted_count"] == 1
