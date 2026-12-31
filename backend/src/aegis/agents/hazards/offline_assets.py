"""Read-only evidence used by offline research. No network or mutable global region cache."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from aegis.agents.hazards import terrain_catalog
from aegis.agents.hazards.data_agent.tools import terrain_dem as dem
from aegis.agents.hazards.data_agent.tools.request_area import distance_km
from aegis.agents.hazards.data_agent.tools.vector_probe import _query_bbox

INDEX = Path(__file__).resolve().parents[4] / "data/research_v1/index.sqlite"


def dem_sources(db: sqlite3.Connection, lat: float, lon: float, radius: float, tiles: dict) -> dict:
    """Only admit original index entries and independently pinned supplements."""
    found = {}
    for name in dem.window_tiles(lat, lon, radius):
        filename = name + ".hgt.gz"
        sha = _hash(db, "backend/data/terrain/dem_cache/" + filename)
        if sha:
            path = dem.cache_dir() / filename
            if path.is_file():
                stat = path.stat()
                found[name] = {
                    "sha256": sha,
                    "bytes": stat.st_size,
                    "fetched_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                    "supplement": False,
                }
        elif name in tiles and terrain_catalog.tile_path(name).is_file():
            found[name] = {**tiles[name], "supplement": True}
    return found


def cached_dem(latitude: float, longitude: float, radius: float | None = None, *, sources: dict) -> dem.SubGrid:
    """Use only files approved for this study. Check the digest of the bytes actually decoded."""

    def grids():
        for name, row in sources.items():
            path = terrain_catalog.tile_path(name) if row["supplement"] else dem.cache_dir() / (name + ".hgt.gz")
            yield dem.load_grid(terrain_catalog.tile_info(name, path, row))

    return dem.mosaic(grids(), latitude, longitude, radius if radius is not None else dem.radius_km())


def _summary(db: sqlite3.Connection, name: str) -> dict:
    row = db.execute("SELECT payload FROM summaries WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else {}


def _hash(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT sha256 FROM assets WHERE path=?", (name,)).fetchone()
    return row[0] if row else None


def requested_day(intent: dict) -> str:
    text = str(intent.get("analysis_time") or "") or str(intent.get("user_request") or "")
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        try:
            return date(*map(int, m.groups())).isoformat()
        except ValueError:
            return "invalid"
    return "invalid" if intent.get("analysis_time") else ""


def event_day(event: dict) -> str:
    """A reported date range cannot identify a particular daily weather observation."""
    lo, hi = event.get("date_min_raw"), event.get("date_max_raw")
    if (lo or hi) and (lo != hi or len(str(lo)) < 8):
        return ""
    try:
        return date.fromisoformat(str(event.get("time") or "")[:10]).isoformat()
    except ValueError:
        return ""


def _rain(db: sqlite3.Connection, area: dict, day: str, events: list[dict]) -> dict:
    """Use only an exact event-day and footprint, or the explicitly identified Gyirong archive."""
    if not day or day == "invalid":
        return {"reason": "请选择有效事件日期。"}
    if area.get("adcode") == "540234" and "2026-08-24" <= day <= "2026-08-28":
        meta = _summary(db, "era5")
        start = datetime.fromisoformat(day).replace(tzinfo=timezone(timedelta(hours=8))).astimezone(UTC)
        series = []
        for p in meta["points"]:
            rows = db.execute(
                "SELECT day,mm FROM rain WHERE point=? AND day>? AND day<=? ORDER BY day",
                (p["id"], start.isoformat(), (start + timedelta(days=1)).isoformat()),
            ).fetchall()
            if len(rows) != 24:
                return {"reason": "吉隆时间窗未覆盖完整的 24 小时。"}
            vals = [r[1] for r in rows]
            series.append(
                {
                    "name": p["name"],
                    "lon": p["grid_lon"],
                    "lat": p["grid_lat"],
                    "values": vals,
                    "total_mm": round(sum(vals), 2) if None not in vals else None,
                }
            )
        return {
            "date": day,
            "source": meta["source"],
            "sha256": _hash(db, meta["path"]),
            "series": series,
            "file": meta["path"],
            "note": "北京时间当日 00 至 24 时，按前一小时累计。再分析格点仅提供同期气象背景。",
        }
    meta = _summary(db, day[:4])
    if not meta:
        return {"date": day, "reason": "该日期不在已导入的日格网年份内。"}
    grid = meta["grid"]
    readings = []
    for event in events:
        if event_day(event) != day:
            continue
        lat, lon = event.get("latitude"), event.get("longitude")
        if lat is None or lon is None:
            continue
        y = min(range(len(grid["lats"])), key=lambda i: abs(grid["lats"][i] - lat))
        x = min(range(len(grid["lons"])), key=lambda i: abs(grid["lons"][i] - lon))
        if abs(grid["lats"][y] - lat) > grid["step_lat"] / 2 or abs(grid["lons"][x] - lon) > grid["step_lon"] / 2:
            continue
        row = db.execute("SELECT mm FROM rain WHERE day=? AND point=?", (day, str(y * len(grid["lons"]) + x))).fetchone()
        readings.append({"event_id": event["event_id"], "lat": grid["lats"][y], "lon": grid["lons"][x], "mm": row[0] if row else None})
    if not readings:
        return {"date": day, "reason": "该日没有同时落在研究区与降水格网内的目录事件。"}
    return {
        "date": day,
        "source": meta["source"],
        "file": meta["path"],
        "sha256": _hash(db, meta["path"]),
        "readings": readings,
        "note": "按目录日期匹配 CHM_PRE 最近格点的日累计值，无法推断小时触发强度。",
    }


def _inventory(db: sqlite3.Connection, area: dict, hazard: str) -> list[dict]:
    lat, lon, radius = area["center_latitude"], area["center_longitude"], float(area["radius_km"])
    catalogue = _summary(db, "inventories")
    matched: dict[str, list[tuple[float, str]]] = {}
    # A latitude band is conservative at the antimeridian. The actual filter is a great-circle distance.
    for rid, path, y, x in db.execute(
        "SELECT id,path,lat,lon FROM inventory WHERE hazard=? AND lat BETWEEN ? AND ?", (hazard, lat - radius / 110, lat + radius / 110)
    ):
        distance = distance_km(lat, lon, y, x)
        if distance <= radius:
            matched.setdefault(path, []).append((distance, rid))
    return [
        {
            **catalogue[name],
            "count": len(rows),
            "file": name,
            "sha256": _hash(db, name),
            "nearest": [{"id": rid, "km": round(distance, 2)} for distance, rid in sorted(rows)[:3]],
        }
        for name, rows in sorted(matched.items())
    ]


def local_environment(processed: dict, intent: dict, hazard: str, region: str) -> dict:
    kind = intent["study_kind"]
    filt = processed.get("region_filter") or {}
    area = filt.get("study_area") or {}
    scoped = filt.get("mode") == "spatial" and area.get("resolved")
    # Never expose archived observations as current factors.
    evidence: dict = {"files": [], "issues": [], "region": region}
    out = {"available": False, "factors": {}, "sources": [], "unavailable": [], "offline": evidence, "region": region}
    try:
        with closing(sqlite3.connect(INDEX.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            evidence["version"] = _summary(db, "meta")["manifest_sha256"]
            if scoped and kind in ("history", "susceptibility"):
                evidence["inventory"] = _inventory(db, area, hazard)
            if scoped and kind in ("history", "terrain", "susceptibility", "reconstruction"):
                refs = _summary(db, "references")
                evidence["bibliography"] = [refs[k] for k in (hazard, "general") if k in refs]
                evidence["literature_query"] = intent.get("user_request") or ""
            for row in processed.get("catalog_files") or []:
                name = "data/zip_extract/5类高原典型山地灾害/" + row["file"]
                if row.get("sha256") and row["sha256"] == _hash(db, name):
                    evidence["files"].append({"file": name, "sha256": row["sha256"]})
                else:
                    evidence["issues"].append("未通过导入版本核对 " + row["file"])
            if kind == "susceptibility":
                sample = _summary(db, hazard)
                if sample:
                    evidence["samples"] = {**sample, "sha256": _hash(db, sample["path"])}
            if scoped and kind in ("terrain", "susceptibility"):
                lat, lon = area["center_latitude"], area["center_longitude"]
                tile = dem.tile_name(lat, lon)
                # A missing tile is a requirement, never a recorded input.
                evidence["required_dem"] = tile + ".hgt.gz"
                manifest, tiles = terrain_catalog.active()
                evidence["base_version"] = evidence["version"]
                evidence["version"] = terrain_catalog.manifest_version(evidence["base_version"], manifest)
                sources = dem_sources(db, lat, lon, dem.radius_km(), tiles)
                if tile in sources:
                    evidence["dem"] = {"tile": tile, "sha256": sources[tile]["sha256"], "sources": sources, "supplement_sha256": manifest}
                w, s, e, n = _query_bbox(lat, lon, 10)
                counts = dict(
                    db.execute(
                        "SELECT source,count(*) FROM bounds WHERE east>=? AND west<=? AND north>=? AND south<=? GROUP BY source",
                        (w, e, s, n),
                    )
                )
                evidence["boxes"] = {"radius_km": 10, "lat": lat, "lon": lon, **{k: counts.get(k, 0) for k in ("hydrorivers", "rgi")}}
                evidence["vectors"] = [
                    {"file": Path(name).name, "sha256": sha}
                    for name, sha in db.execute("SELECT path,sha256 FROM assets WHERE path LIKE '%.shp' ORDER BY path")
                ]
            if scoped and kind == "reconstruction":
                events = processed.get("events") or []
                day = requested_day(intent)
                if not day:
                    day = max((event_day(row) for row in events), default="")
                    evidence["latest"] = True
                evidence["rain"] = _rain(db, area, day, events)
    except (sqlite3.Error, KeyError, ValueError, OSError, TypeError, IndexError):
        evidence["issues"].append("离线研究索引不可用或资料损坏，请重新核验并构建索引。")
    return out
