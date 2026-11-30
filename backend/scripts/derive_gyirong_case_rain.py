"""Fetch the ERA5 case window or process an authenticated IMERG regional export."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
from itertools import pairwise
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Any
from urllib.parse import urlencode

import httpx

from aegis.services.case_rain import CASE_END, CASE_RAIN_DIR, CASE_START, CaseRainProduct
from aegis.services.map_weather import GYIRONG_POINTS, _number

ARCHIVE_API = "https://archive-api.open-meteo.com/v1/archive"
NASA_SOURCE = "https://gpm.nasa.gov/node/3322"
EXTENT = (85.0, 27.9, 86.0, 28.7)
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "data" / "precip"
SOURCE_STEP_VERSION = 1


def era5_url() -> str:
    params = {
        "latitude": ",".join(str(lat) for _, _, lat in GYIRONG_POINTS),
        "longitude": ",".join(str(lon) for _, lon, _ in GYIRONG_POINTS),
        "start_date": CASE_START.date().isoformat(),
        "end_date": CASE_END.date().isoformat(),
        "hourly": "precipitation",
        "models": "era5",
        "timezone": "GMT",
    }
    return f"{ARCHIVE_API}?{urlencode(params)}"


def window(minutes: int):
    period = timedelta(minutes=minutes)
    for index in range((CASE_END - CASE_START) // period):
        start = CASE_START + period * index
        yield start, start + period


def frame(start: datetime, end: datetime, values: list[float | None], source_record: str) -> dict[str, Any]:
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "source_record": source_record,
        "values": values,
        "peak": max((value for value in values if value is not None), default=None),
    }


def era5_points(raw: bytes) -> dict[str, Any]:
    payload = json.loads(raw)
    if not isinstance(payload, list) or len(payload) != len(GYIRONG_POINTS):
        raise ValueError("ERA5 返回的参考位置数量不符")
    points = []
    readings = []
    rejected = 0
    for (point_id, lon, lat), name, row in zip(GYIRONG_POINTS, ("吉隆口岸", "上游参考点"), payload, strict=True):
        grid_lon = _number(row.get("longitude"), minimum=-180, maximum=180)
        grid_lat = _number(row.get("latitude"), minimum=-90, maximum=90)
        if row["hourly_units"].get("precipitation") != "mm" or row.get("utc_offset_seconds") != 0:
            raise ValueError("ERA5 降水单位或时区发生变化")
        if grid_lon is None or grid_lat is None:
            raise ValueError("ERA5 返回坐标无效")
        points.append({"id": point_id, "name": name, "lon": lon, "lat": lat, "grid_lon": grid_lon, "grid_lat": grid_lat})
        series = {}
        for timestamp, original in zip(row["hourly"]["time"], row["hourly"]["precipitation"], strict=True):
            end = datetime.fromisoformat(timestamp)
            if end.utcoffset() not in (None, timedelta(0)):
                raise ValueError("ERA5 时间戳不在 UTC")
            end = end.replace(tzinfo=UTC)
            if end in series or end.minute or end.second or end.microsecond:
                raise ValueError("ERA5 返回重复或非整点时刻")
            value = _number(original)
            rejected += int(original is not None and value is None and CASE_START < end <= CASE_END)
            series[end] = value
        readings.append(series)
    frames = [frame(start, end, [series.get(end) for series in readings], end.isoformat()) for start, end in window(60)]
    return {"points": points, "frames": frames, "rejected": rejected}


def _imerg_start(path: Path) -> datetime:
    match = re.fullmatch(r"3B-HHR-L\.MS\.MRG\.3IMERG\.(\d{8})-S(\d{6})-E\d{6}\.\d{4}\.V07[A-Z]\.(?:HDF5(?:\.nc4)?|h5|nc4?)", path.name)
    if not match:
        raise ValueError(f"IMERG 文件名缺少帧时间：{path.name}")
    return datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S").replace(tzinfo=UTC)


def _imerg_raster(path: Path) -> tuple[dict[str, Any], list[float | None], int]:
    import xarray as xr

    west, south, east, north = EXTENT
    try:
        dataset = xr.open_dataset(path, group="Grid", mask_and_scale=True, decode_times=False)
    except (OSError, ValueError):
        dataset = xr.open_dataset(path, mask_and_scale=True, decode_times=False)
    with dataset:
        field = dataset["precipitation"]
        units = str(field.attrs.get("units", "")).replace(" ", "").lower()
        if units not in {"mm/hr", "mm/h", "mmh-1", "mmhr-1", "mm/hour", "mmh^-1", "mmhr^-1"}:
            raise ValueError(f"IMERG 降水单位无效：{units}")
        if "time" in field.dims:
            if field.sizes["time"] != 1:
                raise ValueError(f"单文件应包含一帧：{path.name}")
            field = field.isel(time=0, drop=True)
        field = field.sortby(["lat", "lon"]).sel(lat=slice(south, north), lon=slice(west, east)).transpose("lat", "lon")
        grid = {
            "lats": [round(float(v), 5) for v in field.lat.values],
            "lons": [round(float(v), 5) for v in field.lon.values],
            "step_lat": 0.1,
            "step_lon": 0.1,
        }
        for axis in ("lats", "lons"):
            values = grid[axis]
            if len(values) != (8 if axis == "lats" else 10) or any(abs(b - a - 0.1) > 0.0001 for a, b in pairwise(values)):
                raise ValueError("源格网间隔不一致或未覆盖吉隆窗口")
        values = []
        rejected = 0
        for rate in field.values.flatten().tolist():
            number = _number(rate)
            rejected += int(rate == rate and number is None)
            values.append(round(number * 0.5, 4) if number is not None else None)
    return grid, values, rejected


def imerg_grid(paths: list[Path]) -> dict[str, Any]:
    indexed = {}
    for path in paths:
        start = _imerg_start(path)
        if start in indexed:
            raise ValueError(f"IMERG 存在重复时间：{start}")
        indexed[start] = path
    grid = None
    frames = []
    rejected = 0
    for start, end in window(30):
        if start not in indexed:
            raise ValueError(f"IMERG 缺少同期原始帧：{start}")
        path = indexed[start]
        coordinates, values, invalid = _imerg_raster(path)
        if grid is not None and grid != coordinates:
            raise ValueError(f"IMERG 格网与上一帧不对齐：{path.name}")
        grid = coordinates
        rejected += invalid
        frames.append(frame(start, end, values, path.name))
    return {"grid": grid, "frames": frames, "rejected": rejected}


def _write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(payload)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _step(label: str, functions: list[str], started: float, **samples: Any) -> dict[str, Any]:
    return {"label": label, "functions": functions, "duration_ms": round((perf_counter() - started) * 1000, 2), **samples}


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def build(root: Path, imerg_dir: Path | None = None, era5_raw: Path | None = None) -> CaseRainProduct:
    out = root / CASE_RAIN_DIR
    started = perf_counter()
    if imerg_dir:
        paths = sorted(
            path
            for path in imerg_dir.iterdir()
            if path.suffix.lower() in {".nc", ".nc4", ".h5", ".hdf5"} and CASE_START <= _imerg_start(path) < CASE_END
        )
        originals = [{"file": path.name, "sha256": _hash(path), "source": NASA_SOURCE} for path in paths]
        steps = [_step("登记 Earthdata 区域子集", ["pathlib.Path.iterdir", "hashlib.file_digest"], started, output_sample=originals[:1])]
        started = perf_counter()
        extracted = imerg_grid(paths)
        steps.append(
            _step(
                "裁切原生格网并换算半小时累计",
                ["xarray.open_dataset", "xarray.DataArray.sel", "xarray.DataArray.transpose"],
                started,
                input_sample={"bbox": EXTENT, "rate_unit": "mm/h"},
                output_sample={"grid": extracted["grid"], "frame": extracted["frames"][0]},
            )
        )
        dataset_id, name, source, resolution, interval = "gyirong-imerg", "NASA IMERG Late Run", NASA_SOURCE, 0.1, 30
    else:
        url = era5_url()
        if era5_raw:
            raw = era5_raw.read_bytes()
        else:
            response = httpx.get(url, timeout=30)
            response.raise_for_status()
            raw = response.content
        digest = sha256(raw).hexdigest()
        raw_path = out / "originals" / f"era5-{digest}.json"
        originals = [{"file": f"originals/{raw_path.name}", "source": url, "sha256": digest, "bytes": len(raw)}]
        steps = [
            _step(
                "登记历史 API 原始响应",
                ["pathlib.Path.read_bytes" if era5_raw else "httpx.get", "hashlib.sha256"],
                started,
                input_sample={"model": "era5", "references": GYIRONG_POINTS},
                output_sample=originals[0],
            )
        ]
        started = perf_counter()
        extracted = era5_points(raw)
        steps.append(
            _step(
                "校验单位、对齐过去一小时累计",
                ["json.loads", "datetime.fromisoformat", "era5_points"],
                started,
                output_sample={"points": extracted["points"], "frame": extracted["frames"][0]},
            )
        )
        dataset_id, name, source, resolution, interval = (
            "gyirong-era5",
            "Open-Meteo ERA5",
            "https://open-meteo.com/en/docs/historical-weather-api",
            0.25,
            60,
        )
    started = perf_counter()
    frames = extracted["frames"]
    missing = sum(value is None for item in frames for value in item["values"])
    if not any(item["peak"] is not None for item in frames):
        raise ValueError("同期时间窗没有有效降水读数")
    version = sha256(json.dumps([SOURCE_STEP_VERSION, dataset_id, originals], sort_keys=True).encode()).hexdigest()[:20]
    receipt = {
        "version": version,
        "executed_at": datetime.now(UTC),
        "expected_frames": (CASE_END - CASE_START) // timedelta(minutes=interval),
        "actual_frames": len(frames),
        "missing": missing,
        "rejected": extracted.pop("rejected"),
        "originals": originals,
        "steps": steps,
    }
    item = CaseRainProduct.model_validate(
        {
            **extracted,
            "dataset_id": dataset_id,
            "source": name,
            "source_url": source,
            "interval_minutes": interval,
            "resolution_deg": resolution,
            "receipt": receipt,
        }
    )
    item.receipt.steps.append(
        _step(
            "验证完整时间轴和矩阵",
            ["CaseRainProduct.model_validate"],
            started,
            output_sample={"frames": len(frames), "missing": missing, "version": version},
        )
    )
    if not imerg_dir:
        _write_atomic(raw_path, raw)
    _write_atomic(out / f"{dataset_id}.json", item.model_dump_json().encode())
    return item


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--imerg-dir", type=Path, help="Earthdata 授权获取的半小时区域 NetCDF/HDF5")
    source.add_argument("--era5-raw", type=Path, help="从已保存的原始 API 响应复算")
    args = parser.parse_args()
    try:
        item = build(args.root, args.imerg_dir, args.era5_raw)
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
        parser.exit(1, f"同期资料未发布，上一版本保留：{exc}\n")
    print(f"{item.dataset_id} {item.receipt.version}: {len(item.frames)} frames, {item.receipt.missing} missing")


if __name__ == "__main__":
    main()
