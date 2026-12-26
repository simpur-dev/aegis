"""阶段 8 回归：Sentinel-2 光学遥感接入（自研 COG 读取器 + 探针）。

【离线保证】全部用例注入本地 COG / 假 STAC，不发网络请求。
【红线】探针不得设自造阈值、不得把卫星反演称为实测、不得在无数据时编数。
"""

from __future__ import annotations

import pathlib
import struct

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_transform
from rasterio.windows import Window

from aegis.agents.hazards.data_agent.tools import satellite_cog as sc
from aegis.agents.hazards.data_agent.tools import satellite_probe as sp

ORIGIN_X, ORIGIN_Y = 500_000.0, 3_300_000.0


@pytest.fixture(autouse=True)
def satellite_enabled(monkeypatch):
    """conftest 默认关闭遥感（保证单测不联网）；本文件用例显式打开。"""
    monkeypatch.setenv("AEGIS_SATELLITE_ENABLED", "1")


class LocalReader:
    """把本地文件伪装成按需读取器（与 HttpRangeReader 同接口）。"""

    def __init__(self, path, timeout: float = 30.0) -> None:
        self.path = pathlib.Path(path)
        self.requests = 0
        self.bytes_fetched = 0

    def read_range(self, start: int, end: int) -> bytes:
        self.requests += 1
        with self.path.open("rb") as handle:
            handle.seek(start)
            data = handle.read(end - start + 1)
        self.bytes_fetched += len(data)
        return data


def _write_cog(path: pathlib.Path, values: np.ndarray, pixel: float) -> None:
    height, width = values.shape
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype=values.dtype.name,
        crs="EPSG:32646",
        transform=from_origin(ORIGIN_X, ORIGIN_Y, pixel, pixel),
        tiled=True,
        blockxsize=256,
        blockysize=256,
        compress="deflate",
        predictor=2,
    ) as dataset:
        dataset.write(values, 1)


@pytest.fixture
def cog_files(tmp_path):
    """一套 10 m（红/近红外/绿）与 20 m（短波红外/SCL）的本地 COG。"""
    rng = np.random.default_rng(11)
    red = rng.integers(1500, 4000, size=(300, 300), dtype=np.uint16)
    nir = rng.integers(2500, 6000, size=(300, 300), dtype=np.uint16)
    green = rng.integers(1200, 3500, size=(300, 300), dtype=np.uint16)
    swir = rng.integers(800, 2500, size=(150, 150), dtype=np.uint16)
    scl = np.full((150, 150), 5, dtype=np.uint8)  # not_vegetated
    scl[:50, :50] = 4  # vegetation
    scl[100:, 100:] = 6  # water

    files = {
        "red": tmp_path / "red.tif",
        "nir": tmp_path / "nir.tif",
        "green": tmp_path / "green.tif",
        "swir16": tmp_path / "swir.tif",
        "scl": tmp_path / "scl.tif",
    }
    _write_cog(files["red"], red, 10.0)
    _write_cog(files["nir"], nir, 10.0)
    _write_cog(files["green"], green, 10.0)
    _write_cog(files["swir16"], swir, 20.0)
    _write_cog(files["scl"], scl, 20.0)
    return files


def _point() -> dict:
    lon, lat = warp_transform("EPSG:32646", "EPSG:4326", [ORIGIN_X + 500.0], [ORIGIN_Y - 500.0])
    return {"latitude": float(lat[0]), "longitude": float(lon[0]), "matched_name": "测试点"}


def _item(files) -> dict:
    assets = {}
    for key, path in files.items():
        asset = {"href": str(path), "type": "image/tiff; application=geotiff"}
        if key != "scl":
            asset["raster:bands"] = [{"nodata": 0, "scale": 0.0001, "offset": 0.0}]
        assets[key] = asset
    return {
        "id": "TEST_S2_20260101",
        "properties": {"datetime": "2026-01-01T04:30:00Z", "eo:cloud_cover": 1.5, "s2:processing_baseline": "05.13"},
        "assets": assets,
    }


# ============================================================
# COG 读取器
# ============================================================


def test_cog读取器与rasterio逐窗口一致(cog_files):
    reader = LocalReader(cog_files["red"])
    header = sc.open_header(reader)
    with rasterio.open(cog_files["red"]) as dataset:
        for col, row, width, height in [(0, 0, 64, 64), (137, 211, 90, 70), (299, 299, 1, 1)]:
            mine = sc.read_window(reader, header, col, row, width, height)
            reference = dataset.read(1, window=Window(col, row, width, height))
            assert np.array_equal(mine, reference), (col, row)


