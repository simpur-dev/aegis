"""Replay verified historical reports. No publication, live observations or guessed dissemination history."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Any

from aegis.integrations.dataset_catalog import DatasetError, Step, _checked_bytes, receipt
from aegis.integrations.evidence import _worst_level
from aegis.knowledge.cases import HazardCase
from aegis.services.interpret.semantic_parser import LEG_RETRIEVAL, DisasterTextParser, EvidenceNote, ParsedDisaster

Row = dict[str, Any]
REGION = "540000"  # Only the province is verified. Never infer a county from a nearby gauge.
RAW = "data/external/nasa-glc/raw/glc_export_rows.tibet_admin_labeled.csv"
NORMALIZED = "data/external/nasa-glc/normalized/tibet_landslide_events.v1.jsonl"
LABELS = {"landslide": "滑坡", "debris_flow": "泥石流"}
NOTICE = "历史事件推演 · 未发布。依据案例适用等级推演，需人工复核，不代表当年预警或实测阈值。"


async def candidates(conn: Any) -> list[Row]:
    rows = await conn.fetch(
        """SELECT r.version,r.record_id,r.record->>'event_date' AS event_date,
                  r.record#>>'{original,hazard,type}' AS hazard_type
           FROM dataset_active a JOIN dataset_versions v USING(dataset_id,version)
           JOIN dataset_records r USING(dataset_id,version)
           WHERE a.dataset_id='nasa-glc' AND NOT v.research_only AND r.record->>'quality'='ok'
             AND r.record->>'file'=$1 AND r.record#>>'{original,geo,admin_division}'='Tibet Autonomous Region'
             AND r.record#>>'{original,hazard,type}'=ANY($2::text[]) AND r.point IS NOT NULL
           ORDER BY event_date DESC,record_id LIMIT 50""",
        RAW,
        list(LABELS),
    )
    return [dict(row) for row in rows]


def verify_event(root: Path, files: list[Row], record: Row, record_id: str) -> Row:
    """Re-read the registered bytes by event ID. A normalized row number is not a CSV row number."""
    file = next((item for item in files if item["path"] == RAW and item["role"] == "raw"), None)
    subset = next((item for item in files if item["path"] == NORMALIZED and item["role"] == "normalized"), None)
    if not file or not subset or record.get("file") != RAW or record.get("quality") != "ok" or record.get("record_id") != record_id:
        raise DatasetError("缺少西藏子集原始文件回执，或事件未通过质检")
    rows = csv.DictReader(io.StringIO(_checked_bytes(root, file).decode("utf-8-sig")))
    matches = [(n, r) for n, r in enumerate(rows, 1) if f"nasa-glc:{r['event_id']}" == record_id]
    normalized = [json.loads(line) for line in _checked_bytes(root, subset).splitlines() if line.strip()]
    accepted = [(i, row) for i, row in enumerate(normalized, 1) if row["record_id"] == record_id]
    if len(matches) != 1 or len(accepted) != 1:
        raise DatasetError("西藏原件中未找到唯一且通过筛选的事件")
    number, raw = matches[0]
    line, event = accepted[0]
    geo = event["geo"]
    coords = [geo["longitude"], geo["latitude"]]
    when = event["event"]["date"]
    if (
        event != record.get("original")
        or geo.get("admin_division") != "Tibet Autonomous Region"
        or event["source"]["event_id"] != raw["event_id"]
        or event["source"]["dataset"] != "nasa-glc"
        or coords != [float(raw["longitude"]), float(raw["latitude"])]
        or geo.get("country") != "China"
        or event["hazard"]["type"] not in LABELS
        or coords != record.get("coordinate")
        or None in coords
        or not when
        or record.get("event_date") != when
    ):
        raise DatasetError("原始事件、坐标或灾种与已入库版本不一致")
    return {
        "record_id": record_id,
        "event_date": date.fromisoformat(when).isoformat(),
        "hazard_type": event["hazard"]["type"],
        "region_code": REGION,
        "file": RAW,
        "sha256": file["sha256"],
        "csv_record": number,
        "normalized": NORMALIZED,
        "normalized_sha256": subset["sha256"],
        "normalized_record": line,
        "coordinate": coords,
        "location_accuracy": event["event"]["location_accuracy"],
    }


class ArchiveCases:
    """Use only versioned cases matching both the actual hazard and the province."""

    def __init__(self, rows: list[Row]) -> None:
        self.rows = rows

    async def corroborate(self, *, query: str, hazard_type: str | None, region_code: str | None, limit: int) -> list[EvidenceNote]:
        notes = []
        for row in self.rows:
            case = row["original"]
            level = _worst_level(case.get("applies_to_levels"))
            if (
                level is None
                or hazard_type not in case.get("hazard_types", [])
                or region_code != REGION
                or "54" not in case.get("region_prefixes", [])
            ):
                continue
            notes.append(
                EvidenceNote(
                    source=f"case:{row['record_id']}",
                    text=case["title"][:200],
                    hazard_type=hazard_type,
                    typical_level=level,
                    refs=(row["record_id"],),
                )
            )
        return notes[:limit]


async def prepare_event(
    store: Any, root: Path, version: str, record_id: str, emit: Callable[[Step], None], *, replay_id: str | None = None
) -> tuple[ParsedDisaster, list[Row], Row]:
    """Pin the original event, active import and matching cases before opening a workflow."""
    start = perf_counter()
    async with store.acquire() as conn:
        source = await conn.fetchrow(
            """SELECT r.record, j.input->'files' AS files, v.created_by::text AS batch_id,
                      a.imported_by::text AS import_batch_id
               FROM dataset_versions v JOIN dataset_records r USING(dataset_id,version)
               JOIN dataset_active a USING(dataset_id,version)
               JOIN dataset_jobs i ON i.id=a.imported_by AND i.dataset_id=v.dataset_id AND i.operation='import'
                   AND i.status='succeeded' AND i.result->>'version'=v.version
               JOIN dataset_jobs j ON j.id=v.created_by AND j.dataset_id=v.dataset_id
               WHERE r.dataset_id='nasa-glc' AND r.version=$1 AND r.record_id=$2
                 AND r.point IS NOT NULL AND NOT v.research_only AND j.status='succeeded'
                 AND j.result->>'version'=v.version""",
            version,
            record_id,
        )
        if source is None:
            raise DatasetError("此版本没有可核验的西藏事件及处理批次")
        cases = await conn.fetch(
            """SELECT r.record_id,r.version,v.created_by::text AS batch_id,r.record->'original' AS original
               FROM dataset_active a JOIN dataset_versions v USING(dataset_id,version)
               JOIN dataset_records r USING(dataset_id,version)
               JOIN dataset_jobs j ON j.id=v.created_by AND j.dataset_id=v.dataset_id
               WHERE a.dataset_id='knowledge-cases' AND NOT v.research_only AND r.record->>'quality'='ok'
                 AND j.status='succeeded' AND j.result->>'version'=v.version
                 AND r.record#>'{original,region_prefixes}' ? '54'
               ORDER BY r.record_id"""
        )
    archive = await asyncio.to_thread(verify_event, root, source["files"], source["record"], record_id)
    archive.update(source_batch_id=source["batch_id"], import_batch_id=source["import_batch_id"], notice=NOTICE, published=False)
    emit(
        receipt(
            "archive-source",
            "SHA-256 · csv.DictReader · json.loads · PostgreSQL",
            start,
            inputs={"record_id": record_id, "version": version},
            outputs=dict(archive),
            kept=1,
        )
    )
    start = perf_counter()
    # Keep free text (including incidental numbers and times) out of the metric parser.
    hazard = archive["hazard_type"]
    parser = DisasterTextParser(evidence=ArchiveCases([dict(row) for row in cases]))
    parsed = await parser.parse("历史事件记录：" + LABELS[hazard], region_code=REGION, hazard_hint=hazard)
    if (
        parsed.decided_by != LEG_RETRIEVAL
        or not parsed.needs_review
        or parsed.readings
        or parsed.hits
        or parsed.hazard_type.value != hazard
        or not parsed.evidence
        or parsed.risk_level is None
    ):
        raise DatasetError("没有可核验的同灾种、同适用区域案例，无法形成推演建议")
    matched = [n.refs[0] for n in parsed.evidence]
    refs = [
        {
            "dataset_id": "nasa-glc",
            "version": version,
            "batch_id": replay_id or source["batch_id"],
            "record_ids": [record_id],
            "import_batch_id": source["import_batch_id"],
        },
        *[
            {
                "dataset_id": "knowledge-cases",
                "version": c["version"],
                "batch_id": c["batch_id"],
                "record_id": c["record_id"],
                "archive_case": HazardCase.model_validate(c["original"]).plan_brief(),
            }
            for c in cases
            if c["record_id"] in matched
        ],
    ]
    if any(r["archive_case"]["case_id"] != r["record_id"] for r in refs[1:]):
        raise DatasetError("案例编号与处理回执不一致")
    archive.update(case_ids=matched, case_version=cases[0]["version"], suggested_level=int(parsed.risk_level))
    emit(
        receipt(
            "archive-interpret",
            "DisasterTextParser.parse · 案例适用等级",
            start,
            inputs=refs,
            outputs={
                "cases": [{"id": n.refs[0], "title": n.text, "level": n.typical_level} for n in parsed.evidence],
                "suggested_level": int(parsed.risk_level),
                "notice": NOTICE,
            },
            kept=len(matched),
        )
    )
    return parsed, refs, archive


async def replay_event(store: Any, root: Path, job: Row, emit: Callable[[Step], None], process: Callable[..., Awaitable[Row]]) -> Row:
    version, record_id = job["input_version"], job["input"]["options"]["record_id"]
    parsed, refs, archive = await prepare_event(store, root, version, record_id, emit, replay_id=str(job["id"]))
    start = perf_counter()
    trace = await process(parsed, refs, archive)
    emit(
        receipt(
            "replay-chain",
            "WorkflowChain.process · 隔离推演",
            start,
            inputs={"record_id": record_id},
            outputs=trace,
            kept=len(trace["stages"]),
        )
    )
    if not trace["ok"] or not trace.get("stage_notes", {}).get("data.replay"):
        raise DatasetError("历史处置链未成功完成，请检查回放步骤")
    return {"version": version, "result": {"archive": archive, "trace": trace}}
