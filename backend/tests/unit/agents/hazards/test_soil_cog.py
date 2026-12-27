"""小型真实 TIFF 验证土壤分段合并、缓存一致性与窗口定位。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from aegis.agents.hazards import physical_parameters as pp
from aegis.agents.hazards.data_agent.tools import soil_cog as soil
from aegis.agents.hazards.data_agent.tools.satellite_cog import CogError

URL = "https://example.invalid/soil.tif"


def _raster(path, offset):
    pixels = np.random.default_rng(10).integers(0, 255, (512, 512), dtype=np.uint8)
    pixels[0, :2] = [22 + offset, 33 + offset]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=512,
        width=512,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(95, 30, 0.001, 0.001),
        tiled=True,
        blockxsize=256,
        blockysize=256,
        compress="deflate",
        predictor=2,
    ) as ds:
        ds.write(pixels, 1)
    return path.read_bytes()


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_SOIL_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(soil, "_CHUNK", 16384)
    state = {"raw": _raster(tmp_path / "v1.tif", 0), "etag": '"v1"', "requests": [], "error": None}

    def serve(request):
        start, end = map(int, request.headers["range"].split("=")[1].split("-"))
        state["requests"].append((start, end))
        if request.headers.get("if-match", state["etag"]) != state["etag"]:
            return httpx.Response(412)
        raw = state["raw"]
        end = min(end, len(raw) - 1)
        piece = raw[start : end + 1]
        tag = state["etag"]
        if start > 0 and state["error"]:
            if state["error"] == "short":
                piece = piece[:-1]
            elif state["error"] == "tag":
                tag = '"other"'
            elif state["error"] == "ignore":
                return httpx.Response(200)
            elif state["error"] == "broken":
                piece = bytes(len(piece))
            elif state["error"] == "temporary":
                state["error"] = None
                return httpx.Response(503)
        headers = {"Content-Range": f"bytes {start}-{end}/{len(raw)}", "ETag": tag}
        return httpx.Response(206, headers=headers, stream=httpx.ByteStream(piece))

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        monkeypatch.setattr(soil, "_client", lambda: client)
        yield state


def point(lon=95.0005):
    return pp._point(URL, lon, 29.9995, 5)


def test_budget_includes_waiting_for_a_shared_source():
    import time

    with soil.source_lock(URL):
        start = time.monotonic()
        with pytest.raises(CogError, match="等待同一土壤原件超时"):
            pp._point(URL, 95.77, 29.86, 0.03)
        assert time.monotonic() - start < 1


def test_nearby_pixels_reuse_the_tile_not_the_answer(remote):
    value, first = point()
    assert value == 22
    assert first.requests > 2 and first.cache_hits == 0
    count = len(remote["requests"])
    value, near = point(95.0015)
    assert value == 33
    assert len(remote["requests"]) == count and near.requests == near.bytes_fetched == 0
    assert near.cache_hits == 2 and near.fetched == first.fetched
    _, far = point(95.3005)
    assert far.requests and far.cache_hits == 1


def test_concurrent_readers_download_one_copy(remote):
    with ThreadPoolExecutor(max_workers=5) as workers:
        results = list(workers.map(lambda _: point(), range(5)))
    assert [v for v, _ in results] == [22] * 5
    assert sum(reader.requests > 0 for _, reader in results) == 1
    assert len(remote["requests"]) == len(set(remote["requests"]))


@pytest.mark.parametrize("error", ["short", "ignore", "tag", "broken"])
def test_invalid_ranges_are_not_published(remote, error):
    remote["error"] = error
    with pytest.raises(CogError):
        point()
    remote["error"] = None
    value, reader = point()
    assert value == 22 and reader.cache_hits == 0


def test_temporary_gateway_failure_recovers(remote):
    remote["error"] = "temporary"
    assert point()[0] == 22


def test_expired_cache_is_refetched(remote, monkeypatch):
    assert point()[0] == 22
    monkeypatch.setattr(soil, "_TTL", 0)
    value, reader = point()
    assert value == 22 and reader.cache_hits == 0


def test_version_change_refetches_header_and_does_not_mix_tiles(remote, tmp_path):
    assert point()[0] == 22
    remote.update(raw=_raster(tmp_path / "v2.tif", 5), etag='"v2"')
    # 另一个瓦片的条件请求先发现换版，旧版本的第一个瓦片也不得复用。
    point(95.3005)
    value, reader = point()
    assert value == 27 and reader.requests > 0
    assert reader.etag == '"v2"'
