"""Read-only evidence for the Assistant S0 baseline on a local disposable copy.

Run against the production preview and the matching temporary PostgreSQL container.
No drill, research creation, confirmation, or external model call is made.
Write a fresh JSON report, never raw questions from users, credentials or business IDs.
Use --review OLD.json instead of --url and --snapshot-container to reassess a
saved snapshot locally. Exit 1 indicates inconsistent evidence or a technical
error, 2 insufficient evidence, 0 ready for manual review only.
Default scope uses available datasets. --require-field restores the field
sample requirement. Both scopes check actual alert sources and empty states.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from itertools import permutations
from pathlib import Path
from typing import Any

import httpx

if __package__:
    from .assistant_s0_rain import verify_era5
else:
    from assistant_s0_rain import verify_era5

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_TARGET = 10
SINGLES = (
    ("在线智能体有几个", "agent.list"),
    ("查询指标量测", "metric.report"),
    ("查询最近的预警", "warning.list"),
    ("查询最近的处置链路", "chain.list"),
    ("查询 540121 的站点台账", "station.list"),
    ("查询 540121 的历史灾害画像", "history.query"),
    ("查询最近的多智能体研究任务", "research.query"),
)
SQL = """
SELECT json_build_object(
  'postgres', current_setting('server_version'),
  'extensions', (SELECT json_object_agg(extname,extversion) FROM pg_extension WHERE extname IN ('postgis','vector')),
  'sources', (SELECT json_object_agg(source,n) FROM (SELECT source,count(*) n FROM telemetry_readings GROUP BY source) t),
  'warning_sources', (SELECT json_object_agg(k,n) FROM (
     SELECT CASE WHEN c.source_scope = 'replay' THEN 'replay'
           WHEN EXISTS (SELECT 1 FROM assistant_alerts a WHERE a.warning_id=w.warning_id AND a.drill) THEN 'drill'
           ELSE coalesce(c.source_scope,'unverified') END k,count(*) n FROM warnings w
     LEFT JOIN chain_runs c ON c.trace_id=w.trace_id AND c.event_id=w.event_id GROUP BY 1) t),
  'versions', (SELECT json_object_agg(dataset_id,version) FROM dataset_active),
  'jobs', (SELECT json_agg(json_build_array(dataset_id,id::text,operation,status,input_version)) FROM dataset_jobs),
  'records', (SELECT json_object_agg(dataset_id,n) FROM (
     SELECT r.dataset_id,count(*) n FROM dataset_records r JOIN dataset_active a
     USING(dataset_id,version) GROUP BY r.dataset_id) t),
  'usage', (SELECT json_agg(json_build_array(dataset_id,stage,outcome)) FROM dataset_consumption),
  'warning_ids', (SELECT json_agg(warning_id) FROM warnings),
  'spaces', (SELECT count(*) FROM handling_spaces),
  'profiles', (SELECT count(*) FROM site_profiles WHERE provenance->>'is_mock'='false'),
  'sampled_at', now())
