"""阶段 14 回归：物理参数接入与 COG 读取器的 BigTIFF 支持。

覆盖：
  - 糙率在**没有核验过的数值表**时如实不可用（不拿文献默认值冒充）；
  - 土壤水力参数如实不可用并写明缺什么；
  - 强度参数只给**声明区间**且标明不是实测；
  - 容重读取：成功时带来源/许可/尺度/不确定性，并如实标注单位元数据冲突；
    失败时给出具体原因，不补数；
  - COG 读取器支持 BigTIFF 的 64 位字段类型（阶段 14 接土壤参数时补的）。
"""

from __future__ import annotations

import numpy as np
import pytest

from aegis.agents.hazards import physical_parameters as pp
from aegis.agents.hazards.data_agent.tools import satellite_cog as cog


def test_糙率表是软件默认值并带敏感性区间():
    result = pp.assign_roughness("tree_cover")

    assert result["available"] is True
    assert result["is_default_table"] is True
    assert result["is_measured"] is False
    assert result["calibration_required"] is True
    assert result["nrcs_range"][0] < result["manning_n"] <= result["nrcs_range"][1] + 0.1
    assert "敏感性" in result["uncertainty"] or "区间" in result["uncertainty"]


def test_未知类别不编造糙率():
    result = pp.assign_roughness("不存在的类别")

    assert result["available"] is False
    assert result["sources"], "必须把候选来源列出来，说明为什么没接"


def test_每个糙率来源都写明状态与原因():
    for source in pp.ROUGHNESS_SOURCES:
        assert source["status"] in ("ingested", "ingested_as_ranges", "not_ingested")
        assert source["reason"].strip()
        assert source["url"].startswith("http")


def test_土壤水力参数在缺ROSETTA时如实不可用(monkeypatch):
    """ROSETTA 缺席时必须如实返回不可用，而不是拿默认值凑数。"""
    import sys

    monkeypatch.setitem(sys.modules, "rosetta", None)  # 让 `from rosetta import rosetta` 抛 ImportError
    monkeypatch.setattr(pp, "fetch_soil_texture", lambda *a, **kw: {"available": False, "reason": "质地缺测"})
    monkeypatch.setattr(pp, "fetch_bulk_density", lambda *a, **kw: {"available": True, "value_scaled": 1.09})
    status = pp.soil_hydraulic_parameters(29.86, 95.77)

    assert status["available"] is False
    assert "ROSETTA" in status["reason"]
    # 输入侧（质地/容重）仍然如实给出，缺的是换算环节
    assert status["inputs"]["texture"]["reason"] == "质地缺测"
    assert status["inputs"]["bulk_density"]["value_scaled"] == 1.09


def test_强度参数只给区间并标明非实测():
    for key, entry in pp.STRENGTH_PARAMETER_RANGES.items():
        assert entry["is_measured"] is False, key
        assert entry["declared_range"][0] < entry["declared_range"][1], key
        assert entry["unit"], key
        assert entry["source_url"].startswith("http"), key
        assert any(word in entry["note"] for word in ("不得", "敏感", "区间")), key


def test_容重读取失败时如实返回原因(monkeypatch):
    def boom(url, timeout):
        raise TimeoutError("read timed out")

    monkeypatch.setattr(pp, "_get_json", boom)
    result = pp.fetch_bulk_density(29.86, 95.77)

    assert result["available"] is False
    assert "TimeoutError" in result["reason"]


def test_容重读取成功时带齐来源与单位冲突标注(monkeypatch):
    feature = {
        "properties": {"license": "CC-BY-4.0", "start_datetime": "2020-01-01T00:00:00Z", "end_datetime": "2022-12-31T00:00:00Z"},
        "assets": {
            "soildbpc_bdcore_m_30m_bg0..30cm": {
                "href": "https://example.invalid/bd.tif",
                "bands": [{"nodata": 32767.0, "raster:scale": 0.01, "raster:offset": 0.0}],
                "cube:variables": {"data": {"unit": "kg/m3"}},
                "expression": "data * 0.01",
            }
        },
    }
    monkeypatch.setattr(pp, "_get_json", lambda url, timeout: {"features": [feature]})

    class _Reader:
        def __init__(self, url, timeout=60, user_agent=""):
            self.fetched = 1.0
            self.cache_hits = 0
            self.requests = 1
            self.bytes_fetched = 128

        def commit(self):
            pass

    class _Header:
        width = 100
        height = 100

        def pixel_of(self, lon, lat):
            return 10, 10

    monkeypatch.setattr(pp, "SoilRangeReader", _Reader)
    monkeypatch.setattr(pp, "open_header", lambda reader, **kw: _Header())
    monkeypatch.setattr(pp, "read_window", lambda *args, **kwargs: np.array([[109]]))

    result = pp.fetch_bulk_density(29.86, 95.77)

    assert result["available"] is True
    assert result["value_raw"] == 109
    assert result["value_scaled"] == 1.09
    assert result["declared_unit"] == "kg/m3"
    assert result["unit_conflict"] is True
    assert "自相矛盾" in result["unit_note"]
    assert result["is_measured"] is False
    assert result["source"]["license"] == "CC-BY-4.0"
    assert result["spatial_scale"].startswith("30m")


def test_容重遇到nodata时不补数(monkeypatch):
    feature = {
        "properties": {},
        "assets": {
            "soildbpc_bdcore_m_30m_bg0..30cm": {
                "href": "https://example.invalid/bd.tif",
                "bands": [{"nodata": 32767.0, "raster:scale": 0.01, "raster:offset": 0.0}],
                "cube:variables": {"data": {"unit": "kg/m3"}},
            }
        },
    }
    monkeypatch.setattr(pp, "_get_json", lambda url, timeout: {"features": [feature]})

    class _Reader:
        def __init__(self, url, timeout=60, user_agent=""):
            self.fetched = 1.0
            self.cache_hits = 0
            self.requests = 1
            self.bytes_fetched = 128

        def commit(self):
            pass

    class _Header:
        width = 100
        height = 100

        def pixel_of(self, lon, lat):
            return 10, 10

    monkeypatch.setattr(pp, "SoilRangeReader", _Reader)
    monkeypatch.setattr(pp, "open_header", lambda reader, **kw: _Header())
    monkeypatch.setattr(pp, "read_window", lambda *args, **kwargs: np.array([[32767]]))

    result = pp.fetch_bulk_density(29.86, 95.77)

    assert result["available"] is False
    assert "nodata" in result["reason"]


def test_COG读取器支持BigTIFF的64位字段类型():
    for type_code in (16, 17, 18):
        assert type_code in cog._TYPE_SIZES
        assert type_code in cog._TYPE_FMT


def test_经典TIFF头仍然解析正常():
    # 回归护栏：BigTIFF 支持不能破坏原有 TIFF 路径
    import struct

    header = b"II" + struct.pack("<HI", 42, 8)
    # 一个最小 IFD：1 个条目（ImageWidth=1），随后是 next-IFD 偏移
    entry = struct.pack("<HHII", 256, 4, 1, 1)
    ifd = struct.pack("<H", 1) + entry + struct.pack("<I", 0)
    with pytest.raises(cog.CogError):
        # 缺少瓦片标签，必须报"缺少尺寸/瓦片标签"而不是解析崩溃
        cog.parse_header(header + ifd)
