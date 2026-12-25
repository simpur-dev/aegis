"""阶段 14 回归：DEM/降雨来源、物理参数、泥石流同框与模型路线状态。

覆盖：
  - DEM 来源登记：青藏高原如实登记"没有免费 ≤10 m DEM"；区域判断不夸大；
  - 降雨来源：四类数据口径不混用；ERA5 明确标为再分析且阈值不可迁移；
    ISD 解析结果标记为**未核验**（与 GSOD 对不上），不得当阈值标定用；
  - USGS 火后清单：UTM/Excel 换算与同框样本构建；
  - 物理参数：糙率是软件默认表 + NRCS 区间；强度参数只给区间；
  - 模型路线：三条路线状态如实，且**没有任何一条**声称场地级已验证结果。
"""

from __future__ import annotations

from aegis.agents.hazards import elevation_sources as es
from aegis.agents.hazards import model_routes as mr
from aegis.agents.hazards import physical_parameters as pp
from aegis.agents.hazards import rainfall_sources as rs
from aegis.agents.hazards import usgs_postfire as up

# ============================================================
# DEM
# ============================================================


def test_青藏高原如实登记没有免费10米DEM():
    tibet = [source for source in es.ELEVATION_SOURCES if source["source_id"] == "tibet_none"]
    assert tibet, "必须显式登记『不存在』，而不是留空"
    assert "不存在" in tibet[0]["machine_access"]

    best = es.best_available_for(29.86, 95.77)
    assert best["source_id"] == "copernicus_glo30"
    assert best["meets_10m_target"] is False
    assert "没有免费公开的 ≤10 m DEM" in best["reason"]


def test_瑞士场地能拿到2米DEM():
    best = es.best_available_for(46.80, 9.83)
    assert best["source_id"] == "swisstopo_swissalti3d"
    assert best["meets_10m_target"] is True


def test_每个DEM来源都写明分辨率与许可():
    for source in es.ELEVATION_SOURCES:
        assert "resolution_m" in source
        assert source["license"], source["source_id"]
        assert source["coverage"], source["source_id"]


# ============================================================
# 降雨
# ============================================================


def test_降雨来源四类口径不混用():
    kinds = {source["data_kind"] for source in rs.RAINFALL_SOURCES}
    assert kinds == set(rs.DATA_KINDS)
    era5 = next(source for source in rs.RAINFALL_SOURCES if source["source_id"] == "era5_open_meteo")
    assert era5["data_kind"] == "reanalysis"
    assert "不是站点实测" in era5["note"]


def test_ERA5偏差方向与阈值不可迁移写明():
    note = rs.ERA5_BIAS_NOTE
    assert "低估" in note["direction"]
    assert len(note["citations"]) >= 3
    assert "不得迁移" in note["rule"]


def test_ISD解析结果标记为未核验():
    parsed = rs._parse_aa1("01,0000,9,1")
    assert parsed is not None
    assert parsed["interpretation_verified"] is False
    assert parsed["raw"] == "01,0000,9,1"
    assert parsed["field_3"] == "9" and parsed["field_4"] == "1"
    # 未核验的解析不得被当成已验证数值
    assert rs.AA1_INTERPRETATION_VERIFIED is False
    assert "不得用这些数值做阈值标定" in rs.AA1_INTERPRETATION_NOTE


def test_站点取数失败时如实返回原因(monkeypatch):
    def boom(url, timeout):
        raise TimeoutError("read timed out")

    monkeypatch.setattr(rs, "_get_text", boom)
    from datetime import date

    result = rs.fetch_isd_precipitation("06784099999", date(2019, 1, 1), date(2019, 1, 2))
    assert result["record_count"] == 0
    assert result["unavailable_years"]
    assert result["interpretation_verified"] is False


def test_最近站点超出范围时返回None():
    stations = [
        {"station_id": "X", "latitude": 0.0, "longitude": 0.0, "name": "远", "country": "", "elevation_m": "", "begin": "", "end": ""}
    ]
    assert rs.nearest_isd_station(46.8, 9.83, stations=stations, max_km=50) is None


# ============================================================
# USGS 火后同框
# ============================================================


