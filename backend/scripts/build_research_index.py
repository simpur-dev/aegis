"""Build an offline research index from the verified intake. Never edit source files."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import statistics
import tempfile
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aegis.agents.hazards.data_agent.tools.vector_probe import _iter_record_bboxes

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "backend/data/research_v1"
INVENTORIES = {
    "nasa-glc": "NASA 滑坡目录",
    "glof-db": "冰湖溃决事件库",
    "pangaea-debris-flow-magnitude": "全球泥石流规模目录",
    "sciencedb-tibet-road-geohazard-2022": "2022 年西藏公路地质灾害调查点",
    "tpdc-himalaya-geohazard-2006-2009": "2006–2009 年喜马拉雅地质灾害调查点",
    "zenodo-himalaya-landslide-inventories": "喜马拉雅滑坡清单",
    "zenodo-parlung-zangbo-glacial-lakes": "帕隆藏布流域冰湖清单",
}
FRAMES = {
    "avalanche": ("avalanche_same_frame_dataset.json", "达沃斯区域日"),
    "rockfall": ("rockfall_same_frame_site_day_with_spatial_crosscheck_dataset.json", "布里恩茨站点日"),
    "debris_flow": ("debris_flow_same_frame_dataset.json", "美国火烧迹地流域暴雨场次"),
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def summarize_samples(data: dict, hazard: str, label: str) -> dict:
    if data["hazard_type"] != hazard or data["dataset_kind"] != "same_frame_monitoring":
        raise ValueError(f"{hazard} 样本类型不匹配")
    ids: set[str] = set()
    result: dict = {"title": label, "source": data["source_id"], "local": False}
    for group, expected in (("samples", "event"), ("negatives", "non_event")):
        storms = []
        years: Counter[str] = Counter()
        for row in data[group]:
            if row["label"] != expected or row["hazard_type"] != hazard or not row["sample_id"] or row["sample_id"] in ids:
                raise ValueError(f"{hazard} 样本编号冲突或标签错误")
            ids.add(row["sample_id"])
            years[str(row.get("time") or "未知")[:4]] += 1
            value = (row.get("covariates") or {}).get("storm_accum_mm")
            if value is not None and math.isfinite(float(value)) and float(value) >= 0:
                storms.append(float(value))
        result[expected] = {"count": len(data[group]), "years": dict(years)}
        if storms:
            result[expected].update(storm_n=len(storms), median_mm=round(statistics.median(storms), 2))
    return result


def build(manifest: Path) -> None:
    receipt = json.loads(manifest.read_bytes())
    files = {item["path"]: item["sha256"] for item in receipt["members"] + receipt["derived"]}
    TARGET.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TARGET) as temp:
        staging = Path(temp) / "index.sqlite"
        with closing(sqlite3.connect(staging)) as db, db:
            db.executescript("""
            CREATE TABLE assets(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER, modified INTEGER);
            CREATE TABLE summaries(name TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE VIRTUAL TABLE bounds USING rtree(id, west, east, south, north, +source TEXT);
            CREATE TABLE rain(day TEXT, point TEXT, mm REAL, PRIMARY KEY(day,point));
            CREATE TABLE inventory(id TEXT PRIMARY KEY, path TEXT, hazard TEXT, lat REAL, lon REAL);
            CREATE INDEX by_area ON inventory(hazard,lat,lon);
            """)

            def verify(name: str) -> Path:
                path = (ROOT / name).resolve()
                if not path.is_relative_to(ROOT) or digest(path) != files[name]:
                    raise ValueError(f"文件校验失败 {name}")
                info = path.stat()
                db.execute("INSERT INTO assets VALUES (?,?,?,?)", (name, files[name], info.st_size, info.st_mtime_ns))
                return path

            def emit(name: str, data: dict):
                db.execute("INSERT INTO summaries VALUES (?,?)", (name, json.dumps(data, ensure_ascii=False)))

            inventories = {}
            references = {}
            for name in sorted(files):
                if name.startswith("data/intake/20261229/originals/") and name.endswith((".pdf", ".doc")):
                    path = verify(name)
                    key = "avalanche" if "雪崩" in path.name else "lake_outburst" if "冰湖" in path.name else "general"
                    references[key] = {"file": name, "sha256": files[name]}
                if not name.startswith("data/external/") or not name.endswith(".jsonl") or "/normalized/" not in name:
                    continue
                group = name.split("/")[2]
                path = verify(name)
                # Tibet is a published subset of the China catalogue. Check its membership, never add it twice.
                subset = path.name.startswith("tibet_landslide_events.")
                with path.open(encoding="utf-8") as stream:
                    for line in stream:
                        item = json.loads(line)
                        lat, lon = item["geo"]["latitude"], item["geo"]["longitude"]
                        hazard = item["hazard"]["type"]
                        if subset:
                            original = db.execute("SELECT hazard,lat,lon FROM inventory WHERE id=?", (item["record_id"],)).fetchone()
                            if original != (hazard, lat, lon):
                                raise ValueError("NASA 子集与全国目录不一致")
                            continue
                        if (lat is None) != (lon is None) or (lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180)):
                            raise ValueError("外部清单坐标不合法")
                        db.execute("INSERT INTO inventory VALUES (?,?,?,?,?)", (item["record_id"], name, hazard, lat, lon))
                        inventories[name] = {"title": INVENTORIES[group], "license": item["source"]["license"], "group": group}
            if {v["group"] for v in inventories.values()} != set(INVENTORIES):
                raise ValueError("外部清单不完整")
            emit("inventories", inventories)
            emit("references", references)
            for hazard, (filename, label) in FRAMES.items():
                key = "backend/data/validation/" + filename
                summary = summarize_samples(json.loads(verify(key).read_bytes()), hazard, label)
                emit(hazard, {**summary, "path": key})
            for prefix in ("data/zip_extract/", "backend/data/terrain/dem_cache/"):
                for name in files:
                    if name.startswith(prefix) and name.endswith((".csv", ".hgt.gz")):
                        verify(name)
            for name in sorted(files):
                if not name.startswith("backend/data/vectors/") or not name.endswith(".shp"):
                    continue
                path = verify(name)
                group = "hydrorivers" if "hydrorivers_raw" in name else "rgi"

                def boxes(path=path, group=group):
                    for _, _, box in _iter_record_bboxes(path):
                        if box is None:
                            continue
                        w, s, e, n = box
                        if not (-180 <= w <= e <= 180 and -90 <= s <= n <= 90):
                            raise ValueError("矢量边界非法")
                        yield w, e, s, n, group

                db.executemany("INSERT INTO bounds(west,east,south,north,source) VALUES (?,?,?,?,?)", boxes())
                print("Indexed", name, flush=True)
            for year in range(2020, 2025):
                name = f"backend/data/precip/map_rain/{year}.json"
                doc = json.loads(verify(name).read_bytes())
                grid = doc["grid"]
                if len(doc["frames"]) != (datetime(year + 1, 1, 1) - datetime(year, 1, 1)).days:
                    raise ValueError("日格网帧数不完整")
                for offset, row in enumerate(doc["frames"]):
                    if row["end"] != (datetime(year, 1, 1) + timedelta(days=offset)).date().isoformat() or len(row["values"]) != len(
                        grid["lats"]
                    ) * len(grid["lons"]):
                        raise ValueError("日格网未对齐")
                    if any(v is not None and (not math.isfinite(v) or v < 0) for v in row["values"]):
                        raise ValueError("日格网读数非法")
                    db.executemany("INSERT INTO rain VALUES (?,?,?)", ((row["end"], str(i), v) for i, v in enumerate(row["values"])))
                emit(str(year), {"path": name, "grid": grid, "source": doc["source"]})
            name = "backend/data/precip/map_rain/case/gyirong-era5.json"
            era = json.loads(verify(name).read_bytes())
            if era["interval_minutes"] != 60 or era["unit"] != "mm" or len(era["frames"]) != 120 or len(era["points"]) != 2:
                raise ValueError("吉隆小时档案口径错误")
            cursor = datetime(2026, 8, 23, 16, tzinfo=UTC)
            for frame in era["frames"]:
                if datetime.fromisoformat(frame["start"]) != cursor or datetime.fromisoformat(frame["end"]) != cursor + timedelta(hours=1):
                    raise ValueError("吉隆小时档案时刻不连续")
                for point, mm in zip(era["points"], frame["values"], strict=True):
                    if mm is not None and (not math.isfinite(mm) or mm < 0):
                        raise ValueError("小时读数非法")
                    db.execute("INSERT INTO rain VALUES (?,?,?)", (frame["end"], point["id"], mm))
                cursor += timedelta(hours=1)
            emit("era5", {"path": name, "points": era["points"], "source": era["source"]})
            meta = {
                "manifest_sha256": digest(manifest),
                "created_at": datetime.now(UTC).isoformat(),
                "sources": db.execute("SELECT count(*) FROM assets").fetchone()[0],
                "inventory": db.execute("SELECT count(*),count(lat) FROM inventory").fetchone(),
                "vector_boxes": dict(db.execute("SELECT source,count(*) FROM bounds GROUP BY source")),
                "rain_values": db.execute("SELECT count(*) FROM rain").fetchone()[0],
            }
            if set(meta["vector_boxes"]) != {"rgi", "hydrorivers"} or db.execute("pragma quick_check").fetchone() != ("ok",):
                raise ValueError("索引未通过完整性校验")
            emit("meta", meta)
        staging.replace(TARGET / "index.sqlite")
        print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=ROOT / "data/intake/20261229/manifest.json")
    build(parser.parse_args().manifest)
