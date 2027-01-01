"""县域驻地周边地形摘要：真实 SRTM 1 角秒高程瓦片 → 区域风险简报的地形参考。

**取数来源**：Mapzen Terrain Tiles / Skadi（AWS Open Data，1 角秒约 30 m，`.hgt.gz`）。
本地只读两处：`backend/data/terrain/dem_cache/`（既有缓存）与 `backend/data/terrain/dem_supplement/tiles/`
（`scripts/terrain_skadi.json` 登记哈希的补充瓦片，经 `terrain_catalog.active()` 校验清单）。

**统计口径**：以县区行政中心点（`precip/county_points.json`，DataV 行政中心，不是县域面平均）
为圆心、半径 8 km 的窗口；坡度用共享的 Horn 3×3 差分（度）；窗口内全部有效格点参与统计，
空洞不插值、不补 0。它描述的是**驻地周边**，不是全县范围，也不能替代现场勘测。

用法（在 backend/ 下运行）：
    uv run python scripts/build_region_terrain.py
    uv run python scripts/build_region_terrain.py --only 540121 540424
    uv run python scripts/build_region_terrain.py --out /tmp/county_terrain.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/src"))

from aegis.agents.hazards import terrain_catalog  # noqa: E402
from aegis.agents.hazards.data_agent.tools import terrain_analysis as ta  # noqa: E402
from aegis.agents.hazards.data_agent.tools import terrain_dem as dem  # noqa: E402

DEFAULT_POINTS = ROOT / "backend/data/precip/county_points.json"
DEFAULT_CACHE = ROOT / "backend/data/terrain/dem_cache"
DEFAULT_OUT = ROOT / "backend/data/overview/county_terrain.json"
SCHEMA = "aegis.overview.county_terrain.v1"
DEFAULT_RADIUS_KM = 8.0
METHOD = "Horn 3×3 坡度（度）；1 角秒（约 30 m）格网；窗口内全部有效格点参与统计，空洞不插值。"


def _tile_info(name: str, cache_dir: Path, supplement: dict) -> dem.TileInfo:
    if name in supplement:
        return terrain_catalog.tile_info(name, terrain_catalog.tile_path(name), supplement[name])
    path = cache_dir / f"{name}.hgt.gz"
    if not path.is_file():
        raise dem.DemError(f"缺少高程瓦片：{name}")
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    fetched = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat()
    return dem.TileInfo(name, path, dem.tile_url(name), fetched, True, stat.st_size, digest)


def _attribution() -> str:
    manifest = ROOT / "backend/data/terrain/dem_supplement/terrain-supplement.json"
    if not manifest.is_file():
        return ""
    try:
        return str(json.loads(manifest.read_text(encoding="utf-8")).get("attribution") or "")
    except (OSError, ValueError):
        return ""


def summarize(latitude: float, longitude: float, radius_km: float, cache_dir: Path, supplement: dict) -> dict:
    tiles = dem.window_tiles(latitude, longitude, radius_km)
    grids = [dem.load_grid(_tile_info(name, cache_dir, supplement)) for name in sorted(tiles)]
    sub = dem.mosaic(grids, latitude, longitude, radius_km)
    base = ta.base_stats(sub)
    slopes, _aspects, slope_stats = ta.slope_aspect(sub)
    bands = ta.slope_bands(slopes)
    elevation = base.get("elevation_m")
    ratios = bands.get("ratios")
    if elevation is None or slope_stats.get("mean_deg") is None or ratios is None:
        raise dem.DemError("地形窗口没有可用坡度样本")
    return {
        "center": {"latitude": latitude, "longitude": longitude},
        "radius_km": radius_km,
        "tiles": sorted(tiles),
        "elevation_m": {
            "min": elevation["min"],
            "max": elevation["max"],
            "mean": elevation["mean"],
            "median": elevation["median"],
        },
        "slope_deg": {
            "mean_deg": slope_stats["mean_deg"],
            "median_deg": slope_stats["median_deg"],
            "p90_deg": slope_stats["p90_deg"],
            "max_deg": slope_stats["max_deg"],
        },
        "slope_bands": {
            "lt15": ratios["lt15"],
            "b15_30": ratios["15_30"],
            "b30_45": ratios["30_45"],
            "ge45": ratios["ge45"],
        },
        "valid_cells": base["valid_cells"],
        "missing_cells": base["missing_cells"],
        "slope_cells": slope_stats["valid_cells"],
    }


def build(points_path: Path, cache_dir: Path, radius_km: float, only: set[str] | None = None) -> tuple[dict, list[str]]:
    _manifest_sha, supplement = terrain_catalog.active()
    raw = json.loads(points_path.read_text(encoding="utf-8"))
    points = [row for row in raw["points"] if only is None or row["adcode"] in only]
    if not points:
        raise ValueError("没有可生成的县区")
    counties: dict[str, dict] = {}
    failures: list[str] = []
    for row in points:
        code = row["adcode"]
        try:
            entry = summarize(float(row["latitude"]), float(row["longitude"]), radius_km, cache_dir, supplement)
        except (dem.DemError, OSError, ValueError, KeyError, TypeError) as exc:
            failures.append(f"{code} {row.get('name', '')}: {exc}")
            continue
        counties[code] = entry
        print(
            f"{code} {row['name']}: 海拔 {entry['elevation_m']['min']}–{entry['elevation_m']['max']} m，"
            f"平均坡度 {entry['slope_deg']['mean_deg']}°，有效格 {entry['valid_cells']}",
            file=sys.stderr,
        )
    document = {
        "schema": SCHEMA,
        "source": dem.SOURCE_NAME,
        "attribution": _attribution(),
        "method": METHOD,
        "window": f"以县域行政中心点为圆心、半径 {radius_km:g} km；非全县范围。",
        "computed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "counties": counties,
    }
    return document, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="县域驻地周边地形摘要（真实 SRTM 1 角秒高程）")
    parser.add_argument("--points", type=Path, default=DEFAULT_POINTS)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--radius-km", type=float, default=DEFAULT_RADIUS_KM)
    parser.add_argument("--only", nargs="+", default=None)
    args = parser.parse_args(argv)
    if not 2.0 <= args.radius_km <= 20.0:
        parser.error("--radius-km 需在 2–20 之间")
    document, failures = build(args.points, args.cache, args.radius_km, set(args.only) if args.only else None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"地形摘要：{args.out}（{len(document['counties'])} 个县区）")
    for failure in failures:
        print(f"[失败] {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
