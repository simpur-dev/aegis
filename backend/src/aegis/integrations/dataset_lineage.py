"""Read only the receipts belonging to an exact duty or historical replay chain.

A trace may contain several events. A replay has its own job, separate from both
the import job and the operational ledger. Neither time nor location is a key.
"""

from __future__ import annotations

from collections import Counter
from typing import Any
from uuid import UUID

from aegis.domain.chain import STAGE_ORDER
from aegis.domain.overview_source import chain_source

Row = dict[str, Any]
OUTCOMES = {
    "cited": "明确引用",
    "answered": "智能体已答复",
    "platform": "平台处理",
    "linked": "仅关联",
    "failed": "失败",
    "unverified": "证据不足",
}

# Replays deliberately bypass chain_runs and warnings. Read the job's actual
# trace rather than fabricating a warning or matching by time/region.
_CHAINS = """
WITH matched AS (
    SELECT c.trace_id,c.event_id,c.warning_id,c.task_unit_ids,c.stages,c.ok,c.acted,
           c.source_scope,a.drill,c.finished_at,NULL::jsonb AS archive,c.hits AS recorded_hits,
           c.risk#>>'{data_provenance,method_version}'='archive_drill.v1' AS archive_drill
    FROM chain_runs c LEFT JOIN assistant_alerts a USING(warning_id)
    WHERE c.trace_id=$1 OR c.event_id=$2 OR c.warning_id=$3 OR $4=ANY(c.task_unit_ids)
    UNION ALL
    SELECT t->>'trace_id',t->>'event_id',t->>'warning_id',
           ARRAY(SELECT jsonb_array_elements_text(t->'task_units')),t->'stages',
           (t->>'ok')::boolean,(t->>'acted')::boolean,'replay',false,j.finished_at,
           CASE WHEN j.dataset_id='nasa-glc' AND j.result#>'{archive,published}'='false'::jsonb
                AND j.result#>>'{archive,record_id}'=j.input#>>'{options,record_id}'
                AND t#>'{stage_notes,data.replay}'='true'::jsonb
                AND t#>>'{stage_notes,data.preview,warning_id}'=t->>'warning_id'
             THEN j.result->'archive' END,NULL::jsonb,false
    FROM dataset_jobs j
    JOIN dataset_versions v ON v.dataset_id=j.dataset_id AND v.version=j.input_version
    CROSS JOIN LATERAL (SELECT j.result->'trace' AS t) replay
    WHERE j.operation='replay' AND j.status='succeeded' AND j.input_version=j.result->>'version'
        AND j.dataset_id=ANY($5::text[]) AND (NOT v.research_only OR $6)
        AND (t->>'trace_id'=$1 OR t->>'event_id'=$2 OR t->>'warning_id'=$3 OR (t->'task_units') ? $4)
)
SELECT m.*, (SELECT count(*) FROM chain_runs x WHERE x.trace_id=m.trace_id)>1 AS shared_trace,
    (SELECT jsonb_agg(jsonb_build_object('instance_id',w.instance_id,'version',w.workflow_version,'status',w.status))
     FROM workflow_instances w WHERE m.source_scope <> 'replay' AND w.trace_id=m.trace_id
       AND w.payload->>'source'='hazard_chain' AND w.payload->>'board_trace'=m.trace_id
       AND w.results#>>'{execute,note}'=m.warning_id) AS executions
FROM matched m
WHERE ($1::text IS NULL OR m.trace_id=$1) AND ($2::text IS NULL OR m.event_id=$2)
ORDER BY finished_at DESC,trace_id,event_id LIMIT 51
"""
_RECEIPTS = """
SELECT d.*, v.created_by::text AS source_batch_id
FROM dataset_consumption d LEFT JOIN dataset_versions v USING(dataset_id,version)
WHERE (d.trace_id=ANY($1::text[]) OR d.evidence->>'event_id'=$2
       OR d.evidence->>'warning_id'=$3 OR (d.evidence->'task_unit_ids') ? $4)
  AND d.dataset_id=ANY($5::text[]) AND (NOT coalesce(v.research_only,false) OR $6)
ORDER BY d.id DESC LIMIT $7
"""


