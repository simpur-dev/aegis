"""阶段 12 回归：定量模型标定与验证数据集建设。

覆盖：
  - 只构建**真实事件**样本、**不构造负样本**（"没有记录"≠确认未发生）；
  - 时间/空间独立划分与防泄漏（测试集与训练集不共享 1° 空间格网）；
  - 环境数据匹配如实标注（ERA5 再分析≠气象站实测；SRTM 是 2000 年静态高程）；
  - 匹配失败/超出数据年份时如实记录，不补数、不静默丢弃；
  - 空间匹配误差按目录自带口径记录；
  - 准入标准预先声明，当前五类灾害**均不通过**，且原因具体；
  - 注册表读到验证证据后仍不改变方法的标定/验证状态（不得凭数据集自动准入）。
"""

from __future__ import annotations

import json

import pytest

from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness
from aegis.agents.hazards.validation_dataset import (
    ADMISSION_CRITERIA,
    build_event_samples,
    build_validation_dataset,
    enrich_rainfall,
    enrich_terrain,
    evaluate_admission,
    load_validation_evidence,
    save_dataset,
    split_samples,
)

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def _event(event_id, time, lat, lon, **extra):
    base = {
        "event_id": event_id,
        "time": time,
        "latitude": lat,
        "longitude": lon,
        "region": "某地",
        "trigger": "rain",
        "size": "medium",
        "fatality_count": 0.0,
        "source_name": "测试来源",
        "source_link": "https://example.invalid/case",
    }
    base.update(extra)
    return base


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


@pytest.fixture
def patched_catalog(monkeypatch):
    """把目录读取换成可控夹具（单测不依赖本机是否装了真实目录文件）。"""
    from aegis.agents.hazards.data_agent.tools import real_data_source

    def install(events, detail="FAKE_CATALOG"):
        monkeypatch.setattr(real_data_source, "load_real_events", _fake_loader(events, detail))
        return events

    return install


@pytest.fixture
def no_negative_sources(tmp_path, monkeypatch):
    """阶段 13 起注册表里已有核验过的来源、且雪崩已接入真实负样本。

    下面两条断言针对的是**"没有任何负样本来源"**这一前提，这里把它隔离出来，
    免得注册表/落盘负样本的存在改变了原断言的语境。
    """
    from aegis.agents.hazards import negative_samples

    monkeypatch.setattr(negative_samples, "NEGATIVE_SOURCES", ())
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))


# ============================================================
# 样本构建：只有事件，没有负样本
# ============================================================


def test_只构建事件样本且不构造负样本(patched_catalog, no_negative_sources):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5),
            _event("2", "2012-07-02T00:00:00", 30.5, 96.5),
        ]
    )
    dataset = build_event_samples("landslide", scope="china")

    assert [s["label"] for s in dataset["samples"]] == ["event", "event"]
    assert dataset["summary"]["negatives_available"] is False
    assert "不等于" in dataset["summary"]["negatives_reason"]
    # 样本 id 不重复（不靠复制事件凑数量）
    assert len({s["sample_id"] for s in dataset["samples"]}) == len(dataset["samples"])


def test_缺时间或坐标的样本如实标出且不进可用集(patched_catalog):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5),
            _event("2", None, 30.5, 96.5),
            _event("3", "2011-01-01T00:00:00", None, None),
        ]
    )
    dataset = build_event_samples("landslide")

    assert dataset["summary"]["event_samples"] == 3
    assert dataset["summary"]["usable_samples"] == 1
    assert dataset["summary"]["missing_time"] == 1
    assert dataset["summary"]["missing_coords"] == 1


def test_空间匹配误差按目录口径记录(patched_catalog):
    patched_catalog(
        [
            _event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="exact"),
            _event("2", "2010-06-02T00:00:00", 29.6, 95.6, location_accuracy="25km"),
            _event("3", "2010-06-03T00:00:00", 29.7, 95.7, location_accuracy="unknown", gazeteer_distance=3.0),
            _event("4", "2010-06-04T00:00:00", 29.8, 95.8),
        ]
    )
    dataset = build_event_samples("landslide")
    quality = [s["quality"] for s in dataset["samples"]]

    assert quality[0]["spatial_accuracy_km"] == 0.0
    assert quality[1]["spatial_accuracy_km"] == 25.0
    assert quality[1]["point_matchable"] is False
    # 定位精度未知时退到地名库距离；两者都没有则不可判定（不猜精度）
    assert quality[2]["point_match_error_km"] == 3.0
    assert quality[2]["point_matchable"] is True
    assert quality[3]["point_match_error_km"] is None
    assert quality[3]["point_matchable"] is False
    assert dataset["summary"]["point_match_unknown_samples"] == 1


