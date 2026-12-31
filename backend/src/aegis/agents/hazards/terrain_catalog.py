"""An optional Skadi overlay. Never write the intake cache or its research index."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from aegis.agents.hazards.data_agent.tools import terrain_dem as dem

BACKEND = Path(__file__).resolve().parents[4]
DIRECTORY = BACKEND / "data/terrain/dem_supplement"
LOCK = BACKEND / "scripts/terrain_skadi.json"
ARTIFACT = "terrain-supplement.json"
KINDS = {"terrain", "susceptibility"}


def manifest_version(original: str, supplement: str) -> str:
    """The base manifest still identifies the SQLite and document indexes."""
    return hashlib.sha256(f"skadi-v1:{original}:{supplement}".encode()).hexdigest() if supplement else original


def locked_tiles(raw: bytes) -> dict:
    doc = json.loads(raw)
    if doc["source"] != dem.BASE_URL or not doc["tiles"]:
        raise ValueError("补充高程来源不匹配")
    for name, row in doc["tiles"].items():
        if not re.fullmatch(r"N[0-8][0-9]E[01][0-9]{2}", name) or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"]):
            raise ValueError("补充瓦片标识或摘要不合法")
        if not 0 < row["bytes"] <= 32_000_000:
            raise ValueError("补充瓦片大小异常")
    return doc["tiles"]


def active() -> tuple[str, dict]:
    path = DIRECTORY / ARTIFACT
    if not path.is_file():
        return "", {}
    raw = path.read_bytes()
    if raw != LOCK.read_bytes():
        raise ValueError("已发布高程清单与登记版不一致")
    return hashlib.sha256(raw).hexdigest(), locked_tiles(raw)


def tile_path(name: str) -> Path:
    return DIRECTORY / "tiles" / f"{name}.hgt.gz"


def tile_info(name: str, path: Path, row: dict) -> dem.TileInfo:
    if path.stat().st_size != row["bytes"]:
        raise dem.DemError(f"瓦片长度不符：{name}")
    return dem.TileInfo(name, path, dem.tile_url(name), row["fetched_at"], True, row["bytes"], row["sha256"])
