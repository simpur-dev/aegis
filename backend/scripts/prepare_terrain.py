"""Publish the pinned, public Skadi supplement after validating all native grids and study windows.

Run from backend with PYTHONPATH=src. Downloads require --download. No writes to dem_cache or research_v1.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import tempfile
import urllib.request
from pathlib import Path

from aegis.agents.hazards import terrain_catalog as catalog
from aegis.agents.hazards.data_agent.tools import terrain_dem as dem


def acquire(name: str, row: dict, download: bool) -> None:
    target = catalog.tile_path(name)
    staging = catalog.DIRECTORY / "staging"
    staging.mkdir(exist_ok=True, parents=True)
    candidate = staging / target.name
    if not target.is_file() and not candidate.is_file():
        if not download:
            raise FileNotFoundError(f"缺少 {name}，请使用 --download 下载")
        with tempfile.TemporaryDirectory(dir=staging) as tmp:
            partial = Path(tmp) / target.name
            with urllib.request.urlopen(dem.tile_url(name), timeout=120) as response:
                raw = response.read(row["bytes"] + 1)
            if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError(f"下载内容与登记版不符：{name}")
            partial.write_bytes(raw)
            partial.rename(candidate)
    path = target if target.exists() else candidate
    grid = dem.load_grid(catalog.tile_info(name, path, row))
    if not any(v > dem.VOID_THRESHOLD for v in grid.values):
        raise ValueError(f"全片无有效值：{name}")
    if path != target:
        target.parent.mkdir(parents=True, exist_ok=True)
        path.rename(target)


def publish(download: bool) -> None:
    from aegis.services.runs import evidence

    raw = catalog.LOCK.read_bytes()
    tiles = catalog.locked_tiles(raw)
    base, registry = evidence._registry()
    for name, row in tiles.items():
        if f"backend/data/terrain/dem_cache/{name}.hgt.gz" in registry["sources"]:
            raise ValueError(f"补充清单与已有原件重复：{name}")
        acquire(name, row, download)
    check_windows(tiles)
    if base != evidence.input_version() or catalog.LOCK.read_bytes() != raw:
        raise ValueError("发布期间基础数据或补充清单发生变化")
    dest = catalog.DIRECTORY / catalog.ARTIFACT
    if dest.exists() and dest.read_bytes() != raw:
        raise ValueError("存在其他补充版本，未覆盖")
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=catalog.DIRECTORY) as temp:
            path = Path(temp) / dest.name
            path.write_bytes(raw)
            os.replace(path, dest)
    print(f"高程补充包：{len(tiles)} 张，{sum(t['bytes'] for t in tiles.values())} 字节，清单 SHA-256 {hashlib.sha256(raw).hexdigest()}")


def check_windows(tiles: dict) -> None:
    import sqlite3
    from contextlib import closing

    from aegis.agents.hazards.data_agent.tools.live_precipitation import load_points
    from aegis.agents.hazards.data_agent.tools.request_area import resolve_study_area
    from aegis.agents.hazards.offline_assets import INDEX, cached_dem, dem_sources

    points = load_points()
    if not points:
        raise ValueError("研究中心清单为空")
    with closing(sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)) as db:
        for row in points:
            area = resolve_study_area(row["name"], allow_online=False)
            lat, lon = area.center_latitude, area.center_longitude
            if lat is None or lon is None:
                raise ValueError(f"{row['name']} 未能离线定位")
            sources = dem_sources(db, lat, lon, 8, tiles)
            sub = cached_dem(lat, lon, 8, sources=sources)
            audit = sub.mosaic
            if sub.clipped or audit["uncovered"] or audit["void"]:
                raise ValueError(f"{row['name']} 的研究窗口仍有缺口")
            print(row["name"], ",".join(audit["tiles"]), audit["valid"], audit["duplicate_posts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="从 AWS 下载本地缺失的登记瓦片")
    publish(parser.parse_args().download)