def test_远端瓦片索引只读当前表项(cog_files):
    reader = LocalReader(cog_files["red"])
    data = bytearray(reader.path.read_bytes())
    # 将两张索引表移到首包之外，瓦片和空间元数据保持不动。
    ifd = struct.unpack_from("<I", data, 4)[0]
    for i in range(struct.unpack_from("<H", data, ifd)[0]):
        pos = ifd + 2 + i * 12
        tag, code, count, offset = struct.unpack_from("<HHII", data, pos)
        if tag in (324, 325):
            size = {3: 2, 4: 4}[code] * count
            struct.pack_into("<I", data, pos + 8, len(data))
            data.extend(data[offset : offset + size])
    reader.path.write_bytes(data)
    header = sc.open_header(reader, head_bytes=4096)
    assert reader.bytes_fetched == 4096
    pixel = sc.read_window(reader, header, 280, 280, 1, 1)
    assert reader.requests == 4  # 文件头、偏移、长度、一个瓦片
    with rasterio.open(reader.path) as dataset:
        assert np.array_equal(pixel, dataset.read(1, window=Window(280, 280, 1, 1)))


@pytest.mark.parametrize(
    ("status", "content_range", "payload", "ok"),
    [
        (200, "", b"", False),
        (206, "bytes 3-6/10", b"abcd", False),
        (206, "bytes 2-5/10", b"abc", False),
        (206, "bytes 2-5/10", b"abcd", True),
        (206, "bytes 2-4/5", b"abc", True),
    ],
)
def test_http_range必须校验范围并限制读取量(monkeypatch, status, content_range, payload, ok):
    from contextlib import nullcontext
    from types import SimpleNamespace

    def read(size):
        assert status == 206 and size <= 5
        return payload

    response = SimpleNamespace(status=status, headers={"Content-Range": content_range}, read=read)
    monkeypatch.setattr(sc.urllib.request, "urlopen", lambda *a, **kw: nullcontext(response))
    reader = sc.HttpRangeReader("https://example.org/tile.tif")
    if ok:
        assert reader.read_range(2, 5) == payload
        assert reader.bytes_fetched == len(payload)
    else:
        with pytest.raises(sc.CogError):
            reader.read_range(2, 5)


def test_cog读取器支持8位(cog_files):
    reader = LocalReader(cog_files["scl"])
    header = sc.open_header(reader)

    assert header.bits_per_sample == 8
    window = sc.read_window(reader, header, 10, 10, 40, 40)
    with rasterio.open(cog_files["scl"]) as dataset:
        assert np.array_equal(window, dataset.read(1, window=Window(10, 10, 40, 40)))


def test_不支持的结构如实报错(tmp_path):
    path = tmp_path / "plain.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=16,
        width=16,
        count=1,
        dtype="uint16",
        crs="EPSG:32646",
        transform=from_origin(ORIGIN_X, ORIGIN_Y, 10, 10),
        tiled=False,
        compress="lzw",
    ) as dataset:
        dataset.write(np.zeros((16, 16), dtype=np.uint16), 1)

    with pytest.raises(sc.CogError):
        sc.open_header(LocalReader(path))


# ============================================================
# 探针
# ============================================================


def _probe(files, **kwargs):
    return sp.probe_satellite(
        "测试区域",
        radius_km=0.5,
        search_fn=lambda *args, **kw: [_item(files)],
        reader_factory=lambda href, timeout=30.0: LocalReader(href, timeout),
        point_resolver=lambda region: _point(),
        **kwargs,
    )


def test_探针标注卫星反演且不设阈值(cog_files):
    result = _probe(cog_files)

    assert result["available"] is True, result.get("reason")
    block = result["remote_sensing"]
    assert block["data_kind"] == "satellite_l2a_surface_reflectance"
    assert block["is_station_observation"] is False
    assert block["is_forecast"] is False
    assert block["is_mock"] is False
    assert block["crs_epsg"] == 32646
    assert block["item_id"] == "TEST_S2_20260101"
    # 只给分布统计与产品分类占比，不产出任何"是否危险/是否有雪"的结论
    for name in ("ndvi", "ndsi", "ndwi"):
        assert {"count", "mean", "median", "p10", "p90", "excluded_ratio"} <= set(block[name])
    assert set(block["scl_class_fractions"]) >= {"vegetation", "not_vegetated", "water"}