"""


def snapshot(name: str) -> dict[str, Any]:
    if not re.fullmatch(r"aegis-s0-pg-[a-z0-9]+", name):
        raise ValueError("Expected the local isolated S0 PostgreSQL container")
    args = [
        "docker",
        "exec",
        "-e",
        "PGOPTIONS=-c default_transaction_read_only=on",
        name,
        "psql",
        "-X",
        "-qAt",
        "-U",
        "s0",
        "-d",
        "s0",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        SQL,
    ]
    return json.loads(subprocess.check_output(args, timeout=120))


def get(client: httpx.Client, path: str) -> dict[str, Any]:
    return client.get(path).raise_for_status().json()


def inspect_file(item: dict[str, Any]) -> str:
    path = (ROOT / item["path"]).resolve()
    if not path.is_relative_to(ROOT):
        return "mismatched"
    if not path.is_file():
        return "missing" if item.get("present") is False and not path.exists() else "mismatched"
    if item.get("present") is not True:
        return "mismatched"
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return "matched" if digest == item.get("sha256") and path.stat().st_size == item.get("bytes") else "mismatched"


def file_counts(files: list[dict[str, Any]], verified: set[str]) -> dict[str, int]:
    counts = {"matched": 0, "missing": 0, "mismatched": 0}
    for item in files:
        status = inspect_file(item)
        counts[status] += 1
        if status == "matched":
            verified.add(item["path"])
    return counts


def catalog_checks(client: httpx.Client, pg: dict[str, Any]) -> dict[str, Any]:
    data = get(client, "/api/v1/datasets")
    if data["storage"] != "postgres":
        raise RuntimeError("A PostgreSQL snapshot is required")
    assets = []
    verified = set()
    for item in data["items"]:
        files = item.get("files", [])
        active = item.get("active") or {}
        key = item["id"]
        assets.append(
            {
                "dataset": key,
                "version": item.get("version"),
                "files": len(files),
                **file_counts(files, verified),
                "originals": len(item.get("originals", [])),
                "originals_present": sum(x.get("present", False) for x in item.get("originals", [])),
                "active": active.get("version"),
                "active_rows": active.get("rows_count"),
                "version_matches": active.get("version") == (pg["versions"] or {}).get(key),
                "records_match": active.get("rows_count") == (pg["records"] or {}).get(key),
            }
        )
    jobs = []
    for key, job, op, status, version in pg["jobs"] or []:
        if not re.fullmatch("[a-z0-9-]+", key) or not re.fullmatch("[a-f0-9-]{36}", job):
            raise ValueError("Unexpected dataset or job identifier")
        receipt = get(client, f"/api/v1/datasets/{key}/jobs/{job}")
        match = [receipt.get(k) for k in ("dataset_id", "id", "operation", "status", "input_version")] == [key, job, op, status, version]
        jobs.append(
            {
                "dataset": key,
                "operation": op,
                "status": status,
                "version": version,
                "has_error": bool(receipt.get("error")),
                "steps": len(receipt.get("steps") or []),
                "matched": match,
            }
        )
    return {"assets": assets, "verified_paths": len(verified), "jobs": jobs}


def chat(client: httpx.Client, text: str, expected: list[str]) -> dict[str, Any]:
    start = time.perf_counter()
    row: dict[str, Any] = {"question": text, "expected": expected, "terminal": "failed"}
    events = []
    try:
        with client.stream("POST", "/api/v1/assistant/chat", json={"message": text, "reporter": "值班员"}) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if time.perf_counter() - start > 35:
                    row["terminal"] = "timeout"
                    break
                if not line.startswith("data:"):
                    continue
                frame = json.loads(line[5:])
                if frame["type"] in ("result", "answer") and "first_frame_ms" not in row:
                    row["first_frame_ms"] = round((time.perf_counter() - start) * 1000, 3)
                events.append(frame)
                if frame["type"] == "done":
                    break
    except httpx.TimeoutException:
        row["terminal"] = "timeout"
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        row["error"] = type(exc).__name__
    row["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
    row["frames"] = [e["type"] for e in events]
    row["observed"] = [e.get("action") for e in events if e["type"] == "result"]
    row["limits"] = [e["args"]["limit"] for e in events if e["type"] == "intent" and "limit" in (e.get("args") or {})]
    if events and events[0]["type"] == "meta" and events[-1]["type"] == "done":
        if events[0].get("llm_configured") is not False or "proposal" in row["frames"]:
            raise RuntimeError("Unexpected model availability or write proposal. Stopped.")
        row["server_ms"] = events[-1]["latency_ms"]
        if "error" not in row["frames"] and any(e["type"] == "answer" and e.get("text", "").strip() for e in events):
            row["terminal"] = "complete"
    row["all_actions"] = row["terminal"] == "complete" and Counter(expected) == Counter(row["observed"])
    return row


def research_checks(client: httpx.Client) -> dict[str, Any]:
    runs = get(client, "/api/v1/hazards/runs?limit=100")["runs"]
    # The summary endpoint omits report_available. Count only distinct finished
    # runs with a report and evidence of agent activity as candidates for review.
    seen: set[str] = set()
    reports = 0
    scopes: set[tuple[str, str]] = set()
    for run in runs:
        key = run["run_id"]
        if not re.fullmatch(r"run_[a-f0-9]{16}", key) or key in seen:
            raise ValueError("Unexpected or duplicate research identifier")
        seen.add(key)
        detail = get(client, f"/api/v1/hazards/runs/{key}")
        if detail["run_id"] != key or detail["status"] != run["status"]:
            raise ValueError("Research detail does not match the snapshot")
        if detail["report_available"] is True:
            reports += 1
            if detail["status"] == "completed" and detail.get("events") and detail.get("agents"):
                # Re-running the same region and hazard for a comparison is
                # useful, but cannot fill multiple independent sample slots.
                region = (detail.get("region") or "").strip()
                hazard = (detail.get("hazard_type") or "").strip()
                if region and hazard:
                    scopes.add((region, hazard))
    return {
        "returned": len(runs),
        "statuses": dict(Counter(r["status"] for r in runs)),
        "reports": reports,
        "candidates": len(scopes),
    }


def measure(client: httpx.Client, pg: dict[str, Any]) -> dict[str, Any]:
    ready = get(client, "/readyz")
    caps = get(client, "/api/v1/assistant/capabilities")
    if ready.get("agent_runtime") != "real" or ready["status"] != "ready" or caps.get("llm_configured") is not False:
        raise RuntimeError("Use a ready isolated instance with real agents and no external model")
    catalog = catalog_checks(client, pg)
    warnings = get(client, "/api/v1/warnings?limit=1000&page=1")
    warning_ids = [x["warning_id"] for x in warnings["items"]]
    for offset in range(1000, warnings["total"], 1000):
        page = get(client, f"/api/v1/warnings?limit=1000&page={1 + offset // 1000}")
        warning_ids.extend(x["warning_id"] for x in page["items"])
    research = research_checks(client)
    overview = get(client, "/api/v1/overview")
    spaces = get(client, "/api/v1/spaces?open_only=false&limit=200")
    checks = {
        "warning_ids": len(warning_ids) == warnings["total"] and sorted(warning_ids) == sorted(pg["warning_ids"] or []),
        "spaces": spaces["count"] == min(pg["spaces"], 200),
        "versions": {a["dataset"]: a["active"] for a in catalog["assets"] if a["active"]} == (pg["versions"] or {}),
    }
    single = [chat(client, q, [a]) for q, a in SINGLES]
    pairs = [chat(client, q + "，并" + r, [a, b]) for (q, a), (r, b) in permutations(SINGLES, 2)]
    special = [
        chat(client, "查询最近 2 条预警，并查询最近 4 条处置链路", ["warning.list", "chain.list"]),
        chat(client, "查询波密最近的泥石流研究任务", ["research.query"]),
        chat(client, "目前有哪些现场告警待确认", ["warning.pending"]),
    ]
    rows = single + pairs + special
    return {
        "started_snapshot": pg["sampled_at"],
        "completed": datetime.now(UTC).isoformat(),
        "runtime": {
            "bus": ready["bus"],
            "agents": ready["agents_online"],
            "runtime": ready["agent_runtime"],
            "model": caps["llm_configured"],
            "actions": len(caps["actions"]),
        },
        "database": {k: pg[k] for k in ("postgres", "extensions", "sources", "warning_sources", "records", "usage", "profiles", "spaces")},
        "overview": {
            "alerts": overview["inbox"]["data"]["alerts"]["data"]["source_counts"],
            "stations": len(overview["monitoring"]["data"]["stations"]),
            "field_readings": len(overview["monitoring"]["data"]["readings"]),
            "unlocated_count": overview["monitoring"]["data"]["unlocated_count"],
        },
        "research": research,
        "catalog": catalog,
        "checks": checks,
        "routing": {
            "singles": sum(r["all_actions"] for r in single),
            "pairs": sum(r["all_actions"] for r in pairs),
            "pairs_one_result": sum(len(r["observed"]) == 1 for r in pairs),
            "terminals": dict(Counter(r["terminal"] for r in rows)),
            "submitted": len(rows),
        },
        "queries": rows,
    }


def review_files(report: dict[str, Any]) -> None:
    """Resolve ambiguous file totals only where today's catalog matches the saved snapshot."""
    from aegis.integrations.dataset_catalog import catalog

    local = catalog(ROOT)
    verified: set[str] = set()
    for saved in report["catalog"]["assets"]:
        item = local.get(saved["dataset"])
        if item is None or item.version != saved["version"] or len(item.files) != saved["files"]:
            raise ValueError("Catalog version changed. Collect a new snapshot instead of reclassifying it.")
        counts = file_counts(list(item.files), verified)
        if any(saved.get(k, v) != v for k, v in counts.items()):
            raise ValueError("File totals changed since the snapshot. Collect a new snapshot.")
        saved.update(counts)
    if len(verified) != report["catalog"]["verified_paths"]:
        raise ValueError("Verified path count changed since the snapshot")
    report["verified_locally_at"] = datetime.now(UTC).isoformat()