def _outcome(row: Row) -> str:
    status = row["outcome"]
    evidence = row["evidence"]
    if status in {"failed", "linked"}:
        return str(status)
    if status == "platform" and not row.get("agent"):
        return "platform"
    if row.get("agent") and evidence.get("output") is not None:
        if status == "answered":
            return "answered"
        if status == "cited" and isinstance(evidence["output"], dict):
            citations = evidence["output"].get("citations")
            if isinstance(citations, list) and evidence.get("doc_id") and evidence["doc_id"] in citations:
                return "cited"
    return "unverified"


def _belongs(row: Row, link: Row) -> bool:
    if row["trace_id"] != link["trace_id"]:
        return False
    evidence = row["evidence"]
    for key in ("event_id", "warning_id"):
        if evidence.get(key) and evidence[key] != link[key]:
            return False
    tasks = evidence.get("task_unit_ids") or []
    if tasks and not set(tasks).intersection(link["task_unit_ids"]):
        return False
    return not link.get("shared_trace") or bool(evidence.get("event_id") or evidence.get("warning_id") or tasks)


def _summary(counts: Counter[str]) -> str:
    return "、".join(f"{label} {counts[key]} 条" for key, label in OUTCOMES.items() if counts[key])


def _source_details(link: Row) -> Row:
    archive = link.get("archive")
    if link.get("source_scope") == "replay" and archive and archive.get("published") is False:
        keys = ("record_id", "event_date", "hazard_type", "region_code", "case_ids", "suggested_level", "published", "notice")
        tasks = [
            {"task_unit_id": t["task_unit_id"], "objective": str(t.get("objective") or "")[:300]}
            for t in archive.get("tasks", [])
            if isinstance(t, dict) and t.get("task_unit_id") in link["task_unit_ids"]
        ]
        return {"archive": {**{k: archive.get(k) for k in keys}, "tasks": tasks}}
    # A saved rule hit is useful even if its input batch is lost. Never
    # populate dataset_consumption or infer a batch from its time or value.
    hits = link.get("recorded_hits")
    if not isinstance(hits, list) or not hits:
        return {}
    executions = link.get("executions") or []
    return {
        **({"workflow_receipt": executions[0]} if len(executions) == 1 else {}),
        "recorded_triggers": [
            {k: hit.get(k) for k in ("rule_id", "hazard_type", "region_code", "observed_at")}
            for hit in hits[:64]
            if isinstance(hit, dict) and hit.get("rule_id")
        ],
    }


def _stage_rows(link: Row, items: list[Row]) -> list[Row]:
    actual = {stage["name"]: stage for stage in link["stages"] or []}
    result = []
    for name in STAGE_ORDER:
        stage = actual.get(name, {})
        indexes = [i for i, row in enumerate(items) if row["stage"] == name and _belongs(row, link)]
        counts = Counter(str(items[i]["usage"]) for i in indexes)
        result.append(
            {
                "name": name,
                "mode": stage.get("mode"),
                "ok": stage.get("ok"),
                "latency_ms": stage.get("latency_ms"),
                "recorded": bool(stage),
                "receipt_indexes": indexes,
                "outcomes": dict(counts),
                "summary": _summary(counts),
            }
        )
    return result