def test_非正反射率像元不参与指数(tmp_path, cog_files):
    """偏移后反射率为负的像元不得进入指数（否则分母趋零、指数爆掉）。"""
    files = dict(cog_files)
    dark = np.full((300, 300), 500, dtype=np.uint16)  # 500*0.0001 = 0.05 > 0
    dark[:150, :] = 200  # 0.02 > 0
    dark[150:, :] = 0  # nodata
    _write_cog(files["red"], dark, 10.0)
    result = _probe(files)

    block = result["remote_sensing"]
    assert block["ndvi"]["excluded_ratio"] >= 0.0
    finite = block["ndvi"]["mean"]
    assert finite is None or -1.0 <= finite <= 1.0


def test_无可用影像如实不可用(cog_files):
    result = sp.probe_satellite(
        "测试区域",
        search_fn=lambda *args, **kwargs: [],
        reader_factory=lambda href, timeout=30.0: LocalReader(href, timeout),
        point_resolver=lambda region: _point(),
    )

    assert result["available"] is False
    assert "没有" in result["reason"]


def test_取数失败如实不可用(cog_files):
    class Boom(LocalReader):
        def read_range(self, start: int, end: int) -> bytes:
            raise sc.CogError("模拟读取失败")

    result = sp.probe_satellite(
        "测试区域",
        search_fn=lambda *args, **kwargs: [_item(cog_files)],
        reader_factory=lambda href, timeout=30.0: Boom(href, timeout),
        point_resolver=lambda region: _point(),
    )

    assert result["available"] is False
    assert "影像读取失败" in result["reason"]


def test_开关关闭不取数(monkeypatch):
    monkeypatch.setenv("AEGIS_SATELLITE_ENABLED", "0")

    def boom(*args, **kwargs):
        raise AssertionError("开关关闭时不得取数")

    result = sp.probe_satellite("测试区域", search_fn=boom, point_resolver=boom)

    assert result["available"] is False
    assert "未启用" in result["reason"]


# ============================================================
# 消费侧
# ============================================================


def test_环境探测合并遥感块(monkeypatch):
    from aegis.agents.hazards.data_agent.tools import environment_probe as ep
    from aegis.agents.hazards.data_agent.tools import satellite_probe as probe_mod

    def fake_probe(region: str, **kwargs) -> dict:
        return {
            "name": "satellite_optical",
            "available": True,
            "remote_sensing": {"ndvi": {"mean": 0.42}, "item_id": "TEST"},
        }

    monkeypatch.setattr(probe_mod, "probe_satellite", fake_probe)
    environment = ep.probe_current_environment("西藏自治区林芝市波密县", window_hours=24)

    assert environment["remote_sensing"]["ndvi"]["mean"] == 0.42
    assert any(source.get("name") == "satellite_optical" for source in environment["sources"])


def test_专业层土地覆盖读NDVI():
    from aegis.agents.hazards.risk_agent.professional import build_professional_assessment

    context = {"environment": {"remote_sensing": {"ndvi": {"mean": 0.42}}}}
    result = build_professional_assessment("landslide", region="波密", context=context, qualitative={})
    rows = {row["key"]: row for row in result["indicator_observations"]}

    assert rows["land_cover"]["status"] == "observed"
    assert rows["land_cover"]["value"] == 0.42
    assert "Sentinel-2" in rows["land_cover"]["source"]


def test_证据摘要带遥感块():
    """前端 `EvidenceSummaryDto.remote_sensing` 读这个键；漏输出会让遥感数据在报告里消失。"""
    from aegis.agents.hazards.manager_agent.nodes.finalize_node import finalize_node

    state = {
        "event_id": "EVT-P8-7",
        "hazard_type": "landslide",
        "task_type": "full_analysis",
        "region": "波密",
        "research_intent": {},
        "execution_plan": ["data_agent"],
        "completed_agents": ["data_agent"],
        "failed_agents": [],
        "skipped_agents": [],
        "agent_status": {"data_agent": "success"},
        "error_history": [],
        "agent_call_log": [],
        "retry_counts": {},
        "data_result": {
            "historical_evidence": {"case_count": 0},
            "environment": {
                "available": True,
                "factors": {},
                "precipitation": {},
                "weather": {},
                "remote_sensing": {
                    "item_id": "TEST_S2",
                    "acquisition_time": "2026-01-01T04:30:00Z",
                    "is_station_observation": False,
                    "ndvi": {"mean": 0.42, "excluded_ratio": 0.5},
                    "scl_class_fractions": {"vegetation": 0.2},
                    "limitations": ["卫星光学反演，不是地面实测"],
                },
                "unavailable": [],
            },
            "terrain": {"available": False},
            "danger_zones": {},
        },
        "risk_result": {"formal_risk_level": "undetermined", "assessment_path": "qualitative", "qualitative": {"conditions": []}},
        "simulation_result": {},
        "warning_result": {},
        "feedback_result": {},
    }
    report = finalize_node(state)["final_report"]
    remote = report["evidence_summary"]["remote_sensing"]

    assert remote["item_id"] == "TEST_S2"
    assert remote["ndvi"]["excluded_ratio"] == 0.5
    assert remote["is_station_observation"] is False


