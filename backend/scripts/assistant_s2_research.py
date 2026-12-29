"""Read-only S2 validation on an isolated, authorised SQLite copy.

Check both projects against actual input bytes and frozen agent outputs.
The command intentionally does not assign any legacy ownership or run any agents.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from aegis.services.runs import evidence

HAZARDS = {"avalanche", "debris_flow", "rockfall", "lake_outburst", "landslide"}
KINDS = {"history", "terrain"}


def verify(db: sqlite3.Connection, projects: tuple[str, str]) -> dict[str, Any]:
    if len(set(projects)) != 2:
        raise ValueError("需要两个不同的验收项目")
    version = evidence.input_version()
    if not version:
        raise ValueError("未核验研究输入，拒绝使用未登记的资料")
    rows = []
    citations = set()
    for project in projects:
        missing = {(kind, hazard) for kind in KINDS for hazard in HAZARDS}
        for run_id, req, raw, record in db.execute(
            """SELECT run_id, request_json, result_json, receipt_json
               FROM runs JOIN research_ownership ON object_id=run_id
               LEFT JOIN run_receipts USING(run_id) WHERE project_id=? AND status='completed'
               ORDER BY created_at DESC,run_id DESC""",
            (project,),
        ):
            request = json.loads(req)
            key = request.get("study_kind"), request.get("hazard_type")
            if key not in missing:
                continue
            if not record or not raw or request.get("input_version") != version:
                raise ValueError(f"{run_id} 缺少已登记版本的原始回执")
            result, receipt = json.loads(raw), json.loads(record)
            if (
                result.get("run_id") != run_id
                or receipt != evidence.build_receipt(run_id, result, version)
                or receipt["status"] != "verified"
                or not receipt["inputs"]
                or not receipt["outputs"]
            ):
                raise ValueError(f"{run_id} 原始结果与回执不匹配")
            for item in receipt["inputs"]:
                if (
                    not all(item.get(k) for k in ("dataset_id", "version", "batch_id", "steps", "agent", "sha256"))
                    or evidence.fingerprint(evidence.source_path(item["file"])) != item["sha256"]
                ):
                    raise ValueError(f"{run_id} 缺少实际来源或文件已变化")
                if "excerpt_sha256" in item:
                    citations.add(item["dataset_id"])
            rows.append(
                {
                    "project": project,
                    "run_id": run_id,
                    "kind": key[0],
                    "hazard": key[1],
                    "inputs": [{k: v for k, v in item.items() if k != "file"} for item in receipt["inputs"]],
                    "outputs": receipt["outputs"],
                }
            )
            missing.remove(key)
        if missing:
            raise ValueError(f"{project} 缺少已完成研究 {sorted(missing)}")
    if len(citations) < 3:
        raise ValueError("实际引用未覆盖三份资料")
    return {
        "input_version": version,
        "documents": sorted(citations),
        "verified": len(rows),
        "inputs": sum(len(row["inputs"]) for row in rows),
        "outputs": sum(len(row["outputs"]) for row in rows),
        "runs": rows,
    }


def main() -> None:
    args = argparse.ArgumentParser(description="只读核对两个项目的历史与地形科研回执，含内部编号，仅限本地验收")
    args.add_argument("db", type=Path)
    args.add_argument("project_a")
    args.add_argument("project_b")
    opts = args.parse_args()
    with closing(sqlite3.connect(opts.db.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        print(json.dumps(verify(db, (opts.project_a, opts.project_b)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