def assemble(
    links: list[Row],
    rows: list[Row],
    *,
    trace: str | None,
    event: str | None,
    warning: str | None,
    task: str | None,
    limit: int,
    truncated: bool = False,
) -> Row:
    items: list[Row] = []
    for row in rows:
        evidence = row["evidence"]
        if trace and event and (row["trace_id"] != trace or evidence.get("event_id") not in (None, event)):
            continue
        if task and evidence.get("task_unit_ids") and task not in evidence["task_unit_ids"]:
            continue
        direct = (
            (trace and not event and trace == row["trace_id"])
            or (event and event == evidence.get("event_id"))
            or (warning and warning == evidence.get("warning_id"))
            or (task and task in (evidence.get("task_unit_ids") or []))
        )
        matches = [link for link in links if _belongs(row, link)]
        if not direct and len(matches) != 1:
            continue
        if links and not matches and any(link["trace_id"] == row["trace_id"] for link in links):
            # Contradictory event/task IDs or older, ambiguous trace-only receipt.
            continue
        if len(items) >= limit:
            truncated = True
            break
        usage = _outcome(row)
        if task and not direct and usage == "cited":
            # Legacy receipts store a plan-wide citation list only.
            usage = "linked"
        items.append(
            {
                **row,
                "usage": usage,
                "relation": "direct" if direct else "chain",
                "record_ids": evidence.get("record_ids") or ([evidence["record_id"]] if evidence.get("record_id") else []),
                "href": f"/data-processing?dataset={row['dataset_id']}&panel=storage&trace={row['trace_id']}",
            }
        )
    groups = [
        {
            **{key: link.get(key) for key in ("trace_id", "event_id", "warning_id", "task_unit_ids", "ok", "acted")},
            "source_scope": chain_source(link),
            **_source_details(link),
            "stages": _stage_rows(link, items),
        }
        for link in links
    ]
    counts = Counter(item["usage"] for item in items)
    summary = _summary(counts)
    return {
        "items": items,
        "links": groups,
        "batches": [],
        "truncated": truncated,
        "state": "partial" if truncated else "ready" if items else "missing",
        "summary": (summary or "暂无可核实的数据使用回执") + ("（仅显示部分记录）" if truncated else ""),
    }


def _steps(steps: list[Row]) -> list[Row]:
    return [
        {**{key: step.get(key) for key in ("id", "tool", "duration_ms", "kept", "rejected")}, "error_count": len(step.get("errors") or [])}
        for step in steps
    ]


async def _batches(conn: Any, items: list[Row]) -> list[Row]:
    # Fetch once for all selected receipts. Only expose whitelisted step metadata.
    ids = {item.get(key) for item in items for key in ("batch_id", "source_batch_id") if item.get(key)}
    ids.update(item["evidence"]["import_batch_id"] for item in items if item.get("evidence", {}).get("import_batch_id"))
    if not ids:
        return []
    job_ids = []
    for key in ids:
        try:
            job_ids.append(UUID(str(key)))
        except ValueError:
            continue  # live telemetry batch ids aren't job UUIDs
    jobs = {
        str(row["id"]): row
        for row in await conn.fetch(
            """
        SELECT id,dataset_id,operation,input_version,status,steps,result->>'version' AS version,
               result#>>'{trace,trace_id}' AS trace_id
        FROM dataset_jobs WHERE id=ANY($1::uuid[]) AND status='succeeded'
    """,
            job_ids,
        )
    }
    rounds = {
        row["id"]: row["detail"]["stages"]
        for row in await conn.fetch("SELECT id,detail FROM dataset_telemetry_rounds WHERE id=ANY($1::text[])", list(ids))
    }
    batches: dict[str, Row] = {}
    for item in items:
        dataset, version = item["dataset_id"], item["version"]
        item["batch_refs"] = []
        imported = item.get("evidence", {}).get("import_batch_id")
        for key in dict.fromkeys((item.get("batch_id"), item.get("source_batch_id"), imported)):
            if not key:
                continue
            job = jobs.get(key)
            if job and job["dataset_id"] == dataset and job["version"] == version:
                if job["operation"] == "replay":
                    if job["trace_id"] != item["trace_id"] or job["input_version"] != version:
                        continue
                elif key != item.get("source_batch_id") and not (key == imported and job["operation"] == "import"):
                    continue
                source = item["evidence"].get("drill_source")
                if (
                    source
                    and key == item["batch_id"]
                    and not any(
                        original.get("path") == source.get("file") and original.get("sha256") == source.get("sha256")
                        for step in job["steps"]
                        if step.get("id") == "source"
                        for original in step.get("output") or []
                    )
                ):
                    continue
                batches[key] = {
                    "dataset_id": dataset,
                    "version": version,
                    "batch_id": key,
                    "operation": job["operation"],
                    "steps": _steps(job["steps"]),
                    "href": f"/api/v1/datasets/{dataset}/jobs/{key}",
                }
            elif key in rounds and dataset in {"telemetry", "drills"} and version == "runtime":
                stages = rounds[key]
                if not any(
                    sample.get("trace_id") == item["trace_id"]
                    and (stage["key"] != "drill_chain" or sample.get("event_id") == item["evidence"].get("event_id"))
                    for stage in stages
                    if stage["key"] == ("drill_chain" if dataset == "drills" else "live_chain")
                    for sample in stage["result_samples"]
                ):
                    continue
                batches[key] = {
                    "dataset_id": dataset,
                    "version": version,
                    "batch_id": key,
                    "operation": "ingest",
                    "href": f"/api/v1/telemetry/processing/{key}",
                    "steps": [{"id": s["key"], "status": s["status"], "duration_ms": s["duration_ms"]} for s in stages],
                }
            else:
                continue
            item["batch_refs"].append(key)
    return list(batches.values())


