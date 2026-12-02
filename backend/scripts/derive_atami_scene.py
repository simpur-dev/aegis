"""Build a publishable Izusan scene from the original Shizuoka ground surveys."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile

import laspy
import numpy as np
import rasterio
from bs4 import BeautifulSoup
from rasterio.features import rasterize
from rasterio.transform import from_origin, rowcol
from rasterio.warp import Resampling, reproject, transform_geom
from scipy.ndimage import binary_dilation

from scripts.atami_mesh import (
    CONTEXT_RESOLUTION,
    DEM_ATTRIBUTION,
    DEM_CATALOG,
    PLANAR_CRS,
    TO_LONLAT,
    Frame,
    context_grid,
    context_palette,
    context_sources,
    dump,
    palette,
    preview,
    write_context_tiles,
    write_samples,
    write_tiles,
)

CASE_ID = "atami-izusan"
DATASET_ID = "atami-izusan-scene"
RECIPE = "atami-ground-7"
# Source scarp and the first part of the downstream corridor, within four pre-event sheets.
BOUNDS = (52032, -97728, 52672, -97200)
SOURCE = (52128, -97268)
CHANNEL = (52490, -97642)
PRE = ("08NF2340", "08NF2341", "08NF2350", "08NF2351")
POST = "Izusan_UAV-LiDAR_20210706_Ground"
GEOID = "jp_gsi_gsigeo2011.tif"
OUTLINE = "gsi-hokai.zip"
CROSSCHECK = "02_Mesh2.zip"
JST = timezone(timedelta(hours=9))
JMA = "https://www.data.jma.go.jp/stats/etrn/view/hourly_s1.php?prec_no=50&block_no=47668&year=2021&month=7&day="
GSI = "https://www.gsi.go.jp/BOUSAI/R3_0701_heavyrain.html"
SURVEY = "https://www.pref.shizuoka.jp/_res/projects/default_project/_page_/001/007/106/dosharyo.pdf"
FLIGHT_DATES = (
    "https://www.geospatial.jp/ckan/dataset/57f0048d-538a-4b19-9195-0f08d92dfc67/"
    "resource/72ab0926-f03d-45ba-8071-2b58ed11beb9/download/r1_measurementdate.csv"
)
CKAN = "https://www.geospatial.jp/ckan/dataset/"
S3_PRE = "https://virtual-shizuoka.s3.ap-northeast-1.amazonaws.com/2019/LP/Ground/08/NF/23/"
S3_POST = "https://gsic-opendata.s3.ap-northeast-1.amazonaws.com/local-gov/shizuoka/point-cloud/2021/20210703-atami-dronealb/20210703ATAMI/"
S3_CROSSCHECK = S3_POST.replace("atami-dronealb", "atami-dronelazer")
JMA_COORDINATES = (139 + 5.5 / 60, 35 + 2.7 / 60)


def source_files() -> list[tuple[str, str, str, str]]:
    return [
        *((f"{key}.zip", S3_PRE + f"{key}.zip", CKAN + "atami-3d", "CC BY 4.0 · 静冈县") for key in PRE),
        (f"{POST}.zip", S3_POST + f"{POST}.zip", CKAN + "20210703-atami-dronealb", "CC BY 4.0 · 静冈县"),
        (CROSSCHECK, S3_CROSSCHECK + CROSSCHECK, CKAN + "20210703-atami-dronelazer", "CC BY 4.0 · 静冈县"),
        (OUTLINE, "https://www1.gsi.go.jp/geowww/saigai/202107_heavyrain/hokai/03_hokai_geojson.zip", GSI, "国土地理院 · 标明出处"),
        (GEOID, f"https://cdn.proj.org/{GEOID}", "https://www.gsi.go.jp/buturisokuchi/grageo_reference.html", "GSIGEO2011 · 国土地理院"),
        *context_sources(),
        *(
            (
                f"jma-47668-2021-07-{day:02d}.html",
                f"{JMA}{day}&view=",
                "https://www.jma.go.jp/jma/kishou/info/coment.html",
                "日本气象厅公共数据利用规约",
            )
            for day in (1, 2, 3)
        ),
    ]


def fetch_originals(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise ValueError("自动下载需要 curl，也可将登记的原件放入 --input")
    for file, url, _catalog, _license in source_files():
        target = folder / file
        if target.is_file():
            continue
        print(f"下载 {file}", flush=True)
        partial = target.with_suffix(target.suffix + ".part")
        subprocess.run(
            [curl, "--fail", "--location", "--retry", "3", "--connect-timeout", "30", "--output", str(partial), url],
            check=True,
        )
        partial.replace(target)


def originals(folder: Path) -> list[dict]:
    results = []
    for file, url, catalog, license_text in source_files():
        path = folder / file
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        results.append(
            {"file": file, "source": url, "catalog": catalog, "license": license_text, "bytes": path.stat().st_size, "sha256": digest}
        )
    return results


def crop_cloud(source: Path, target: Path, *, classified_ground: bool) -> dict:
    x0, y0, x1, y1 = BOUNDS
    with ZipFile(source) as archive:
        members = [path for path in archive.namelist() if path.lower().endswith(".las")]
        if len(members) != 1:
            raise ValueError(f"{source.name} 应含有一份地面 LAS")
        with archive.open(members[0]) as raw, laspy.open(raw) as reader:
            original_count = reader.header.point_count
            x_min, y_min, z_min = reader.header.mins
            x_max, y_max, z_max = reader.header.maxs
            if max(x_min, x0) >= min(x_max, x1) or max(y_min, y0) >= min(y_max, y1):
                raise ValueError(f"{source.name} 与第 8 系研究范围没有交集，检查 CRS 与轴顺序")
            if not (-20 <= z_min < z_max <= 650):
                raise ValueError(f"{source.name} 的原始地面高度超出热海观测范围")
            kept = invalid = non_ground = inside = 0
            with laspy.open(target, mode="w", header=reader.header) as writer:
                for points in reader.chunk_iterator(500_000):
                    x, y, z = np.asarray(points.x), np.asarray(points.y), np.asarray(points.z)
                    # Crop with a buffer for the GDAL interpolation radius.
                    window = (x >= x0 - 2) & (x < x1 + 2) & (y >= y0 - 2) & (y < y1 + 2)
                    valid = np.isfinite(z) & (z >= -20) & (z <= 650)
                    # The 2019 LAS stores both unclassified returns and confirmed ground.
                    # The single ALB Ground product was already filtered by its publisher.
                    ground = np.asarray(points.classification) == 2 if classified_ground else np.ones(len(points), bool)
                    accepted = window & valid & ground
                    inside += int(window.sum())
                    invalid += int((window & ~valid).sum())
                    non_ground += int((window & valid & ~ground).sum())
                    kept += int(accepted.sum())
                    writer.write_points(points[accepted])
    if kept == 0:
        raise ValueError(f"{source.name} 地面点裁切为空")
    return {
        "file": source.name,
        "points": int(original_count),
        "kept": kept,
        "outside_aoi": int(original_count) - inside,
        "invalid": invalid,
        "non_ground": non_ground,
        "bounds": [[float(x_min), float(y_min), float(z_min)], [float(x_max), float(y_max), float(z_max)]],
    }


def grid_epoch(pdal: str, files: list[Path], out: Path) -> np.ndarray:
    west, south, east, north = BOUNDS
    stages = [{"type": "readers.las", "filename": name.as_posix(), "override_srs": PLANAR_CRS} for name in files]
    if len(stages) > 1:
        stages.append({"type": "filters.merge"})
    stages.append(
        {
            "type": "writers.gdal",
            "filename": out.as_posix(),
            "resolution": 1,
            "origin_x": west,
            "origin_y": south,
            "width": east - west,
            "height": north - south,
            "radius": 1.5,
            "output_type": "idw",
            "data_type": "float32",
            "nodata": -9999,
        }
    )
    pipeline = out.with_suffix(".json")
    dump(pipeline, {"pipeline": stages})
    subprocess.run([pdal, "pipeline", str(pipeline)], check=True)
    result = np.full((north - south, east - west), np.nan, dtype=np.float32)
    with rasterio.open(out) as source:
        reproject(
            rasterio.band(source, 1),
            result,
            dst_transform=from_origin(west, north, 1, 1),
            dst_crs=PLANAR_CRS,
            dst_nodata=np.nan,
            resampling=Resampling.nearest,
        )
    return result


def event_mask(path: Path, grid: rasterio.Affine, shape: tuple[int, int]) -> np.ndarray:
    with ZipFile(path) as archive:
        outline = next(name for name in archive.namelist() if name.endswith(".geojson") and "20210706" in name)
        geojson = json.loads(archive.read(outline))
    shapes = [transform_geom("EPSG:4326", PLANAR_CRS, item["geometry"]) for item in geojson["features"]]
    return rasterize(shapes, out_shape=shape, transform=grid, dtype=np.uint8).astype(bool)


def verify_independent_survey(path: Path, after: np.ndarray, impacted: np.ndarray, grid: rasterio.Affine) -> dict:
    with ZipFile(path) as archive:
        name = next(name for name in archive.namelist() if name.endswith("100cm.las"))
        with archive.open(name) as member:
            cloud = laspy.read(member)
    rows, cols = rowcol(grid, np.asarray(cloud.x), np.asarray(cloud.y))
    inside = (rows >= 0) & (rows < after.shape[0]) & (cols >= 0) & (cols < after.shape[1])
    rows, cols = rows[inside], cols[inside]
    match = impacted[rows, cols] & np.isfinite(after[rows, cols])
    residual = after[rows, cols][match] - np.asarray(cloud.z)[inside][match]
    if len(residual) < 1000:
        raise ValueError("受灾范围内独立测量的同格点样本不足")
    p95 = float(np.percentile(np.abs(residual), 95))
    if p95 > 1:
        raise ValueError(f"独立灾后测量绝对差 P95 为 {p95:.3f} m，超过 1 m")
    return {
        "independent_overlap": len(residual),
        "independent_median_delta_m": round(float(np.median(residual)), 3),
        "independent_p95_absolute_m": round(p95, 3),
    }


def compare(before: np.ndarray, after: np.ndarray, impacted: np.ndarray) -> tuple[np.ndarray, dict[str, float | int]]:
    valid = np.isfinite(before) & np.isfinite(after)
    if not impacted.any() or (valid & impacted).sum() / impacted.sum() < 0.8:
        raise ValueError("官方崩塌带的双期有效覆盖低于 80%")
    diff = np.where(valid, after - before, np.nan)
    # A low slope in just one epoch also admits abrupt cover and classification changes.
    max_slope = np.maximum(np.hypot(*np.gradient(before)), np.hypot(*np.gradient(after)))
    stable = valid & ~binary_dilation(impacted, iterations=30) & (max_slope <= 0.15)
    r, c = np.indices(before.shape)
    # Independent checkerboard blocks avoid testing against the cells used to estimate the offset.
    group = (r // 32 + c // 32) % 2 == 0
    check = diff[stable & ~group]
    control = diff[stable & group]
    if min(len(check), len(control)) < 500:
        raise ValueError("独立稳定地面样本不足")
    bias = float(np.median(control))
    p95 = float(np.percentile(np.abs(check), 95))
    if abs(bias) > 0.5 or p95 > 1.0:
        raise ValueError(f"独立地面对齐未通过：中位偏差 {bias:.3f} m，验证 P95 {p95:.3f} m")
    diff = np.where(impacted, diff, np.nan)
    return diff, {
        "common_cells": int(valid.sum()),
        "difference_cells": int(np.isfinite(diff).sum()),
        "impact_coverage_pct": round(100 * (valid & impacted).sum() / int(impacted.sum()), 2),
        "control_cells": len(control),
        "held_out_cells": len(check),
        "median_bias_m": round(bias, 3),
        "held_out_p95_absolute_m": round(p95, 3),
        "threshold_m": max(0.5, float(np.ceil(p95 * 10)) / 10),
        "minimum_delta_m": round(float(np.nanmin(diff)), 2),
        "maximum_delta_m": round(float(np.nanmax(diff)), 2),
    }


def rain_samples(folder: Path) -> list[dict]:
    results = []
    for day in (1, 2, 3):
        source = folder / f"jma-47668-2021-07-{day:02d}.html"
        table = BeautifulSoup(source.read_bytes(), "html.parser").find("table", id="tablefix1")
        if table is None:
            raise ValueError(f"{source.name} 未找到日本气象厅逐小时表")
        expected_hour = 1
        for row in table.find_all("tr"):
            values = [cell.get_text(strip=True) for cell in row.find_all(["th", "td"], recursive=False)]
            if len(values) < 4 or not values[0].isdecimal():
                continue
            hour, raw = int(values[0]), values[3]
            if hour != expected_hour or hour > 24:
                raise ValueError(f"{source.name} 小时顺序异常")
            end = datetime(2021, 7, day, tzinfo=JST) + timedelta(hours=hour)
            amount = (0.0 if raw in {"--", "－"} else float(raw)) if re.fullmatch(r"\d+(?:\.\d+)?|--|－", raw) else None
            results.append(
                {
                    "at": end.astimezone(UTC).isoformat(),
                    "start": (end - timedelta(hours=1)).astimezone(UTC).isoformat(),
                    "amount_mm": amount,
                    "raw": raw,
                    "source_url": f"{JMA}{day}&view=",
                }
            )
            expected_hour += 1
        if expected_hour != 25:
            raise ValueError(f"{source.name} 不足 24 条小时读数")
    return results


def section_points(before: np.ndarray, after: np.ndarray, grid: rasterio.Affine, frame: Frame) -> list[dict]:
    sx, sy = SOURCE
    cx, cy = CHANNEL
    distance = np.hypot(cx - sx, cy - sy)
    result = []
    for fraction in np.linspace(0, 1, 111):
        x, y = sx + fraction * (cx - sx), sy + fraction * (cy - sy)
        row, col = rowcol(grid, x, y)
        pre, post = before[row, col], after[row, col]
        pos = frame.position(x, y, float(post) if np.isfinite(post) else frame.height)
        result.append(
            {
                **pos,
                "distance_m": round(float(distance * fraction), 2),
                "before_m": round(float(pre), 2) if np.isfinite(pre) else None,
                "after_m": round(float(post), 2) if np.isfinite(post) else None,
            }
        )
    return result


def step(label: str, tools: list[str], start: float, *, inputs: object, outputs: object) -> dict:
    return {
        "label": label,
        "tools": tools,
        "duration_ms": round(1000 * (perf_counter() - start), 1),
        "input_sample": inputs,
        "output_sample": outputs,
    }


def verify_release(path: Path, version: str) -> None:
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    receipt = json.loads((path / "receipt.json").read_text(encoding="utf-8"))
    if manifest["version"] != version or receipt["version"] != version:
        raise ValueError("清单和回执的版本不一致")
    for artifact in receipt["artifacts"]:
        candidate = (path / artifact["path"]).resolve()
        if not candidate.is_relative_to(path.resolve()) or candidate.stat().st_size != artifact["bytes"]:
            raise ValueError(f"产物大小或路径异常：{artifact['path']}")
        with candidate.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != artifact["sha256"]:
                raise ValueError(f"产物校验和不匹配：{artifact['path']}")


def derive(input_dir: Path, output: Path, pdal: str) -> str:
    started = perf_counter()
    files = originals(input_dir)
    signature = hashlib.sha256(f"{CASE_ID}:{RECIPE}:{BOUNDS}".encode())
    for file in files:
        signature.update(file["sha256"].encode())
    version = signature.hexdigest()[:20]
    output.mkdir(parents=True, exist_ok=True)
    release = output / version
    if not release.exists():
        steps = [step("登记原件与来源", ["hashlib.file_digest", "Path.stat"], started, inputs={"files": len(files)}, outputs=files[:2])]
        with tempfile.TemporaryDirectory(prefix=".izusan-", dir=output) as staging:
            temp = Path(staging)
            assets = temp / "ready"
            assets.mkdir()
            start = perf_counter()
            cropped, clouds = {}, []
            for group, items in (("before", PRE), ("after", (POST,))):
                paths = []
                for key in items:
                    target = temp / f"{key}.las"
                    clouds.append(crop_cloud(input_dir / f"{key}.zip", target, classified_ground=group == "before"))
                    paths.append(target)
                cropped[group] = paths
            steps.append(
                step(
                    "裁切两期实测地面点云",
                    ["zipfile.ZipFile.open", "laspy.open", "numpy.isfinite"],
                    start,
                    inputs={"plane_bounds": BOUNDS, "2019_las_class": 2, "2021_filter": "使用发布方独立 Ground 产品"},
                    outputs=clouds,
                )
            )

            west, south, east, north = BOUNDS
            grid = from_origin(west, north, 1, 1)
            start = perf_counter()
            before = grid_epoch(pdal, cropped["before"], temp / "before.tif")
            after = grid_epoch(pdal, cropped["after"], temp / "after.tif")
            steps.append(
                step(
                    "生成与对齐 1 米裸地高程",
                    ["PDAL writers.gdal", "rasterio.warp.reproject"],
                    start,
                    inputs={
                        "srs": PLANAR_CRS,
                        "axes": "LAS X 为东向，Y 为北向",
                        "nodata": "-9999 → null",
                        "vertical_reference": "日本标高 T.P.",
                        "survey_reference": SURVEY,
                        "flight_dates": FLIGHT_DATES,
                    },
                    outputs={
                        "rows": before.shape[0],
                        "columns": before.shape[1],
                        "before_cells": int(np.isfinite(before).sum()),
                        "after_cells": int(np.isfinite(after).sum()),
                    },
                )
            )
            start = perf_counter()
            impacted = event_mask(input_dir / OUTLINE, grid, before.shape)
            difference, checks = compare(before, after, impacted)
            checks.update(verify_independent_survey(input_dir / CROSSCHECK, after, impacted, grid))
            checks["threshold_m"] = max(checks["threshold_m"], float(np.ceil(checks["independent_p95_absolute_m"] * 10)) / 10)
            checks["meaningful_cells"] = int((np.abs(difference) > checks["threshold_m"]).sum())
            steps.append(
                step(
                    "核对稳定地面并计算高程差",
                    ["rasterio.features.rasterize", "scipy.ndimage.binary_dilation", "numpy.percentile", "numpy.subtract"],
                    start,
                    inputs={
                        "stable_ground": "边界外 30 m、双期坡度均不超过 0.15、以 32 m 棋盘分为参考组和留出组",
                        "difference_scope": "国土地理院崩塌与堆积解译范围内，同时具有双期测量的格点",
                        "extent_source": GSI,
                        "independent_survey": "东日独立无人机 1 m 格网，仅用于交叉核验",
                        "offset_adjustment": "系统偏差通过门禁，保留原始高程",
                    },
                    outputs=checks,
                )
            )
            start = perf_counter()
            rain = rain_samples(input_dir)
            steps.append(
                step(
                    "解析网代站小时雨量",
                    ["BeautifulSoup.find_all", "datetime.astimezone"],
                    start,
                    inputs={"station": "JMA 47668", "timezone": "Asia/Tokyo"},
                    outputs={"hours": len(rain), "missing": sum(item["amount_mm"] is None for item in rain), "sample": rain[:2]},
                )
            )

            start = perf_counter()
            frame = Frame.from_grid((west + east) / 2, (south + north) / 2, float(np.nanmedian(after)), input_dir / GEOID)
            threshold = float(checks["threshold_m"])
            colors = palette(after)
            counts = {
                "before": write_tiles(assets / "before", before, palette(before), grid, frame),
                "after": write_tiles(assets / "after", after, colors, grid, frame),
                "difference": write_tiles(
                    assets / "difference",
                    after,
                    palette(after, difference, threshold),
                    grid,
                    frame,
                ),
            }
            write_samples(assets / "samples", before, after, difference, grid, frame, threshold)
            steps.append(
                step(
                    "烘焙三维瓦片、剖面与可拾取格点",
                    ["pyproj.Transformer", "trimesh.Trimesh.export", "PIL.Image.save"],
                    start,
                    inputs={"strides_m": [4, 1], "render_height": "T.P. + GSIGEO2011 → ECEF", "anchor_height": frame.ellipsoid_height},
                    outputs=counts,
                )
            )

            start = perf_counter()
            context, context_transform = context_grid(input_dir)
            context_colors = context_palette(context)
            base_layers = {
                key: write_context_tiles(assets / key / "context", context, context_colors, context_transform, surveyed, grid, frame)
                for key, surveyed in (("before", before), ("after", after), ("difference", after))
            }
            preview(assets / "preview.webp", after, colors, grid, context_colors, context_transform)
            steps.append(
                step(
                    "制作周边参考地形",
                    ["PIL.Image.open", "rasterio.warp.reproject", "numpy.minimum.at", "trimesh.Trimesh.export"],
                    start,
                    inputs={
                        "source": DEM_CATALOG,
                        "description": "地理院 DEM5A 参考地形，重采样为 20 米，仅用于空间定位。",
                        "overlap_policy": "重叠处的参考渲染面置于测量面下方，1 米取样与高程差分继续使用原测量值。",
                    },
                    outputs=base_layers,
                )
            )

            def preset(key: str, label: str, x: float, y: float, altitude: float, distance: int, heading: int) -> dict:
                return {
                    "id": key,
                    "label": label,
                    "target": frame.position(x, y, altitude),
                    "heading": heading,
                    "pitch": -51,
                    "range_m": distance,
                }

            longitudes, latitudes = TO_LONLAT.transform([west, west, east, east], [south, north, south, north])
            report_ref = {"dataset_id": DATASET_ID, "version": version}
            manifest = {
                "id": CASE_ID,
                "version": version,
                "event_at": datetime(2021, 7, 3, 10, 30, tzinfo=JST).astimezone(UTC).isoformat(),
                "timezone": "Asia/Tokyo",
                "bounds": [min(longitudes), min(latitudes), max(longitudes), max(latitudes)],
                "anchor": {"lon": frame.lon, "lat": frame.lat, "height_m": frame.ellipsoid_height},
                "preview": "preview.webp",
                "presets": [
                    preset("overview", "源头与沟道全景", 52327, -97464, 280, 1050, 318),
                    preset("source", "滑塌源头", *SOURCE, 360, 340, 315),
                    preset("channel", "沟道近景", *CHANNEL, 176, 390, 325),
                ],
                "epochs": {
                    "before": {
                        "label": "灾前地表",
                        "captured_at": "2019-11-29 / 2019-12-11 航测",
                        "model": "before/tileset.json",
                        "context_model": "before/context/tileset.json",
                    },
                    "after": {
                        "label": "灾后地表",
                        "captured_at": "2021-07-05 至 2021-07-06",
                        "model": "after/tileset.json",
                        "context_model": "after/context/tileset.json",
                    },
                    "difference": {
                        "label": "灾后减灾前",
                        "model": "difference/tileset.json",
                        "context_model": "difference/context/tileset.json",
                    },
                },
                "context": {
                    "label": "周边参考地形",
                    "source_url": DEM_CATALOG,
                    "resolution_m": CONTEXT_RESOLUTION,
                    "attribution": DEM_ATTRIBUTION,
                },
                "sample_grid": {"url": "samples/index.json"},
                "profile": {"label": "滑塌源头至邻近沟道 · 直线剖面", "points": section_points(before, after, grid, frame)},
                "rain": {
                    "station": "网代站 · JMA 47668",
                    "source_url": f"{JMA}3&view=",
                    "interval_minutes": 60,
                    "samples": rain,
                    "lon": JMA_COORDINATES[0],
                    "lat": JMA_COORDINATES[1],
                },
                "receipt": report_ref,
                "quality": checks,
            }
            artifacts = []
            for path in sorted(assets.rglob("*")):
                if path.is_file():
                    with path.open("rb") as handle:
                        artifacts.append(
                            {
                                "path": path.relative_to(assets).as_posix(),
                                "bytes": path.stat().st_size,
                                "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
                            }
                        )
            dump(assets / "manifest.json", manifest)
            dump(
                assets / "receipt.json",
                {
                    "version": version,
                    "executed_at": datetime.now(UTC).isoformat(),
                    "originals": files,
                    "steps": steps,
                    "artifacts": artifacts,
                    "quality": checks,
                    "kept": sum(int(item["kept"]) for item in clouds),
                    "rejected": sum(int(item["invalid"]) + int(item["non_ground"]) for item in clouds),
                    "missing": int(before.size - int(checks["common_cells"])),
                },
            )
            verify_release(assets, version)
            assets.rename(release)
    else:
        verify_release(release, version)
    # Update the reader's pointer only after the immutable directory is complete.
    with tempfile.NamedTemporaryFile(dir=output, suffix=".json", mode="w", encoding="utf-8", delete=False) as handle:
        json.dump({"version": version}, handle)
        pointer = Path(handle.name)
    pointer.replace(output / "current.json")
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Directory of official original archives and station HTML")
    parser.add_argument("--fetch", action="store_true", help="Download missing official files before processing")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "data/cases" / CASE_ID)
    parser.add_argument("--pdal", default=shutil.which("pdal") or "pdal")
    args = parser.parse_args()
    if args.fetch:
        fetch_originals(args.input)
    print(derive(args.input.resolve(), args.output.resolve(), args.pdal))


if __name__ == "__main__":
    main()
