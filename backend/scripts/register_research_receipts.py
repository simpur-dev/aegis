"""Verify archived inputs and publish a new registration receipt for research, without rebuilding indexes."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from aegis.agents.hazards.literature_catalog import DOCUMENTS, PASSAGES
from aegis.services.runs import evidence


def dataset_id(name: str) -> str:
    # Snapshot-local dataset identities. These are not processing jobs or imported DB versions.
    path = Path(name)
    if name.startswith("data/external/"):
        return path.parts[2]
    if name.startswith(evidence.CATALOG):
        return "research-catalog-" + evidence.digest(name)[:16]
    if name.endswith(".hgt.gz"):
        return "research-srtm"
    if name.endswith(".shp"):
        return "research-" + path.parts[3].removesuffix("_raw")
    if name.endswith("gyirong-era5.json"):
        return "gyirong-era5"
    if name.startswith("backend/data/precip/map_rain/"):
        return "research-chm-pre"
    if name.startswith("backend/data/validation/"):
        return "research-validation-" + path.stem.removesuffix("_dataset")
    return "research-source-" + evidence.digest(name)[:16]


def verify() -> dict:
    versions = evidence.artifacts()
    manifest = json.loads(evidence.MANIFEST.read_bytes())
    files = {x["path"]: x["sha256"] for x in manifest["members"] + manifest["derived"]}
    sources = {}
    with closing(sqlite3.connect((evidence.ASSETS / "index.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        meta = json.loads(db.execute("SELECT payload FROM summaries WHERE name='meta'").fetchone()[0])
        if meta["manifest_sha256"] != versions["manifest"] or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("研究索引版本或完整性校验失败")
        for name, sha in db.execute("SELECT path,sha256 FROM assets ORDER BY path"):
            if files.get(name) != sha or evidence.fingerprint(evidence.source_path(name)) != sha:
                raise ValueError(f"原件核对失败 {name}")
            sources[name] = {"dataset_id": dataset_id(name), "sha256": sha}
    if not sources or len(sources) != meta["sources"]:
        raise ValueError("研究索引文件数量不符")
    with closing(sqlite3.connect((evidence.ASSETS / "literature.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("文献索引完整性校验失败")
        for key, doc in DOCUMENTS.items():
            row = db.execute("SELECT version,file,sha256 FROM documents WHERE id=?", (key,)).fetchone()
            name = "data/intake/20261229/originals/" + doc.filename
            src = sources.get(name)
            if row != (versions["manifest"], name, doc.sha256) or not src or src["sha256"] != doc.sha256:
                raise ValueError(f"文献索引与原件不符 {key}")
            excerpts = {}
            for entry in PASSAGES:
                if entry.document != key:
                    continue
                text = db.execute("SELECT content FROM pages WHERE document=? AND page=?", (key, entry.page)).fetchone()
                if not text:
                    raise ValueError(f"文献缺页 {key}")
                entry.extract(text[0])
                excerpts[entry.digest] = entry.page
            src.update(dataset_id=f"research-literature-{key}", document=key, excerpts=excerpts)
    if evidence.artifacts() != versions:
        raise ValueError("核验期间索引或清单已发生变化")
    return {
        "artifacts": versions,
        "batch_id": "register_" + evidence.digest(versions)[:32],
        "sources": sources,
        "steps": [
            {"name": "核对原件、清单和索引指纹", "tool": "hashlib.file_digest"},
            {"name": "校验两个离线索引", "tool": "sqlite3 / PRAGMA integrity_check"},
            {"name": "登记校验批次", "tool": "register_research_receipts.verify"},
        ],
    }


def publish() -> Path:
    receipt = verify()
    directory = evidence.REGISTRY
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (evidence.digest(receipt["artifacts"]) + ".json")
    if target.exists():
        previous = json.loads(target.read_bytes())
        previous.pop("registered_at", None)
        if previous != receipt:
            raise ValueError("同批次已存在不一致回执，已保留原件。")
        return target
    receipt["registered_at"] = datetime.now(UTC).isoformat()
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        staged = Path(tmp) / target.name
        staged.write_text(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
        staged.rename(target)
    return target


if __name__ == "__main__":
    published = json.loads(publish().read_bytes())
    print(json.dumps({"batch_id": published["batch_id"], "inputs": len(published["sources"]), "input_version": evidence.input_version()}))
