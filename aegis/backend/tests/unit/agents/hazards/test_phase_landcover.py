"""ESA WorldCover 土地覆盖接入回归。

【红线】只验证"类别占比/可用性/来源"的读取与登记，不允许任何风险判断。
"""

from __future__ import annotations

import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from aegis.agents.hazards.data_agent.tools import landcover_probe as lp

LON0, LAT0 = 95.77, 29.86


class LocalReader:
    def __init__(self, url, timeout: float = 60.0) -> None:
        self.path = url  # 测试里把"URL"当作本地路径
        self.requests = 0
        self.bytes_fetched = 0

    def read_range(self, start: int, end: int) -> bytes:
        import pathlib

        self.requests += 1
        with pathlib.Path(self.path).open("rb") as handle:
            handle.seek(start)
            data = handle.read(end - start + 1)
        self.bytes_fetched += len(data)
        return data


def _point():
    return {"latitude": LAT0, "longitude": LON0, "matched_name": "测试点"}


def _write_worldcover(path, values: np.ndarray) -> None:
    height, width = values.shape
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(LON0 - 0.01, LAT0 + 0.01, 1 / 12000, 1 / 12000),
        tiled=True,
        blockxsize=256,
        blockysize=256,
        compress="deflate",
    ) as dataset:
        dataset.write(values, 1)


@pytest.fixture
def worldcover_file(tmp_path):
    values = np.full((400, 400), 60, dtype=np.uint8)  # bare/sparse
    values[:200, :] = 10  # tree cover
    values[200:, :100] = 80  # permanent water
    values[300:, 100:] = 0  # nodata
    path = tmp_path / "ESA_WorldCover_10m_2021_v200_N27E093_Map.tif"
    _write_worldcover(path, values)
    return path


def test_瓦片命名按左下角取整到3度():
    assert lp.tile_name(29.86, 95.77) == "N27E093"
    assert lp.tile_name(-1.0, -61.0) == "S03W063"


def test_类别占比与诚实标注(worldcover_file, monkeypatch):
    monkeypatch.setenv("AEGIS_LANDCOVER_ENABLED", "1")
    result = lp.probe_land_cover(
        "测试区域",
        radius_km=0.5,
        reader_factory=lambda url, timeout=60.0: LocalReader(worldcover_file, timeout),
        point_resolver=lambda region: _point(),
    )

    assert result["available"] is True, result.get("reason")
    block = result["land_cover"]
    assert block["data_kind"] == "satellite_land_cover_product"
    assert block["is_station_observation"] is False
    assert block["product_year"] == 2021
    assert block["crs_epsg"] == 4326
    assert block["license"] == "CC BY 4.0"
    assert block["valid_pixel_ratio"] > 0
    # 只统计真实出现的类别
    assert set(block["class_fractions"]) <= set(lp.CLASSES.values())
    assert block["class_fractions"].get("tree_cover", 0) > 0


def test_nodata不计入有效像元(worldcover_file, monkeypatch):
    monkeypatch.setenv("AEGIS_LANDCOVER_ENABLED", "1")
    result = lp.probe_land_cover(
        "测试区域",
        radius_km=0.5,
        reader_factory=lambda url, timeout=60.0: LocalReader(worldcover_file, timeout),
        point_resolver=lambda region: _point(),
    )
    block = result["land_cover"]

    assert 0.0 < block["valid_pixel_ratio"] <= 1.0


def test_未启用时不取数(monkeypatch):
    monkeypatch.setenv("AEGIS_LANDCOVER_ENABLED", "0")

    def boom(*args, **kwargs):
        raise AssertionError("未启用时不得取数")

    result = lp.probe_land_cover("测试区域", reader_factory=boom, point_resolver=boom)

    assert result["available"] is False
    assert "未启用" in result["reason"]


def test_读取失败如实不可用(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_LANDCOVER_ENABLED", "1")
    result = lp.probe_land_cover(
        "测试区域",
        reader_factory=lambda url, timeout=60.0: LocalReader(tmp_path / "missing.tif", timeout),
        point_resolver=lambda region: _point(),
    )

    assert result["available"] is False
    assert "失败" in result["reason"]


def test_不产出风险判断(worldcover_file, monkeypatch):
    monkeypatch.setenv("AEGIS_LANDCOVER_ENABLED", "1")
    result = lp.probe_land_cover(
        "测试区域",
        radius_km=0.5,
        reader_factory=lambda url, timeout=60.0: LocalReader(worldcover_file, timeout),
        point_resolver=lambda region: _point(),
    )
    payload = json.dumps({k: v for k, v in result.items() if k != "land_cover"}, ensure_ascii=False) + json.dumps(
        {k: v for k, v in result["land_cover"].items() if k != "limitations"}, ensure_ascii=False
    )

    for forbidden in ("risk_level", "危险", "高风险", "易发", "泥石流风险", "滑坡风险"):
        assert forbidden not in payload, f"输出不得包含风险判断：{forbidden}"