def assess(report: dict[str, Any], *, require_field: bool = False) -> int:
    """Screen candidates only. IDs, data quality, UI timings and provenance still need independent review."""
    catalog = report["catalog"]
    assets, jobs = catalog["assets"], catalog["jobs"]
    active = [a for a in assets if a["active"]]
    missing_files = [a["dataset"] for a in assets if a["missing"]]
    checks = report["checks"]
    checks.pop("files", None)  # Prior format combined missing files and failed digests.
    checks.update(
        jobs=all(j["matched"] for j in jobs) if jobs else None,
        records=all(a["records_match"] and a["version_matches"] for a in active) if active else None,
        present_file_integrity=all(not a["mismatched"] for a in assets) if any(a["matched"] or a["mismatched"] for a in assets) else None,
    )
    errors = [key for key, value in checks.items() if value is False]
    gaps = [key for key, value in checks.items() if value is None]
    routing = report["routing"]
    expected = len(SINGLES) ** 2 + 3
    if routing["submitted"] != expected or routing["terminals"] != {"complete": expected}:
        errors.append("incomplete_streams")
    required_missing = list(missing_files)
    optional = {}
    # IMERG is the optional grid overlay. A corrupt or active asset must not
    # be hidden by the independently verifiable station series.
    by_id = {a["dataset"]: a for a in assets}
    grid = by_id.get("gyirong-imerg")
    points = by_id.get("gyirong-era5")
    if (
        grid
        and not grid["active"]
        and grid["missing"] == grid.get("files") == 1
        and not grid["mismatched"]
        and not grid["matched"]
        and points
        and points["matched"] == points.get("files") == 1
        and not points["missing"]
        and not points["mismatched"]
    ):
        proof = verify_era5(ROOT)
        optional["gyirong-imerg"] = {"grid_verified": False, "era5": proof}
        if proof["verified"]:
            required_missing.remove("gyirong-imerg")
    if required_missing:
        gaps.append("missing_catalog_files")
    # Do not promote simulator telemetry, unverified warnings, modelled outputs
    # or a count of jobs (which can include retries and failures) to real cases.
    candidates = {
        "field_warnings": (report["database"]["warning_sources"] or {}).get("field", 0) if checks["warning_ids"] else 0,
        "data_records": sum(
            a["active_rows"] or 0
            for a in active
            if a["files"] and a["matched"] == a["files"] and a["records_match"] and a["version_matches"]
        ),
        "research_runs": report["research"].get("candidates", 0),
    }
    skipped = {} if require_field else {"field_warnings": "仅用现有数据集，跳过必须依赖真实现场观测、告警或处置回执的正例。"}
    required = {key: SAMPLE_TARGET for key in candidates if key not in skipped}
    deficits = {k: target - candidates[k] for k, target in required.items() if candidates[k] < target}
    gaps.extend(deficits)
    report["assessment"] = {
        "status": "technical_error" if errors else "blocked" if gaps else "manual_review",
        "candidate_target_per_domain": SAMPLE_TARGET,
        "scope": "with_field" if require_field else "available_datasets",
        "required_samples": required,
        "skipped": skipped,
        "skipped_count": len(skipped),
        "required_missing_file_datasets": required_missing,
        "optional_coverage": optional,
        "candidates": candidates,
        "shortfalls": deficits,
        "evidence_gaps": gaps,
        "missing_file_datasets": missing_files,
        "technical_errors": errors,
        "job_statuses": dict(Counter(j["status"] for j in jobs)),
        "automatic_promotion": False,
    }
    return 1 if errors else 2 if gaps else 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--url")
    mode.add_argument("--review", type=Path)
    p.add_argument("--snapshot-container")
    p.add_argument("--require-field", action="store_true", help="Also require independently verifiable field cases")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.out.exists():
        p.error("Use an unused report path")
    if args.review:
        if args.snapshot_container:
            p.error("Offline review does not accept a container")
        report = json.loads(args.review.read_text(encoding="utf-8"))
        review_files(report)
    else:
        if not args.snapshot_container or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", args.url):
            p.error("Use a local preview URL and an isolated snapshot container")
        with httpx.Client(base_url=args.url, trust_env=False, timeout=35) as client:
            report = measure(client, snapshot(args.snapshot_container))
    code = assess(report, require_field=args.require_field)
    with args.out.open("x", encoding="utf-8") as target:
        json.dump(report, target, ensure_ascii=False, indent=2)
    print(json.dumps({k: report[k] for k in ("assessment", "checks", "routing")}, ensure_ascii=False))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