# ============================================================
# 划分与防泄漏
# ============================================================


def _leak_free(dataset: dict) -> bool:
    by_id = {s["sample_id"]: s for s in dataset["samples"]}
    split = dataset["split"]
    test_cells = {by_id[i]["spatial_cell"] for i in split["test"]}
    train_cells = {by_id[i]["spatial_cell"] for i in split["train"] + split["validation"]}
    return not (test_cells & train_cells)


def test_时间划分后测试集与训练集不共享空间格网(patched_catalog):
    # 同一个 1° 格网里放多个不同年份的事件：时间切分后必须被清洗掉
    events = [_event(f"a{i}", f"20{10 + i:02d}-06-01T00:00:00", 29.5, 95.5) for i in range(6)]
    events += [_event(f"b{i}", f"20{10 + i:02d}-06-01T00:00:00", 31.5, 97.5) for i in range(6)]
    patched_catalog(events)

    dataset = build_validation_dataset("landslide", scope="china")
    split = dataset["split"]

    assert split["strategy"] == "time_ordered_split_with_spatial_purge"
    assert split["leaked_spatial_cells"] == 0
    assert _leak_free(dataset)
    assert split["purged_count"] > 0, "同格网跨时间复发时必须清洗，否则空间泄漏"
    # 清洗只删样本，不改标签、不复制样本
    assert len(split["train"]) + len(split["validation"]) + len(split["test"]) + split["purged_count"] == len(
        [s for s in dataset["samples"] if s["quality"]["has_time"] and s["quality"]["has_coords"]]
    )


def test_空间整组划分不丢样本且无泄漏(patched_catalog):
    events = []
    for index in range(12):
        events.append(_event(f"s{index}", f"20{10 + index % 5:02d}-06-01T00:00:00", 29.0 + index * 1.5, 95.0))
    patched_catalog(events)

    dataset = build_validation_dataset("landslide", split_strategy="spatial")
    split = dataset["split"]

    assert split["strategy"] == "spatial_group_split"
    assert split["purged_count"] == 0
    assert split["leaked_spatial_cells"] == 0
    assert _leak_free(dataset)
    assert len(split["train"]) + len(split["validation"]) + len(split["test"]) == len(dataset["samples"])


# ============================================================
# 环境数据匹配
# ============================================================


def test_降雨匹配标注为再分析而非实测(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5, location_accuracy="5km")])
    monkeypatch.setattr(
        "aegis.agents.hazards.validation_dataset._fetch_archive_precipitation",
        lambda *args, **kwargs: {"hourly": {"precipitation": [1.0] * 96}},
    )
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=5)

    sample = dataset["samples"][0]
    assert sample["match"]["rainfall"] == "matched"
    assert sample["covariates"]["rainfall_data_kind"] == "era5_reanalysis"
    assert sample["covariates"]["rainfall_is_station_observation"] is False
    assert sample["covariates"]["rainfall_sum_24h_mm"] == 24.0
    # 事件时刻未知 → 窗口只能对齐到事件日，必须写明这个错位
    assert "±1 天" in sample["covariates"]["rainfall_alignment"]


def test_早于ERA5起始年的事件不请求且如实标注(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "1880-06-01T00:00:00", 29.5, 95.5)])

    def boom(*args, **kwargs):
        raise AssertionError("ERA5 起始年之前的事件不得发起请求")

    monkeypatch.setattr("aegis.agents.hazards.validation_dataset._fetch_archive_precipitation", boom)
    dataset = build_event_samples("lake_outburst")
    enrich_rainfall(dataset, max_samples=5)

    assert dataset["samples"][0]["match"]["rainfall"].startswith("unmatched_before_era5_start")
    assert dataset["samples"][0]["covariates"] == {}
    assert dataset["summary"]["rainfall_attempted"] == 0


def test_降雨取数失败如实记录不补数(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])

    def boom(*args, **kwargs):
        raise TimeoutError("upstream timeout")

    monkeypatch.setattr("aegis.agents.hazards.validation_dataset._fetch_archive_precipitation", boom)
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=5)

    assert dataset["samples"][0]["match"]["rainfall"] == "unmatched_error:TimeoutError"
    assert dataset["samples"][0]["covariates"] == {}
    assert dataset["summary"]["rainfall_matched"] == 0


def test_地形匹配失败如实记录(patched_catalog, monkeypatch):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    from aegis.agents.hazards.data_agent.tools import terrain_dem

    def boom(*args, **kwargs):
        raise terrain_dem.DemError("瓦片不可用")

    monkeypatch.setattr(terrain_dem, "fetch_dem", boom)
    dataset = build_event_samples("landslide")
    enrich_terrain(dataset, max_samples=5)

    assert dataset["samples"][0]["match"]["terrain"] == "unmatched_error:DemError"
    assert dataset["samples"][0]["covariates"] == {}


