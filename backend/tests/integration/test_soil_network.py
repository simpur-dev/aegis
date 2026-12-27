"""波密 OpenLandMap 真实取数。设置 AEGIS_SOIL_NETWORK_TEST=1，使用 pytest -s 查看耗时。"""

import os
import statistics
import time

import pytest

from aegis.agents.hazards import physical_parameters as pp


@pytest.mark.skipif(os.getenv("AEGIS_SOIL_NETWORK_TEST") != "1", reason="按需联网读取 OpenLandMap 的四份波密格网")
def test_bomi_soil_cold_and_repeat(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_SOIL_CACHE_DIR", str(tmp_path))

    def measure():
        start = time.perf_counter()
        data = pp.soil_hydraulic_parameters(29.86, 95.77, timeout=30)
        elapsed = time.perf_counter() - start
        assert data["available"], data
        return data, elapsed

    first, cold = measure()
    texture = first["inputs"]["texture"]
    density = first["inputs"]["bulk_density"]
    assert set(texture["values_percent"]) == {"sand", "silt", "clay"}
    assert density["unit_conflict"] and first["used_inputs"] == ["texture"]
    assert all(item["requests"] > 0 and not item["catalog_cache_hit"] for item in first["inputs"].values())

    def offline():
        pytest.fail("命中有效缓存时不应发起 HTTP 请求")

    monkeypatch.setattr(pp.soil_cog, "_client", offline)
    samples = []
    for _ in range(5):
        repeat, elapsed = measure()
        samples.append(elapsed)
        for key in ("values", "stdev", "codes", "model", "units"):
            assert repeat[key] == first[key]
        assert repeat["inputs"]["texture"]["values_percent"] == texture["values_percent"]
        assert repeat["inputs"]["bulk_density"]["value_raw"] == density["value_raw"]
        for name, item in repeat["inputs"].items():
            assert item["fetched_at"] == first["inputs"][name]["fetched_at"]
            assert item["source"] == first["inputs"][name]["source"]
            assert item["requests"] == item["bytes_fetched"] == 0
            assert item["cache_hits"] and item["catalog_cache_hit"]

    size = sum(item["bytes_fetched"] for item in first["inputs"].values())
    print(f"波密首次 {cold:.3f} s，栅格 {size:,} B，重复读取中位数 {statistics.median(samples) * 1000:.1f} ms")