def _drill_source(link: Row, items: list[Row], batches: list[Row]) -> Row | None:
    """Only reconstruct a historical drill from the receipts of this exact event."""
    if link.get("source_scope") != "drill" or not link.get("warning_id") or not link.get("event_id"):
        return None
    rows = [row for row in items if _belongs(row, link)]
    events = [row for row in rows if row["dataset_id"] == "nasa-glc"]
    if not events:
        return None
    first = events[0]
    source = first["evidence"].get("drill_source")
    if not isinstance(source, dict) or not source.get("record_id") or source.get("quality") != "ok":
        return None
    if not link.get("ok") or not link.get("acted") or not all(stage.get("recorded") and stage.get("ok") for stage in link["stages"]):
        return None
    if len(events) != len(STAGE_ORDER) or {row["stage"] for row in events} != set(STAGE_ORDER):
        return None
    imported = first["evidence"].get("import_batch_id")
    jobs = {b["batch_id"]: b for b in batches if b["dataset_id"] == "nasa-glc" and b["version"] == first["version"]}
    if jobs.get(first["batch_id"], {}).get("operation") != "clean" or jobs.get(imported, {}).get("operation") != "import":
        return None
    for row in events:
        if (
            row["evidence"].get("drill_source") != source
            or row["record_ids"] != [source["record_id"]]
            or row["evidence"].get("event_id") != link["event_id"]
            or row["version"] != first["version"]
            or row["batch_id"] != first["batch_id"]
            or row["evidence"].get("import_batch_id") != imported
            or imported not in row["batch_refs"]
        ):
            return None
    cases = [row for row in rows if row["dataset_id"] == "knowledge-cases"]
    expected = set(source.get("case_ids") or [])
    if not expected or any(row["batch_status"] != "verified" or row["usage"] in {"failed", "unverified"} for row in rows):
        return None
    for stage in STAGE_ORDER:
        if {key for row in cases if row["stage"] == stage for key in row["record_ids"]} != expected:
            return None
    fields = ("record_id", "event_date", "hazard_type", "csv_record", "sha256", "file", "quality", "suggested_level", "case_ids")
    if not all(source.get(k) for k in fields):
        return None
    return {**{k: source[k] for k in fields}, "version": first["version"], "batch_id": first["batch_id"]}


async def read_lineage(
    conn: Any,
    *,
    trace: str | None,
    event: str | None,
    warning: str | None,
    task: str | None,
    limit: int,
    allowed: list[str],
    research: bool,
) -> Row:
    raw = await conn.fetch(_CHAINS, trace, event, warning, task, allowed, research)
    links = [dict(row) for row in raw[:50]]
    traces = list({link["trace_id"] for link in links} | ({trace} if trace else set()))
    rows = await conn.fetch(_RECEIPTS, traces, event, warning, task, allowed, research, limit + 1)
    report = assemble(
        links,
        [dict(row) for row in rows],
        trace=trace,
        event=event,
        warning=warning,
        task=task,
        limit=limit,
        truncated=len(raw) > 50 or len(rows) > limit,
    )
    report["batches"] = await _batches(conn, report["items"])
    for row in report["items"]:
        row["batch_status"] = "verified" if row.get("batch_id") in row.get("batch_refs", []) else "missing"
    for link, stored in zip(report["links"], links, strict=True):
        if not stored.get("archive_drill") and not any(r["evidence"].get("drill_source") and _belongs(r, link) for r in report["items"]):
            continue
        source = _drill_source(link, report["items"], report["batches"]) if stored.get("archive_drill") else None
        if source and not report["truncated"]:
            link["drill_source"] = source
        else:
            report.update(state="partial", summary="历史演练的原件、案例或阶段回执不完整，请核对原批次。")
    return report
