"""Independently compare every terrain post in the registered 8 km windows with raw HGT bytes.

Usage (backend, PYTHONPATH=src): python scripts/verify_terrain_windows.py --out <new JSON report>.
No downloads or database writes. A repeated boundary is checked against *each* contributing file.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sqlite3
import struct
from contextlib import closing
from pathlib import Path

from aegis.agents.hazards import terrain_catalog as catalog
from aegis.agents.hazards.data_agent.tools.live_precipitation import load_points
from aegis.agents.hazards.data_agent.tools.request_area import resolve_study_area
from aegis.agents.hazards.offline_assets import INDEX, cached_dem, dem_sources
from aegis.services.runs import evidence


def check(db: sqlite3.Connection, name: str, tiles: dict) -> dict:
    point = resolve_study_area(name, allow_online=False)
    lat, lon = point.center_latitude, point.center_longitude
    if lat is None or lon is None:
        raise ValueError(name)
    sources = dem_sources(db, lat, lon, 8, tiles)
    sub = cached_dem(lat, lon, 8, sources=sources)
    # Independent reader: original byte offsets and inclusive native posts, no DemGrid/crop.
    dy = 8 / 111
    dx = dy / math.cos(math.radians(lat))
    west, east = round(3600 * (lon - dx)), round(3600 * (lon + dx))
    north, south = round(3600 * (lat + dy)), round(3600 * (lat - dy))
    if (sub.width, sub.height) != (east - west + 1, north - south + 1) or sub.clipped:
        raise ValueError(f"{name} 覆盖不完整")
    visits = 0
    used = {}
    for y in range(math.floor(lat - dy), math.ceil(lat + dy)):
        for x in range(math.floor(lon - dx), math.ceil(lon + dx)):
            tile = f"N{y:02d}E{x:03d}"
            file = catalog.tile_path(tile) if tile in tiles else INDEX.parent.parent / "terrain/dem_cache" / (tile + ".hgt.gz")
            with file.open("rb") as f:
                used[tile] = hashlib.file_digest(f, "sha256").hexdigest()
            if used[tile] != sources[tile]["sha256"]:
                raise ValueError(f"{name} {tile} 摘要不一致")
            with gzip.open(file, "rb") as f:
                data = f.read(3601**2 * 2 + 1)
            if len(data) != 3601**2 * 2:
                raise ValueError(tile)
            start = max(west, x * 3600)
            n = min(east, (x + 1) * 3600) - start + 1
            for latitude in range(max(south, y * 3600), min(north, (y + 1) * 3600) + 1):
                offset = 3601 * ((y + 1) * 3600 - latitude) + start - x * 3600
                raw = struct.unpack_from(f">{n}h", data, 2 * offset)
                index = (north - latitude) * sub.width + start - west
                if tuple(sub.values[index : index + n]) != raw:
                    raise ValueError(f"{name} 的 {tile} 原始读数不匹配")
                visits += n
    if visits != len(sub.values) + sub.mosaic["duplicate_posts"] or sub.mosaic["valid"] != len(sub.values):
        raise ValueError(f"{name} 样本数量不符")
    return {
        "name": name,
        "center": [lon, lat],
        "files": used,
        "native_reads": visits,
        "checked": len(sub.values),
        "range_m": [min(sub.values), max(sub.values)],
        "mosaic": sub.mosaic,
    }


def verify() -> dict:
    version = evidence.input_version("terrain")
    supplement, tiles = catalog.active()
    if not version or not tiles:
        raise ValueError("需要已登记的研究版本与高程补充包")
    with closing(sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)) as db:
        rows = [check(db, point["name"], tiles) for point in load_points()]
    if not rows or version != evidence.input_version("terrain"):
        raise ValueError("研究中心清单为空或核验期间数据版本更改")
    return {
        "version": version,
        "base": evidence.input_version(),
        "supplement": supplement,
        "checked": sum(r["checked"] for r in rows),
        "native_reads": sum(r["native_reads"] for r in rows),
        "files": len({k for r in rows for k in r["files"]}),
        "windows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    target = parser.parse_args().out
    results = verify()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print({k: v for k, v in results.items() if k != "windows"})