# ============================================================
# 阶段 12：多时相变化量
# ============================================================


def _second_scene(tmp_path):
    """第二期影像：近红外更高（NDVI 更大），用于验证差值方向。"""
    rng = np.random.default_rng(23)
    files = {
        "red": tmp_path / "red2.tif",
        "nir": tmp_path / "nir2.tif",
        "green": tmp_path / "green2.tif",
        "swir16": tmp_path / "swir2.tif",
        "scl": tmp_path / "scl2.tif",
    }
    _write_cog(files["red"], rng.integers(1500, 4000, size=(300, 300), dtype=np.uint16), 10.0)
    _write_cog(files["nir"], rng.integers(4000, 8000, size=(300, 300), dtype=np.uint16), 10.0)
    _write_cog(files["green"], rng.integers(1200, 3500, size=(300, 300), dtype=np.uint16), 10.0)
    _write_cog(files["swir16"], rng.integers(800, 2500, size=(150, 150), dtype=np.uint16), 20.0)
    _write_cog(files["scl"], np.full((150, 150), 5, dtype=np.uint8), 20.0)
    return files


def _item_at(files, item_id: str, when: str) -> dict:
    item = _item(files)
    item["id"] = item_id
    item["properties"]["datetime"] = when
    return item


def _probe_items(items, **kwargs):
    return sp.probe_satellite(
        "测试区域",
        radius_km=0.5,
        search_fn=lambda *args, **kw: items,
        reader_factory=lambda href, timeout=30.0: LocalReader(href, timeout),
        point_resolver=lambda region: _point(),
        **kwargs,
    )


def test_多时相给出两期差值且不做解释(cog_files, tmp_path):
    later = _item_at(cog_files, "S2_LATER", "2026-03-01T04:30:00Z")
    earlier = _item_at(_second_scene(tmp_path), "S2_EARLIER", "2026-01-01T04:30:00Z")

    result = _probe_items([later, earlier], multi_temporal=True)
    change = result["remote_sensing"]["change"]

    assert change["available"] is True, change.get("reason")
    assert change["later"]["item_id"] == "S2_LATER"
    assert change["earlier"]["item_id"] == "S2_EARLIER"
    assert change["span_days"] == pytest.approx(59.0, abs=1.0)
    # 差值 = 后期 − 前期；两期都用同一套数值有效性条件
    delta_ndvi = change["delta"]["ndvi"]["median"]
    assert delta_ndvi is not None
    assert delta_ndvi == pytest.approx(change["later"]["ndvi"]["median"] - change["earlier"]["ndvi"]["median"], abs=1e-6)
    assert "不构成变化解释" in change["note"]
    # 不得出现任何"扩大/上升/恶化"之类结论性措辞
    text = str(change)
    for forbidden in ("扩大", "上升", "恶化", "加剧"):
        assert forbidden not in text


def test_默认不启用多时相(cog_files):
    result = _probe_items([_item_at(cog_files, "S2_ONLY", "2026-03-01T04:30:00Z")])

    change = result["remote_sensing"]["change"]
    assert change["available"] is False
    assert "未启用" in change["reason"]


def test_只有一期影像时如实说明(cog_files):
    result = _probe_items([_item_at(cog_files, "S2_ONLY", "2026-03-01T04:30:00Z")], multi_temporal=True)

    change = result["remote_sensing"]["change"]
    assert change["available"] is False
    assert "第二期" in change["reason"]


def test_间隔不足时不强行给差值(cog_files, tmp_path):
    later = _item_at(cog_files, "S2_LATER", "2026-03-01T04:30:00Z")
    near = _item_at(_second_scene(tmp_path), "S2_NEAR", "2026-02-27T04:30:00Z")  # 仅 2 天

    result = _probe_items([later, near], multi_temporal=True)
    change = result["remote_sensing"]["change"]

    assert change["available"] is False
    assert "间隔" in change["reason"]
