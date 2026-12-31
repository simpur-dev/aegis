"""Isolated S3 diagnostics. Retain timings only, no credentials, SQL or result bodies."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from contextlib import ExitStack
from functools import wraps
from pathlib import Path
from time import perf_counter
from unittest.mock import patch


async def measure(client, out: Path) -> None:
    from asyncpg.pool import Pool

    from aegis.integrations.dataset_workbench import DatasetWorkbench
    from aegis.persistence.postgres import PostgresStore
    from aegis.services.assistant.executor import Executor
    from aegis.services.runs.store import RunStore

    samples = {}
    current: dict[str, float] = defaultdict(float)

    def timer(cls, name):
        original = getattr(cls, name)

        @wraps(original)
        async def call(*args, **kwargs):
            start = perf_counter()
            try:
                return await original(*args, **kwargs)
            finally:
                current[name] += (perf_counter() - start) * 1000
                current[name + "_calls"] += 1

        return patch.object(cls, name, call)

    summary = RunStore.summaries

    @wraps(summary)
    def summaries(*args, **kwargs):
        start = perf_counter()
        try:
            return summary(*args, **kwargs)
        finally:
            current["summaries"] += (perf_counter() - start) * 1000

    with ExitStack() as stack:
        for cls, names in (
            (Pool, ("_acquire", "release")),
            (PostgresStore, ("list_stations", "station_directory", "urgent_inbox", "record_access", "access_snapshot")),
            (DatasetWorkbench, ("station_references",)),
            (Executor, ("_execute",)),
        ):
            for name in names:
                if hasattr(cls, name):
                    stack.enter_context(timer(cls, name))
        stack.enter_context(patch.object(RunStore, "summaries", summaries))
        for action, query in (
            ("agent.list", "在线智能体有几个"),
            ("warning.pending", "目前有哪些现场告警待确认"),
            ("station.list", "查询 540121 的站点台账"),
            ("research.query", "查询最近的多智能体研究任务"),
        ):
            rows = []
            for i in range(55):
                current.clear()
                start = perf_counter()
                res = await client.post(
                    "/api/v1/assistant/chat",
                    headers={"X-Aegis-Project": "alpha"} if action == "research.query" else {},
                    json={"message": query, "progressive": True},
                )
                current["http"] = (perf_counter() - start) * 1000
                events = [json.loads(s[5:]) for s in res.raise_for_status().text.splitlines() if s.startswith("data:")]
                assert not events[0]["llm_configured"] and events[-1]["type"] == "done"
                results = [e for e in events if e["type"] == "result"]
                assert len(results) == 1 and results[0]["action"] == action
                if action == "research.query":
                    assert len(results[0]["research_runs"]) == 5
                current["server"] = events[-1]["latency_ms"]
                if i >= 5:
                    rows.append({k: round(v, 3) for k, v in current.items()})
            keys = sorted(set().union(*(row.keys() for row in rows)))
            aggregates = {k: [sorted(row.get(k, 0) for row in rows)[math.ceil(q * len(rows)) - 1] for q in (0.5, 0.95)] for k in keys}
            samples[action] = {"p50_p95": aggregates, "rows": rows}
            print(action, aggregates, flush=True)
    (out / "query-timings.json").write_text(json.dumps(samples, indent=2), encoding="utf8")
    await verify_proxy_points(client, out)


async def verify_proxy_points(client, out: Path) -> None:
    """An empty station ledger must never turn historical proxies into live stations."""
    import csv

    from scripts.assistant_s2_duty import process_asset

    metadata = (await client.get("/api/v1/datasets/stations")).raise_for_status().json()["dataset"]
    version = await process_asset(client, "stations", "import", metadata["version"])
    source = Path(__file__).resolve().parents[1] / "data/precip/stations.csv"
    checked = []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for point in csv.DictReader(stream):
            region = point["region_code"]
            answer = await client.post("/api/v1/assistant/chat", json={"message": f"查询 {region} 的站点台账"})
            frames = [json.loads(s[5:]) for s in answer.raise_for_status().text.splitlines() if s.startswith("data:")]
            result = next(f for f in frames if f["type"] == "result")
            assert result["action"] == "station.list" and not result["items"] and result["count"] == 0
            assert result["references"] == [
                {"record_id": point["station_id"], "region_code": region, "version": version, "name_zh": point["name_zh"]}
            ], result["references"]
            checked.extend(result["references"])
    assert len(checked) == 3
    (out / "historical-proxies.json").write_text(json.dumps(checked, ensure_ascii=False, indent=2), encoding="utf8")