def test_超出匹配上限的样本标注为跳过而不是丢弃(patched_catalog, monkeypatch):
    patched_catalog([_event(str(i), "2010-06-01T00:00:00", 29.5, 95.5) for i in range(3)])
    monkeypatch.setattr(
        "aegis.agents.hazards.validation_dataset._fetch_archive_precipitation",
        lambda *args, **kwargs: {"hourly": {"precipitation": [0.0] * 96}},
    )
    dataset = build_event_samples("landslide")
    enrich_rainfall(dataset, max_samples=1)

    statuses = [s["match"]["rainfall"] for s in dataset["samples"]]
    assert statuses.count("matched") == 1
    assert statuses.count("skipped_cap") == 2
    assert len(dataset["samples"]) == 3


# ============================================================
# 准入评估
# ============================================================


def test_准入标准预先声明且含负样本要求():
    assert ADMISSION_CRITERIA["require_negatives"] is True
    assert ADMISSION_CRITERIA["max_leaked_spatial_cells"] == 0
    assert ADMISSION_CRITERIA["min_event_samples"] > 0
    assert ADMISSION_CRITERIA["min_point_matchable_ratio"] > 0


def test_缺负样本时不得准入(patched_catalog, no_negative_sources):
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(400)])
    dataset = build_validation_dataset("landslide")

    admission = dataset["admission"]
    assert admission["admitted"] is False
    assert "require_negatives" in admission["blocking"]
    assert any("不等于" in item["detail"] for item in admission["checks"] if item["check"] == "require_negatives")


