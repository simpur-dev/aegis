import json

import pytest
from scripts.derive_gyirong_case_rain import _imerg_raster, build, window

from aegis.config import Settings
from aegis.services.case_rain import CASE_RAIN_DIR, case_rain


def test_era5_window_receipt_and_failed_refresh_preserves_previous(tmp_path):
    times = [end.replace(tzinfo=None).isoformat() for _, end in window(60)]
    row = {
        "latitude": 28.25,
        "longitude": 85.25,
        "hourly_units": {"precipitation": "mm"},
        "utc_offset_seconds": 0,
        "hourly": {"time": times, "precipitation": [0, None, -1] + [1.6] * 117},
    }
    raw = tmp_path / "era5.json"
    raw.write_text(json.dumps([row, row]), encoding="utf-8")
    result = build(tmp_path, era5_raw=raw)
    assert result.receipt.missing == 4
    assert result.receipt.rejected == 2
    assert result.frames[0].values == [0, 0]
    assert result.frames[1].values == [None, None]
    assert result.points[0].grid_lat != result.points[0].lat
    assert result.receipt.actual_frames == result.receipt.expected_frames == 120
    assert result.receipt.originals[0]["sha256"]
    product = tmp_path / CASE_RAIN_DIR / "gyirong-era5.json"
    published = product.read_bytes()

    settings = Settings(_env_file=None, weather_map_data_dir=str(tmp_path))
    reloaded = case_rain(settings).era5.product
    assert reloaded is not None
    assert reloaded.model_dump(mode="json") == result.model_dump(mode="json")
    assert case_rain(settings).imerg.status == "unavailable"
    row["hourly_units"]["precipitation"] = "inch"
    raw.write_text(json.dumps([row, row]), encoding="utf-8")
    with pytest.raises(ValueError, match="单位"):
        build(tmp_path, era5_raw=raw)
    assert product.read_bytes() == published


def test_imerg_native_grid_units_reordering_and_missing(tmp_path):
    xr = pytest.importorskip("xarray")
    np = pytest.importorskip("numpy")
    pytest.importorskip("h5netcdf")
    values = np.zeros((1, 10, 8))
    values[0, 0, 0] = 12
    values[0, 1, 0] = float("nan")
    values[0, 2, 0] = -4
    source = xr.Dataset(
        {"precipitation": (("time", "lon", "lat"), values, {"units": "mm/hr"})},
        coords={"time": [0], "lon": [85.05 + i / 10 for i in range(10)], "lat": [28.65 - i / 10 for i in range(8)]},
    )
    path = tmp_path / "subset.nc4"
    source.to_netcdf(path, engine="h5netcdf", group="Grid")
    grid, result, rejected = _imerg_raster(path)
    assert grid["lats"][0] == 27.95
    assert len(result) == 80
    assert result[70:73] == [6, None, None]
    assert result[0] == 0
    assert rejected == 1