def test_UTM逆解落在合理范围():
    latitude, longitude = up.utm_to_wgs84(11, 368133.5165, 3823231.989)
    assert 34.0 < latitude < 35.0
    assert -119.0 < longitude < -118.0


def test_Excel序列值换算成日期():
    assert up.excel_serial_to_date(39469).isoformat() == "2008-01-22"


def test_火后同框样本正负成对且语义写明(monkeypatch):
    rows = [
        {
            "Fire_SegID": "seg1",
            "Response": "1",
            "UTM_Zone": "11",
            "UTM_X": "368133.5",
            "UTM_Y": "3823232.0",
            "StormDate": "39469",
            "ContributingArea_km2": "4.0",
            "GaugeDist_m": "1500",
            "StormAccum_mm": "50",
            "State": "CA",
            "Fire Name": "Test",
            "Database": "Training",
        },
        {
            "Fire_SegID": "seg2",
            "Response": "0",
            "UTM_Zone": "11",
            "UTM_X": "368500.0",
            "UTM_Y": "3823500.0",
            "StormDate": "39470",
            "ContributingArea_km2": "1.0",
            "GaugeDist_m": "20000",
            "StormAccum_mm": "30",
            "State": "CA",
            "Fire Name": "Test",
            "Database": "Test",
        },
    ]
    monkeypatch.setattr("aegis.agents.hazards.xlsx_reader.read_sheet", lambda path, sheet: rows)

    frame = up.build_usgs_postfire_same_frame("dummy.xlsx")

    assert len(frame["positives"]) == 1
    assert len(frame["negatives"]) == 1
    positive, negative = frame["positives"][0], frame["negatives"][0]
    assert positive["label"] == "event" and negative["label"] == "non_event"
    assert positive["sample_unit"] == negative["sample_unit"] == "storm_basin_segment"
    assert positive["observation_system"] == negative["observation_system"]
    assert "未发生泥石流" in negative["observation_basis"]
    assert "UTM" in negative["semantics"]
    # 雨量计距离决定协变量可信度：1.5 km → medium；20 km → low
    assert positive["quality"]["covariate_reliability"] == "medium"
    assert negative["quality"]["covariate_reliability"] == "low"


# ============================================================
# 物理参数
# ============================================================


def test_糙率表覆盖WorldCover全部类别且标明是默认表():
    expected = {
        "tree_cover",
        "shrubland",
        "grassland",
        "cropland",
        "built_up",
        "bare_or_sparse_vegetation",
        "snow_and_ice",
        "permanent_water_bodies",
        "herbaceous_wetland",
        "mangroves",
        "moss_and_lichen",
    }
    assert set(pp.ROUGHNESS_TABLE) == expected
    for name in expected:
        entry = pp.assign_roughness(name)
        assert entry["available"] is True
        assert entry["is_default_table"] is True
        assert entry["is_measured"] is False
        assert entry["calibration_required"] is True
        assert entry["source_url"].startswith("http")


def test_未知类别不编造糙率():
    result = pp.assign_roughness("not_a_class")
    assert result["available"] is False


def test_强度参数只有声明区间():
    for entry in pp.STRENGTH_PARAMETER_RANGES.values():
        assert entry["is_measured"] is False
        assert entry["declared_range"][0] < entry["declared_range"][1]


def test_土壤水力参数在缺ROSETTA时如实不可用():
    result = pp.soil_hydraulic_parameters()
    assert result["available"] is False
    assert "ROSETTA" in result["reason"]


# ============================================================
# 模型路线
# ============================================================


def test_三条路线状态如实且没有场地级已验证结果():
    routes = {route["route"]: route for route in mr.routes_status()}
    assert set(routes) == {"avalanche", "landslide", "lake_outburst"}
    assert routes["avalanche"]["status"] == "ran"
    assert routes["landslide"]["status"] == "not_run"
    assert routes["lake_outburst"]["status"] == "not_run"
    for route in routes.values():
        for run in route["runs"]:
            assert run["run_kind"] in mr.RESULT_KINDS
            assert run["run_kind"] != "validated_site_hazard"


def test_未运行路线必须写明阻塞原因():
    for route in mr.routes_status():
        if route["status"] == "not_run":
            assert route["blocked"], route["route"]


def test_运行结果文件不存在时不编造():
    assert mr.run_result("data/avaframe_runs/not_exists.json") is None
