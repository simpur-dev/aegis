"""Export aligned Izusan height grids as self-contained, georeferenced 3D Tiles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import pi
from pathlib import Path

import numpy as np
import rasterio
import trimesh
from PIL import Image
from pyproj import Transformer
from rasterio.transform import Affine, from_origin
from rasterio.warp import Resampling, reproject
from scipy.ndimage import distance_transform_edt

PLANAR_CRS = "EPSG:6676"
TO_LONLAT = Transformer.from_crs(PLANAR_CRS, 4326, always_xy=True)
TO_ECEF = Transformer.from_crs(4979, 4978, always_xy=True)
BLOCK = 128
SKY = (13, 25, 37)
CONTEXT_BOUNDS = (51372, -98344, 53332, -96584)
CONTEXT_RESOLUTION = 20
DEM_ZOOM = 15
DEM_TILE_X = range(29041, 29044)
DEM_TILE_Y = range(12965, 12967)
DEM_CATALOG = "https://maps.gsi.go.jp/development/ichiran.html#dem"
DEM_ATTRIBUTION = "日本国土地理院 · 地理院标高瓦片 DEM5A（加工）"


def context_sources() -> list[tuple[str, str, str, str]]:
    return [
        (
            f"gsi-dem5a-{DEM_ZOOM}-{x}-{y}.png",
            f"https://cyberjapandata.gsi.go.jp/xyz/dem5a_png/{DEM_ZOOM}/{x}/{y}.png",
            DEM_CATALOG,
            "日本国土地理院内容利用规约 · 标注出处及加工",
        )
        for x in DEM_TILE_X
        for y in DEM_TILE_Y
    ]


def context_grid(folder: Path) -> tuple[np.ndarray, Affine]:
    """Decode GSI's signed centimetre RGB raster and reproject its mosaic."""
    tile_size = 256
    max_coordinate = pi * 6_378_137
    pixel_m = 2 * max_coordinate / (2**DEM_ZOOM * tile_size)
    mosaic = np.full((tile_size * len(DEM_TILE_Y), tile_size * len(DEM_TILE_X)), np.nan, dtype=np.float32)
    for x in DEM_TILE_X:
        for y in DEM_TILE_Y:
            path = folder / f"gsi-dem5a-{DEM_ZOOM}-{x}-{y}.png"
            with Image.open(path) as tile:
                if tile.size != (tile_size, tile_size):
                    raise ValueError(f"地理院标高瓦片尺寸无效：{path.name}")
                pixels = np.asarray(tile.convert("RGB"), dtype=np.int32)
            signed = pixels[:, :, 0] * 65536 + pixels[:, :, 1] * 256 + pixels[:, :, 2]
            heights = np.where(signed > 2**23, signed - 2**24, signed) * 0.01
            start_y, start_x = (y - DEM_TILE_Y.start) * tile_size, (x - DEM_TILE_X.start) * tile_size
            mosaic[start_y : start_y + tile_size, start_x : start_x + tile_size] = np.where(signed == 2**23, np.nan, heights)
    mosaic_grid = from_origin(
        DEM_TILE_X.start * tile_size * pixel_m - max_coordinate,
        max_coordinate - DEM_TILE_Y.start * tile_size * pixel_m,
        pixel_m,
        pixel_m,
    )
    west, south, east, north = CONTEXT_BOUNDS
    grid = from_origin(west, north, CONTEXT_RESOLUTION, CONTEXT_RESOLUTION)
    heights = np.full(((north - south) // CONTEXT_RESOLUTION, (east - west) // CONTEXT_RESOLUTION), np.nan, dtype=np.float32)
    reproject(
        mosaic,
        heights,
        src_transform=mosaic_grid,
        src_crs="EPSG:3857",
        src_nodata=np.nan,
        dst_transform=grid,
        dst_crs=PLANAR_CRS,
        dst_nodata=np.nan,
        resampling=Resampling.bilinear,
    )
    if np.isfinite(heights).sum() < heights.size * 0.9:
        raise ValueError("热海周边的地理院标高瓦片覆盖不足")
    return heights, grid


def context_palette(height: np.ndarray) -> np.ndarray:
    valid = np.isfinite(height)
    nearest = distance_transform_edt(~valid, return_distances=False, return_indices=True)
    height = height[tuple(nearest)]
    north, east = np.gradient(height, CONTEXT_RESOLUTION)
    shade = np.clip((0.72 + 0.56 * north - 0.42 * east) / np.sqrt(1 + east**2 + north**2), 0.26, 1)
    low, high = np.percentile(height, [5, 95])
    elevation = np.clip((height - low) / max(high - low, 1), 0, 1)
    low_color, high_color = np.array([41, 69, 85]), np.array([91, 114, 125])
    color = (low_color + (high_color - low_color) * elevation[..., None]) * (0.58 + shade[..., None] * 0.57)
    edge = np.clip(distance_transform_edt(np.pad(valid, 1))[1:-1, 1:-1] / 9, 0, 1)
    weight = (edge**2 * (3 - 2 * edge))[..., None]
    rgb = np.rint(SKY * (1 - weight) + color * weight).astype(np.uint8)
    return np.dstack((rgb, np.full(height.shape, 255, dtype=np.uint8)))


def dump(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf-8",
        newline="\n",
    )


@dataclass(frozen=True)
class Frame:
    """Meters in the shared survey grid, with T.P. heights and a GSIGEO2011 display transform."""

    x: float
    y: float
    height: float
    lon: float
    lat: float
    ellipsoid_height: float
    matrix: np.ndarray

    @classmethod
    def from_grid(cls, x: float, y: float, height: float, geoid_path: Path) -> Frame:
        lon, lat = TO_LONLAT.transform(x, y)
        with rasterio.open(geoid_path) as geoid:
            column, row = (~geoid.transform) * (lon, lat)
            # Affine returns column then row. Interpolate at pixel centers.
            column, row = column - 0.5, row - 0.5
            left, top = int(np.floor(column)), int(np.floor(row))
            pixels = geoid.read(1, window=((top, top + 2), (left, left + 2)), masked=True)
            if pixels.shape != (2, 2) or np.ma.getmaskarray(pixels).any():
                raise ValueError("GSIGEO2011 网格未覆盖案例原点")
            fx, fy = column - left, row - top
            separation = float(
                (1 - fy) * ((1 - fx) * pixels[0, 0] + fx * pixels[0, 1]) + fy * ((1 - fx) * pixels[1, 0] + fx * pixels[1, 1])
            )
        if not np.isfinite(separation):
            raise ValueError("GSIGEO2011 大地水准面分离值无效")
        ellipsoid_height = height + separation
        origin = np.array(TO_ECEF.transform(lon, lat, ellipsoid_height))
        transform = np.eye(4)
        transform[:3, 3] = origin
        for axis, offset in enumerate(((1, 0, 0), (0, 1, 0), (0, 0, 1))):
            east, north, up = offset
            xy = TO_LONLAT.transform(x + east, y + north)
            transform[:3, axis] = np.array(TO_ECEF.transform(*xy, ellipsoid_height + up)) - origin
        return cls(x, y, height, lon, lat, ellipsoid_height, transform)

    def position(self, x: float, y: float, height: float) -> dict[str, float]:
        lon, lat = TO_LONLAT.transform(x, y)
        return {"lon": float(lon), "lat": float(lat), "height_m": float(height - self.height + self.ellipsoid_height)}


def palette(height: np.ndarray, delta: np.ndarray | None = None, threshold: float = 0) -> np.ndarray:
    if not np.isfinite(height).any():
        raise ValueError("没有可渲染的有效格点")
    nearest = distance_transform_edt(~np.isfinite(height), return_distances=False, return_indices=True)
    filled = height[tuple(nearest)]
    north, east = np.gradient(filled)
    shade = np.clip((0.82 + 0.54 * north - 0.37 * east) / np.sqrt(1 + east**2 + north**2), 0.14, 1)
    low, high = np.percentile(filled, [4, 98])
    elevation = np.clip((filled - low) / max(high - low, 1), 0, 1)
    stops = np.array([[102, 126, 95], [129, 143, 103], [164, 155, 118], [198, 177, 144]])
    rgb = np.stack([np.interp(elevation, [0, 0.33, 0.7, 1], stops[:, i]) for i in range(3)], axis=2)
    if delta is not None:
        strength = np.clip((np.abs(np.nan_to_num(delta)) - threshold) / 10, 0, 1)
        color = np.where((delta < 0)[..., None], [213, 82, 64], [57, 171, 197])
        neutral = np.array([113, 139, 144])
        change = neutral * (1 - strength[..., None]) + color * strength[..., None]
        # Keep the measured post-event surface as geographic context. Only
        # the verified paired cells participate in the colored change layer.
        rgb = np.where(np.isfinite(delta)[..., None], change, [142, 157, 150])
    rgba = np.empty((*height.shape, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.clip(rgb * (0.62 + shade[..., None] * 0.46), 0, 255)
    rgba[:, :, 3] = 255
    return rgba


def assign_baked_material(tree: dict) -> None:
    # The vertex colors already include illumination from the DEM slope.
    tree.setdefault("extensionsUsed", []).append("KHR_materials_unlit")
    tree["materials"] = [{"extensions": {"KHR_materials_unlit": {}}}]
    for mesh in tree["meshes"]:
        for primitive in mesh["primitives"]:
            primitive["material"] = 0


def export_tile(
    path: Path,
    height: np.ndarray,
    color: np.ndarray,
    grid: Affine,
    frame: Frame,
    rows: np.ndarray,
    cols: np.ndarray,
) -> dict[str, list[float]] | None:
    z = height[np.ix_(rows, cols)]
    col, row = np.meshgrid(cols, rows)
    x = grid.c + (col + 0.5) * grid.a - frame.x
    y = grid.f + (row + 0.5) * grid.e - frame.y
    indices = np.arange(z.size).reshape(z.shape)
    # Raster rows run north to south. Wind every triangle toward the sky.
    a = indices[:-1, :-1].ravel()
    b = indices[:-1, 1:].ravel()
    c = indices[1:, :-1].ravel()
    d = indices[1:, 1:].ravel()
    faces = np.vstack((np.column_stack((a, c, b)), np.column_stack((b, c, d))))
    faces = faces[np.isfinite(z.ravel())[faces].all(axis=1)]
    if not len(faces):
        return None
    used, inverses = np.unique(faces, return_inverse=True)
    e, n, h = x.ravel()[used], y.ravel()[used], z.ravel()[used] - frame.height
    vertex_colors = color[np.ix_(rows, cols)].reshape(-1, 4)[used]
    srgb = vertex_colors[:, :3] / 255.0
    linear = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    vertex_colors[:, :3] = np.rint(linear * 255).astype(np.uint8)
    # 3D Tiles transforms glTF y-up into the tile's z-up coordinates.
    mesh = trimesh.Trimesh(
        vertices=np.column_stack((e, h, -n)),
        faces=inverses.reshape(-1, 3),
        vertex_colors=vertex_colors,
        process=False,
    )
    path.write_bytes(mesh.export(file_type="glb", tree_postprocessor=assign_baked_material))
    center = [(float(v.min()) + float(v.max())) / 2 for v in (e, n, h)]
    half = [max(0.25, (float(v.max()) - float(v.min())) / 2) for v in (e, n, h)]
    return {"box": [*center, half[0], 0, 0, 0, half[1], 0, 0, 0, half[2]]}


def grid_indices(start: int, stop: int, stride: int) -> np.ndarray:
    return np.append(np.arange(start, stop, stride), stop)


def write_context_tiles(
    path: Path,
    height: np.ndarray,
    color: np.ndarray,
    grid: Affine,
    measured: np.ndarray,
    measured_grid: Affine,
    frame: Frame,
) -> dict[str, int | float]:
    # Mesh vertices are raster centres. Find the quadrangle containing each
    # measured point, then cap all four of its corners below the local minimum.
    # This keeps either triangle of the reference below all measured points.
    row, column = np.nonzero(np.isfinite(measured))
    x = measured_grid.c + (column + 0.5) * measured_grid.a
    y = measured_grid.f + (row + 0.5) * measured_grid.e
    face_column = np.floor((x - grid.c) / grid.a - 0.5).astype(int)
    face_row = np.floor((y - grid.f) / grid.e - 0.5).astype(int)
    if (
        (face_row < 0).any()
        or (face_row >= height.shape[0] - 1).any()
        or (face_column < 0).any()
        or (face_column >= height.shape[1] - 1).any()
    ):
        raise ValueError("周边参考地形没有完全覆盖案例测量面")
    floor = np.full((height.shape[0] - 1, height.shape[1] - 1), np.inf, dtype=np.float32)
    np.minimum.at(floor, (face_row, face_column), measured[row, column] - 1.25)
    ceiling = np.full_like(height, np.inf)
    for r in range(2):
        for c in range(2):
            corners = ceiling[r : r + floor.shape[0], c : c + floor.shape[1]]
            np.minimum(corners, floor, out=corners)
    surface = np.minimum(height, ceiling)
    path.mkdir()
    mesh = path / "ground.glb"
    box = export_tile(mesh, surface, color, grid, frame, np.arange(height.shape[0]), np.arange(height.shape[1]))
    if box is None or mesh.stat().st_size > 450 * 1024:
        raise ValueError("周边参考地形为空或超出资源预算")
    dump(
        path / "tileset.json",
        {
            "asset": {"version": "1.1"},
            "geometricError": 256,
            "root": {
                "transform": frame.matrix.flatten(order="F").tolist(),
                "boundingVolume": box,
                "geometricError": 0,
                "refine": "REPLACE",
                "content": {"uri": mesh.name},
            },
        },
    )
    return {
        "resolution_m": CONTEXT_RESOLUTION,
        "valid_cells": int(np.isfinite(height).sum()),
        "lowered_display_cells": int((surface < height).sum()),
        "mesh_bytes": mesh.stat().st_size,
    }


def write_tiles(
    path: Path,
    height: np.ndarray,
    color: np.ndarray,
    grid: Affine,
    frame: Frame,
) -> dict[str, int]:
    path.mkdir()
    row_end, col_end = np.subtract(height.shape, 1)
    coarse = path / "coarse.glb"
    box = export_tile(coarse, height, color, grid, frame, grid_indices(0, row_end, 4), grid_indices(0, col_end, 4))
    if box is None:
        raise ValueError(f"{path.name} 缺少有效粗网格")
    children = []
    for row in range(0, row_end, BLOCK):
        for col in range(0, col_end, BLOCK):
            tile = f"r{row}-c{col}.glb"
            bounds = export_tile(
                path / tile,
                height,
                color,
                grid,
                frame,
                grid_indices(row, min(row + BLOCK, row_end), 1),
                grid_indices(col, min(col + BLOCK, col_end), 1),
            )
            if bounds is not None:
                children.append({"boundingVolume": bounds, "geometricError": 0, "content": {"uri": tile}})
    # The coarse mesh can miss local extrema. Enclose the full-resolution children.
    volumes = np.array([box["box"], *(child["boundingVolume"]["box"] for child in children)])
    centers, halves = volumes[:, :3], volumes[:, [3, 7, 11]]
    lo, hi = (centers - halves).min(axis=0), (centers + halves).max(axis=0)
    cx, cy, cz = ((lo + hi) / 2).tolist()
    dx, dy, dz = ((hi - lo) / 2).tolist()
    root = {
        "transform": frame.matrix.flatten(order="F").tolist(),
        "boundingVolume": {"box": [cx, cy, cz, dx, 0, 0, 0, dy, 0, 0, 0, dz]},
        "geometricError": 8,
        "refine": "REPLACE",
        "content": {"uri": coarse.name},
        "children": children,
    }
    # The document error represents omitting the tileset entirely. The smaller
    # root error represents refining the visible 4 m mesh to its 1 m children.
    dump(path / "tileset.json", {"asset": {"version": "1.1"}, "geometricError": 128, "root": root})
    return {"tiles": 1 + len(children), "coarse_bytes": coarse.stat().st_size}


def json_values(grid: np.ndarray) -> list[float | None]:
    return [round(float(value), 2) if np.isfinite(value) else None for value in grid.ravel()]


def write_samples(
    path: Path, before: np.ndarray, after: np.ndarray, difference: np.ndarray, grid: Affine, frame: Frame, threshold: float
) -> None:
    path.mkdir()
    rows, cols = before.shape
    dump(
        path / "index.json",
        {
            "columns": cols,
            "rows": rows,
            "origin_x": grid.c + 0.5 - frame.x,
            "origin_y": grid.f - rows + 0.5 - frame.y,
            "step_m": 1,
            "block_size": BLOCK,
            "ecef_to_local": np.linalg.inv(frame.matrix).flatten(order="F").tolist(),
            "threshold_m": threshold,
        },
    )
    # Sample addressing starts at the southwest corner, unlike the source rasters.
    pre, post, delta = before[::-1], after[::-1], difference[::-1]
    for y in range(0, rows, BLOCK):
        for x in range(0, cols, BLOCK):
            window = np.s_[y : y + BLOCK, x : x + BLOCK]
            sample = pre[window]
            dump(
                path / f"{x // BLOCK}-{y // BLOCK}.json",
                {
                    "width": sample.shape[1],
                    "height": sample.shape[0],
                    "before_m": json_values(sample),
                    "after_m": json_values(post[window]),
                    "difference_m": json_values(delta[window]),
                },
            )


def preview(
    path: Path,
    height: np.ndarray,
    colors: np.ndarray,
    grid: Affine,
    reference: np.ndarray,
    reference_grid: Affine,
) -> None:
    rgb = np.empty((*height.shape, 3), dtype=np.uint8)
    for channel, background in enumerate(SKY):
        reproject(
            reference[:, :, channel],
            rgb[:, :, channel],
            src_crs=PLANAR_CRS,
            src_transform=reference_grid,
            dst_crs=PLANAR_CRS,
            dst_transform=grid,
            dst_nodata=background,
            resampling=Resampling.bilinear,
        )
    valid = np.isfinite(height)
    rgb[valid] = colors[valid, :3]
    image = Image.fromarray(rgb)
    image.thumbnail((800, 620))
    image.save(path, quality=82, method=6)
