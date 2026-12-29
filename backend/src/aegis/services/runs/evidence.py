"""Immutable research receipts. Only a recorded file + digest can establish consumption."""

from __future__ import annotations

import hashlib
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[5]
ASSETS = ROOT / "backend/data/research_v1"
MANIFEST = ROOT / "data/intake/20261229/manifest.json"
INDEXES = ("index.sqlite", "literature.sqlite")
REGISTRY = ASSETS / "receipts"
CATALOG = "data/zip_extract/5类高原典型山地灾害/"


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=256)
def _cached_digest(path: Path, size: int, mtime: int, ctime: int, ino: int) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(path: Path) -> str:
    stat = path.stat()
    return _cached_digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)


def source_path(relative: str) -> Path:
    path = (ROOT / relative).resolve(strict=True)
    if not path.is_relative_to(ROOT) or path.relative_to(ROOT).as_posix() != relative:
        raise ValueError("原件路径与仓库相对路径不符")
    return path


def artifacts() -> dict:
    return {"manifest": fingerprint(MANIFEST), "indexes": {key: fingerprint(ASSETS / key) for key in INDEXES}}


def _registry() -> tuple[str, dict]:
    expected = artifacts()
    entry = REGISTRY / (digest(expected) + ".json")
    raw = entry.read_bytes()
    registry = json.loads(raw)
    if registry["artifacts"] != expected or not registry["sources"]:
        raise ValueError("索引或清单已更改")
    # Only stat the original files on warm reads. A modified file is re-hashed.
    for name, source in registry["sources"].items():
        if fingerprint(source_path(name)) != source["sha256"]:
            raise ValueError("原件已更改")
    return hashlib.sha256(raw).hexdigest(), registry


def input_version() -> str:
    """Bind approval to the local index, original files and registration batch. Empty means unavailable."""
    try:
        return _registry()[0]
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return ""


def unavailable(run_id: str, reason: str) -> dict:
    return {
        "run_id": run_id,
        "status": "unavailable",
        "reason": reason,
        "inputs": [],
        "outputs": [],
        "receipt_ref": f"/api/v1/hazards/runs/{run_id}/evidence",
    }


def _recorded_sources(result: dict) -> list[tuple[str, str, dict]]:
    """Read consumed files from the agents' own receipts, never from region or hazard labels."""
    data = result.get("data_result") or {}
    processed = data.get("processed_data") or {}
    study = (result.get("final_report") or {}).get("study") or {}
    refs = []
    if processed.get("is_mock") is False and processed.get("data_source") == "historical_catalog":
        for item in processed.get("catalog_files") or []:
            refs.append(("data_agent", "load_real_events", {**item, "file": CATALOG + item["file"]}))
    for item in study.get("sources") or []:
        refs.append(("research_agent", "analyze", item))
    if study.get("citation_status") == "ready":
        for item in study.get("citations") or []:
            refs.append(("research_agent", "literature.retrieve", item))
    return refs


def _resolve_ref(registry: dict, item: dict) -> tuple[str, dict] | None:
    path, sha = item.get("file"), item.get("sha256")
    if not path or not sha:
        return None
    rows = [(name, row) for name, row in registry["sources"].items() if row["sha256"] == sha and (name == path or Path(name).name == path)]
    return rows[0] if len(rows) == 1 else None


def build_receipt(run_id: str, result: dict, pinned: str) -> dict:
    """Freeze a receipt at completion. Legacy runs never inherit the latest registration."""
    receipt = unavailable(run_id, "该次运行没有已核验的输入版本或资料回执。")
    if not pinned:
        return receipt
    try:
        current, registry = _registry()
        if current != pinned:
            return unavailable(run_id, "任务期间资料版本已变化，不能确认输入来源。")
        version = registry["artifacts"]["manifest"]
        study = (result.get("final_report") or {}).get("study") or {}
        processed = (result.get("data_result") or {}).get("processed_data") or {}
        missing = 0
        outputs = {key: digest(value) for key, value in result.items() if key.endswith("_result") and isinstance(value, dict) and value}
        receipt.update(
            input_version=pinned,
            registered_at=registry["registered_at"],
            outputs=[{"agent": k.removesuffix("_result") + "_agent", "sha256": v} for k, v in outputs.items()],
        )
        for agent, tool, item in _recorded_sources(result):
            match = _resolve_ref(registry, item)
            if not match or (agent == "research_agent" and study.get("version") != version):
                missing += 1
                continue
            name, row = match
            literature = tool == "literature.retrieve"
            index = "literature.sqlite" if literature else "index.sqlite"
            if literature and (
                not row.get("document") or row["excerpts"].get(item.get("excerpt_sha256")) != item.get("page") or not item.get("page")
            ):
                missing += 1
                continue
            source = {
                "dataset_id": row["dataset_id"],
                "file": name,
                "sha256": row["sha256"],
                "version": version,
                "batch_id": registry["batch_id"],
                "agent": agent,
                "step": tool,
                "artifact": index,
                "artifact_sha256": registry["artifacts"]["indexes"][index],
                "steps": [*registry["steps"], {"name": "读取原件或索引", "tool": tool}],
            }
            if literature:
                source.update(page=item.get("page"), excerpt_sha256=item["excerpt_sha256"])
            receipt["inputs"].append(source)
        if receipt["inputs"]:
            partial = missing or not outputs or processed.get("catalog_status") in ("missing", "partial")
            receipt.update(status="partial" if partial else "verified", reason="部分输入或产物缺少记录。" if partial else "")
        return receipt
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        log.warning("研究输入核验失败，保留未核验状态", exc_info=True)
        return unavailable(run_id, "运行期间原件或索引校验失败。")
