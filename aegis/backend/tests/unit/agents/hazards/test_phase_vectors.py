"""河网与冰川矢量接入回归（阶段：矢量接入）。

【红线】本模块只验证"数据可用性/覆盖/数量/质量"的读取与登记，
**不验证也不允许任何基于河网或冰川的风险判断**。
"""

from __future__ import annotations

import json

import pytest
import shapefile

from aegis.agents.hazards.data_agent.tools import vector_probe as vp
from aegis.agents.hazards.data_agent.tools.spatial_data_registry import spatial_data_registry

LON0, LAT0 = 95.77, 29.86  # 测试点（波密附近）


def _write_rivers(path, features) -> None:
    """用 pyshp 写一个最小河网 shapefile（POLYLINE + LENGTH_KM 字段）。"""
    writer = shapefile.Writer(str(path), shapeType=shapefile.POLYLINE)
    writer.field("HYRIV_ID", "N")
    writer.field("LENGTH_KM", "F", size=10, decimal=3)
    for index, (line, length_km) in enumerate(features, start=1):
        writer.line([line])
        writer.record(index, length_km)
    writer.close()
    path.with_suffix(".prj").write_text(
        'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]]]',
        encoding="utf-8",
    )


def _point():
    return {"latitude": LAT0, "longitude": LON0, "matched_name": "测试点"}


def test_窗口检索只统计窗口内要素(tmp_path, monkeypatch):
    shp = tmp_path / "rivers.shp"
    _write_rivers(
        shp,
        [
            ([(LON0, LAT0), (LON0 + 0.01, LAT0 + 0.01)], 1.5),  # 窗口内
            ([(LON0 + 0.02, LAT0), (LON0 + 0.03, LAT0)], 2.5),  # 窗口内
            ([(120.0, 40.0), (120.1, 40.1)], 9.9),  # 窗口外
        ],
    )
    monkeypatch.setenv("AEGIS_VECTOR_ENABLED", "1")
    monkeypatch.setenv("AEGIS_HYDRO_RIVERS_SHP", str(shp))
    monkeypatch.setenv("AEGIS_RGI_SHP", str(tmp_path / "missing.shp"))
    monkeypatch.setenv("AEGIS_VECTOR_DATA_DIR", str(tmp_path / "vectors"))

    result = vp.probe_vectors("测试区域", radius_km=5.0, point_resolver=lambda region: _point())
    rivers = result["sources"]["hydrorivers"]

    assert rivers["available"] is True, rivers.get("reason")
    assert rivers["feature_count_total"] == 3
    assert rivers["feature_count_in_window"] == 2, "窗口外要素不得计入"
    assert rivers["crs"] == "EPSG:4326"
    assert rivers["validation"]["invalid_geometry_count"] == 0
    file_info = rivers["files"][0]
    assert file_info["shape_type"].upper().startswith("POLYLINE")
    # 数据自带属性合计（不是我们的判断）
    assert file_info["attributes"]["length_km_total"] == pytest.approx(4.0, abs=0.01)
    assert rivers["coverage"]["query_bbox"] is not None


def test_数据缺失如实不可用(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_VECTOR_ENABLED", "1")
    monkeypatch.setenv("AEGIS_HYDRO_RIVERS_SHP", str(tmp_path / "nope.shp"))
    monkeypatch.setenv("AEGIS_RGI_SHP", str(tmp_path / "nope2.shp"))
    monkeypatch.setenv("AEGIS_VECTOR_DATA_DIR", str(tmp_path / "vectors"))

    result = vp.probe_vectors("测试区域", point_resolver=lambda region: _point())

    assert result["available"] is False
    for source in result["sources"].values():
        assert source["available"] is False
        assert source["reason"], "不可用必须写明原因"
        assert source["feature_count_total"] is None


def test_未启用时不取数(monkeypatch):
    monkeypatch.setenv("AEGIS_VECTOR_ENABLED", "0")

    def boom(*args, **kwargs):
        raise AssertionError("未启用时不得取数")

    result = vp.probe_vectors("测试区域", point_resolver=boom)

    assert result["available"] is False
    assert "未启用" in result["reason"]


def test_不产出任何风险结论(tmp_path, monkeypatch):
    """输出里只允许"数据信息"，不得出现风险判断字段或措辞。"""
    shp = tmp_path / "rivers.shp"
    _write_rivers(shp, [([(LON0, LAT0), (LON0 + 0.01, LAT0)], 1.0)])
    monkeypatch.setenv("AEGIS_VECTOR_ENABLED", "1")
    monkeypatch.setenv("AEGIS_HYDRO_RIVERS_SHP", str(shp))
    monkeypatch.setenv("AEGIS_RGI_SHP", str(tmp_path / "missing.shp"))
    monkeypatch.setenv("AEGIS_VECTOR_DATA_DIR", str(tmp_path / "vectors"))

    result = vp.probe_vectors("测试区域", radius_km=5.0, point_resolver=lambda region: _point())

    # 免责声明本身会提到"不据此判断…风险"，所以扫描数据部分时要把它排除
    assert "不据此判断" in result["semantics_note"]
    data_part = {key: value for key, value in result.items() if key != "semantics_note"}
    payload = json.dumps(data_part, ensure_ascii=False)
    for forbidden in ("risk_level", "危险等级", "高风险", "泥石流风险", "溃决风险", "威胁"):
        assert forbidden not in payload, f"输出不得包含风险判断：{forbidden}"


def test_注册表并入矢量状态(tmp_path, monkeypatch):
    cache_dir = tmp_path / "vectors"
    cache_dir.mkdir(parents=True)
    status = {
        "name": "vectors",
        "available": True,
        "checked_at": "2026-12-21T00:00:00+00:00",
        "sources": {
            "hydrorivers": {
                "available": True,
                "read_status": "ok",
                "feature_count_total": 10,
                "feature_count_in_window": 2,
                "coverage": {"dataset_bbox": [57.6, 1.3, 150.5, 55.9]},
                "validation": {"invalid_geometry_count": 0},
                "files": [{"file": "rivers.shp"}],
            },
            "rgi": {"available": False, "reason": "本地没有数据文件"},
        },
    }
    (cache_dir / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("AEGIS_VECTOR_DATA_DIR", str(cache_dir))

    entries = {item["name"]: item for item in spatial_data_registry() if item.get("kind") == "vector"}
    rivers = next(item for name, item in entries.items() if "HydroRIVERS" in name)
    glaciers = next(item for name, item in entries.items() if "Randolph" in name)

    assert rivers["status"] == "verified_available"
    assert rivers["feature_count_total"] == 10
    assert rivers["crs"] == "EPSG:4326"
    assert rivers["version"] and rivers["url"] and rivers["license"]
    assert rivers["checked_at"] == "2026-12-21T00:00:00+00:00"
    assert glaciers["status"] == "not_ingested"
    assert "没有数据文件" in glaciers["note"]