def test_样本量不足时明确说明(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = evaluate_admission(build_validation_dataset("rockfall"))

    assert admission["admitted"] is False
    assert "min_event_samples" in admission["blocking"]
    assert "min_test_samples" in admission["blocking"]


def test_未发起环境匹配时不得算作已匹配(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = evaluate_admission(build_validation_dataset("landslide"))

    assert "min_covariate_match_ratio" in admission["blocking"]
    detail = next(item["detail"] for item in admission["checks"] if item["check"] == "min_covariate_match_ratio")
    assert "尚未发起任何匹配" in detail


def test_指标类标准如实列为未评估而不是通过(patched_catalog):
    patched_catalog([_event("1", "2010-06-01T00:00:00", 29.5, 95.5)])
    admission = evaluate_admission(build_validation_dataset("landslide"))

    metrics = [item["metric"] for item in admission["not_evaluated"]]
    assert "event_hit_rate_min" in metrics
    # 指标类条目的理由必须说明"本阶段不计算任何指标"；其他未评估项（阶段 13 新增的采样框检查）
    # 各自写明为什么无法评估，但同样**不得**混进 checks 冒充通过
    hit_rate = next(item for item in admission["not_evaluated"] if item["metric"] == "event_hit_rate_min")
    assert "不计算任何指标" in hit_rate["reason"]
    assert all(item["reason"].strip() for item in admission["not_evaluated"])
    # 未评估的指标不得混进 checks 冒充通过
    assert all(item["check"] != "event_hit_rate_min" for item in admission["checks"])


# ============================================================
# 证据落盘与注册表联动
# ============================================================


def test_证据落盘后注册表仍不放行(tmp_path, patched_catalog, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    patched_catalog([_event(str(i), f"20{10 + i % 8:02d}-06-01T00:00:00", 29.0 + i, 95.0) for i in range(400)])
    dataset = build_validation_dataset("landslide")
    save_dataset(dataset)

    evidence = load_validation_evidence("landslide")
    assert evidence is not None
    assert evidence["admission"]["admitted"] is False
    # 摘要文件不带逐条样本（在线读取不能拖大文件）
    assert "samples" not in evidence

    readiness = method_readiness("landslide", available_indicators=["DEM", "rainfall_time_series"])
    assert readiness["ready"] is False
    assert readiness["validation_evidence"] is not None
    assert any("验证数据集未达预先声明的准入标准" in reason for reason in readiness["reasons"])
    # 数据集再大也不得把方法的标定/验证状态改掉
    for method in readiness["methods"]:
        assert method["calibration_status"] == "not_calibrated"
        assert method["validation_status"] == "not_validated_in_project"


def test_没有落盘证据时如实说明(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    readiness = method_readiness("debris_flow", available_indicators=["DEM"])

    assert readiness["validation_evidence"] is None
    assert any("尚未落盘任何验证证据" in reason for reason in readiness["reasons"])
    assert readiness["ready"] is False


def test_摘要文件损坏时不抛异常(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "landslide_validation_summary.json").write_text("{not json", encoding="utf-8")

    assert load_validation_evidence("landslide") is None
    assert method_readiness("landslide")["ready"] is False


# ============================================================
# 报告证据摘要：土地覆盖与矢量只展示真实数据与质量
# ============================================================


def test_证据摘要带出土地覆盖与矢量并保留质量口径():
    from aegis.agents.hazards.manager_agent.nodes.finalize_node import _evidence_summary

    vectors = {
        "available": True,
        "checked_at": "2026-12-21T00:00:00+00:00",
        "query": {
            "region": "波密",
            "radius_km": 10.0,
            "point": {"matched_name": "波密县", "latitude": 29.86, "longitude": 95.77, "point_kind": "administrative_center"},
        },
        "sources": {
            "hydrorivers": {
                "name": "HydroRIVERS v1.0",
                "version": "v1.0",
                "license": "HydroSHEDS 许可协议",
                "crs": "EPSG:4326",
                "available": True,
                "feature_count_total": 1428959,
                "feature_count_in_window": 55,
                "read_status": "ok",
                "coverage": {"radius_km": 10.0, "query_bbox": [95.6, 29.7, 95.9, 30.0]},
                "validation": {"invalid_geometry_count": 0, "window_truncated": False},
                # 大体积字段不应整包进报告
                "files": [{"file": "x.shp", "crs_prj": "GEOGCS[...]"}],
                "expected_files": ["x.shp"],
            }
        },
        "semantics_note": "本模块只提供数据可用性与覆盖范围，不构成任何灾害结论。",
    }
    land_cover = {
        "provider": "ESA WorldCover 2021 v200",
        "product_year": 2021,
        "class_fractions": {"tree_cover": 0.5},
        "limitations": ["2021 年产品，不代表当前地表覆盖"],
    }

    summary = _evidence_summary(
        {
            "data_result": {"environment": {"land_cover": land_cover, "vectors": vectors}},
            "risk_result": {},
        }
    )

    assert summary["land_cover"]["product_year"] == 2021
    assert summary["land_cover"]["class_fractions"] == {"tree_cover": 0.5}

    source = summary["vectors"]["sources"]["hydrorivers"]
    assert source["feature_count_in_window"] == 55
    assert source["read_status"] == "ok"
    assert source["license"] == "HydroSHEDS 许可协议"
    assert "files" not in source and "expected_files" not in source
    assert summary["vectors"]["semantics_note"]


def test_没有土地覆盖与矢量时如实为空():
    from aegis.agents.hazards.manager_agent.nodes.finalize_node import _evidence_summary

    summary = _evidence_summary({"data_result": {"environment": {}}, "risk_result": {}})

    assert summary["land_cover"] == {}
    assert summary["vectors"] == {}


# ============================================================
# 真实目录冒烟（有目录才跑，不联网）
# ============================================================


@pytest.mark.parametrize("hazard", HAZARDS)
def test_真实目录可构建且一律不准入(hazard):
    from aegis.agents.hazards.data_agent.tools.real_data_source import EXTRACT_ROOT

    if not EXTRACT_ROOT.is_dir():
        pytest.skip("本机未安装历史事件目录")

    dataset = build_validation_dataset(hazard, scope="global")
    admission = dataset["admission"]

    # 五类灾害一律不准入——这条不随负样本进展而放松
    assert admission["admitted"] is False
    assert dataset["split"]["leaked_spatial_cells"] == 0
    # 可追溯：每条样本都要有来源名
    assert all(sample["source_name"] for sample in dataset["samples"])
    # 没有负样本的灾种必须卡在 require_negatives 上；
    # 已接入真实负样本的灾种（阶段 13 起雪崩有）不得再被算作"缺负样本"，
    # 但仍然因为其他条件未满足而不准入。
    if dataset["summary"]["negatives_available"]:
        assert "require_negatives" not in admission["blocking"]
        assert dataset["summary"]["admitted_negative_samples"] > 0
        assert admission["blocking"], "有负样本也必须仍有其他未满足条件"
    else:
        assert "require_negatives" in admission["blocking"]


def test_真实目录落盘证据可读(tmp_path, monkeypatch):
    from aegis.agents.hazards.data_agent.tools.real_data_source import EXTRACT_ROOT

    if not EXTRACT_ROOT.is_dir():
        pytest.skip("本机未安装历史事件目录")
    monkeypatch.setenv("AEGIS_VALIDATION_DATA_DIR", str(tmp_path))

    dataset = build_validation_dataset("rockfall", scope="global")
    path = save_dataset(dataset)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["hazard_type"] == "rockfall"
    assert payload["admission"]["admitted"] is False
    assert payload["summary"]["event_samples"] > 0
