"""Exercise duty lineage against a disposable S2 PostgreSQL clone, offline.

From backend/ pass S2_DUTY_DSN pointing to 127.0.0.1:55493/duty_<8 hex chars>
as user s0 and --out ../.tmp-verify/assistant-s2/duty-<tag>. Writes a test
operator, keys and replay jobs only to this disposable clone. Never use prod.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import httpx

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/api/v1/datasets"
ACTOR = "s2-duty-verifier"
STAGES = ["perceive", "assess", "plan", "execute", "feedback"]


def offline(event: str, args: tuple[Any, ...]) -> None:
    if event == "socket.getaddrinfo" and args[0] not in (None, "localhost", "127.0.0.1", "::1"):
        raise OSError("S2: external resolution disabled")
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1", "localhost"):
        raise OSError("S2: network disabled")


def setup(out: Path) -> str:
    dsn = os.environ.pop("S2_DUTY_DSN", "")
    if not re.fullmatch(r"postgresql://s0:[a-zA-Z0-9_-]+@127\.0\.0\.1:55493/duty_[a-f0-9]{8}", dsn):
        raise ValueError("Only a disposable duty_<tag> PostgreSQL clone is accepted")
    if not out.is_relative_to((ROOT / ".tmp-verify").resolve()):
        raise ValueError("Use a scratch directory inside .tmp-verify")
    out.mkdir(exist_ok=True, parents=True)
    for key in list(os.environ):
        if key.startswith(("AEGIS_", "OPENAI_", "DEEPSEEK_", "LANGCHAIN_", "LANGSMITH_", "POSTGRES_", "OTEL_")):
            del os.environ[key]
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        OTEL_SDK_DISABLED="true",
        AEGIS_RECEIPT_DIR=str(out / "receipts"),
        AEGIS_HAZARD_RUNS_DB=str(out / "runs.sqlite"),
        AEGIS_HAZARD_REVIEW_DB=str(out / "reviews.sqlite"),
        AEGIS_HAZARD_CHECKPOINT_DB=str(out / "checkpoints.sqlite"),
        AEGIS_HAZARD_FEEDBACK_MEMORY=str(out / "memory.json"),
        AEGIS_HAZARD_LLM_ENABLED="0",
        AEGIS_WEATHER_MAP_ENABLED="0",
        AEGIS_WEATHER_LIVE_ENABLED="0",
        AEGIS_PRECIP_LIVE_ENABLED="0",
        AEGIS_AMAP_GEOCODE_ENABLED="0",
        AEGIS_SATELLITE_ENABLED="0",
        AEGIS_TERRAIN_ENABLED="0",
        AEGIS_LANDCOVER_ENABLED="0",
        AEGIS_ZONES_ENABLED="0",
        AEGIS_LITERATURE_ENABLED="0",
    )
    sys.addaudithook(offline)
    return dsn


async def ask(client: httpx.AsyncClient, message: str, action: str) -> dict[str, Any]:
    result = (await client.post("/api/v1/assistant/chat", json={"message": message, "reporter": "值班员"})).raise_for_status()
    frames = [json.loads(line[5:]) for line in result.text.splitlines() if line.startswith("data:")]
    found = [frame for frame in frames if frame["type"] == "result"]
    assert [row.get("action") for row in found] == [action] and frames[-1]["type"] == "done", (
        action,
        [(f["type"], f.get("action")) for f in frames],
    )
    assert all("evidence" not in row for row in found[0]["lineage"]["items"])
    return dict(found[0])


async def inspect_chain(client: httpx.AsyncClient, key: str, value: str) -> dict[str, Any]:
    report = (await client.get(f"{PREFIX}/lineage", params={key: value})).raise_for_status().json()
    assert not report["truncated"] and report["state"] in {"ready", "missing"}, report["state"]
    assert len(report["links"]) == 1 and [s["name"] for s in report["links"][0]["stages"]] == STAGES
    return dict(report)


async def replay(client: httpx.AsyncClient, row: dict[str, Any], *, ask_assistant: bool = True) -> dict[str, Any]:
    dataset, version, record = row["dataset_id"], row["version"], row["record"]
    basename = {
        "precip-daily": "backend/data/precip/station_daily.csv",
        "precip-hourly": "backend/data/precip/openmeteo/openmeteo_hourly.csv",
    }
    assert record["file"] == basename[dataset] and record["quality"] == "ok"
    with (ROOT / record["file"]).open(encoding="utf-8-sig") as source:
        original = list(csv.DictReader(source))[record["row"] - 1]
    assert original == record["original"]
    mm = float(original.get("precip_mm") or original["precip_mm_h"])
    assert mm == record["value"]
    when = row["occurred_at"]
    path = f"{PREFIX}/{dataset}/jobs"
    request = {
        "operation": "replay",
        "version": version,
        "request_key": str(uuid5(NAMESPACE_URL, f"s2:{dataset}/{version}/{row['record_id']}")),
        "replay": {
            "region_code": row["region_code"],
            "from_at": (when - timedelta(seconds=1)).isoformat(),
            "to_at": (when + timedelta(seconds=1)).isoformat(),
        },
    }
    job = (await client.post(path, json=request)).raise_for_status().json()
    for _ in range(180):
        job = (await client.get(f"{path}/{job['id']}")).raise_for_status().json()
        if job["status"] in ("succeeded", "failed"):
            break
        await asyncio.sleep(0.15)
    assert job["status"] == "succeeded", job["status"]
    trace = job["result"]["trace"]
    assert trace["stage_notes"]["data.replay"] and trace["ok"]
    report = await inspect_chain(client, "trace_id", trace["trace_id"])
    assert report == await inspect_chain(client, "event_id", trace["event_id"])
    link = report["links"][0]
    assert link["source_scope"] == "replay" and link["event_id"] == trace["event_id"]
    for stage, actual in zip(link["stages"], trace["stages"], strict=True):
        assert all(stage[key] == actual.get(key) for key in ("name", "mode", "ok", "latency_ms"))
        if stage["mode"] == "skipped":
            assert not stage["receipt_indexes"]
    items = [r for r in report["items"] if r["stage"] == "perceive" and r["batch_id"] == job["id"]]
    assert len(items) == 1
    item = items[0]
    assert item["dataset_id"] == dataset and item["version"] == version and item["usage"] == "answered"
    assert item["agent"].startswith("perceive.real") and item["batch_status"] == "verified"
    evidence = item["evidence"]
    assert evidence["record_ids"] == [row["record_id"]] and evidence["event_id"] == trace["event_id"]
    assert evidence["input"][0]["value"] == mm and evidence["input"][0]["source"] == f"replay:{dataset}"
    assert job["id"] in item["batch_refs"] and item["source_batch_id"] in item["batch_refs"]
    for b in report["batches"]:
        stored = (await client.get(b["href"])).raise_for_status().json()
        assert b["version"] == stored["result"]["version"] and b["dataset_id"] == stored["dataset_id"]
        assert [s["id"] for s in b["steps"]] == [s["id"] for s in stored["steps"]]
    if ask_assistant:
        frame = await ask(client, "链路追踪 " + trace["trace_id"], "chain.explain")
        assert frame["scope"] == "replay" and frame["lineage"]["batches"] == report["batches"]
        event_frame = await ask(client, "链路追踪 " + trace["event_id"], "chain.explain")
        assert event_frame["trace_id"] == trace["trace_id"] and event_frame["lineage"]["items"] == frame["lineage"]["items"]
    return {
        "dataset_id": dataset,
        "version": version,
        "row": record["row"],
        "mm": mm,
        "batch_id": job["id"],
        "trace_id": trace["trace_id"],
        "event_id": trace["event_id"],
        "agent": item["agent"],
        "usage": item["usage"],
        "warning_generated": bool(trace["warning_id"]),
        "batch_refs": item["batch_refs"],
        "batch_steps": {b["operation"]: [s["id"] for s in b["steps"]] for b in report["batches"]},
        "modes": [s["mode"] for s in link["stages"]],
    }


async def replay_archives(client: httpx.AsyncClient, out: Path, *, check_s3: bool = False) -> list[dict[str, Any]]:
    """Reconcile isolated drafts by all four IDs. Never count these as a past issuance."""
    from scripts.external_data.core import read_csv_rows
    from scripts.external_data.nasa_glc import TIBET_EXCLUSIONS, _normalize_rows

    path = f"{PREFIX}/nasa-glc"
    source = ROOT / "data/external/nasa-glc/raw/glc_export_rows.tibet_admin_labeled.csv"
    originals = read_csv_rows(source.read_bytes())
    expected = {r["record_id"]: r for r in _normalize_rows([r for r in originals if r["event_id"] not in TIBET_EXCLUSIONS])}
    events = (await client.get(path)).raise_for_status().json()["archive_events"]
    assert len(events) == len(expected) >= 10 and {e["record_id"] for e in events} == set(expected)
    checked = []
    for event in events:
        key, version = event["record_id"], event["version"]
        spec = {
            "operation": "replay",
            "version": version,
            "request_key": str(uuid5(NAMESPACE_URL, f"s2:archive/{version}/{key}")),
            "replay": {"record_id": key},
        }
        entry = (await client.post(path + "/jobs", json=spec)).raise_for_status().json()
        assert (await client.post(path + "/jobs", json=spec)).raise_for_status().json()["id"] == entry["id"]
        for _ in range(240):
            job = (await client.get(path + "/jobs/" + entry["id"])).raise_for_status().json()
            if job["status"] in ("succeeded", "failed"):
                break
            await asyncio.sleep(0.15)
        assert job["status"] == "succeeded", job["error"]
        a, t = job["result"]["archive"], job["result"]["trace"]
        original = expected[key]
        assert a["record_id"] == key and a["event_date"] == original["event"]["date"]
        assert originals[a["csv_record"] - 1]["event_id"] == original["source"]["event_id"]
        assert a["hazard_type"] == original["hazard"]["type"] == t["risk"]["hazard_type"]
        assert a["published"] is False and t["stage_notes"]["data.replay"] and t["ok"] and t["warning_id"]
        assert t["task_units"] and t["task_units"] == [u["task_unit_id"] for u in a["tasks"]]
        assert t["risk"]["risk_level"] == a["suggested_level"] and t["reference_cases"] == a["case_ids"]
        assert [s["name"] for s in t["stages"]] == STAGES and all(s["ok"] for s in t["stages"])
        assert "未投递" in t["stages"][-1]["note"]
        assert [s["id"] for s in job["steps"]] == ["archive-source", "archive-interpret", "replay-chain"]
        report = await inspect_chain(client, "warning_id", t["warning_id"])
        link = report["links"][0]
        assert report["state"] == "ready" and link["archive"]["published"] is False
        assert link["archive"]["record_id"] == key and link["source_scope"] == "replay"
        assert link["task_unit_ids"] == t["task_units"]
        assert {b["batch_id"] for b in report["batches"] if b["dataset_id"] == "nasa-glc"} == {
            entry["id"],
            a["source_batch_id"],
            a["import_batch_id"],
        }
        for b in report["batches"]:
            stored = (await client.get(b["href"])).raise_for_status().json()
            assert b["version"] == stored["result"]["version"] and b["dataset_id"] == stored["dataset_id"]
            assert b["steps"] and [s["id"] for s in b["steps"]] == [s["id"] for s in stored["steps"]]
        assert {item["stage"] for item in report["items"] if item["dataset_id"] == "nasa-glc"} == set(STAGES)
        for r in report["items"]:
            assert r["batch_status"] == "verified" and r["trace_id"] == t["trace_id"] and r["evidence"]["event_id"] == t["event_id"]
            if r["dataset_id"] == "nasa-glc":
                assert r["record_ids"] == [key] and r["version"] == version
            else:
                assert r["dataset_id"] == "knowledge-cases" and r["version"] == a["case_version"] and r["record_ids"][0] in a["case_ids"]
            assert (
                r["usage"]
                == {"assess": "platform", "perceive": "platform", "plan": "answered", "execute": "linked", "feedback": "linked"}[r["stage"]]
            )
        for field, ident in [("event_id", t["event_id"]), ("trace_id", t["trace_id"]), *[("task_id", u) for u in t["task_units"]]]:
            result = await inspect_chain(client, field, ident)
            assert result["links"] == [link] and result["batches"] == report["batches"]
            assert [r["id"] for r in result["items"]] == [r["id"] for r in report["items"]]
        for action, prefix, ident in [
            ("warning.explain", "解释预警", t["warning_id"]),
            ("chain.explain", "链路追踪", t["trace_id"]),
            ("task.get", "查看任务单元", t["task_units"][0]),
        ]:
            answer = await ask(client, prefix + " " + ident, action)
            assert answer["scope"] == "replay" and answer["found"] and answer["published"] is False
            assert answer["lineage"]["batches"] == report["batches"] and key in answer["brief"] and "未发布" in answer["brief"]
            assert answer["warning_id"] == t["warning_id"] and answer["event_id"] == t["event_id"]
        if check_s3:
            message = f"预警 {t['warning_id']} 为什么触发，还有哪些任务未完成？用的是哪批数据？"
            response = (await client.post("/api/v1/assistant/chat", json={"message": message, "progressive": True})).raise_for_status()
            frames = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
            assert frames[-1]["type"] == "done" and not any(f["type"] in ("error", "proposal") for f in frames)
            assert [f["seq"] for f in frames] == list(range(1, len(frames) + 1))
            [answer] = [f for f in frames if f["type"] == "result"]
            assert answer["action"] == "warning.explain" and answer["duty_check"]["state"] == "replay"
            assert "open" not in answer["duty_check"] and answer["published"] is False
            assert answer["task_unit_ids"] == t["task_units"] and answer["warning_id"] == t["warning_id"]
            assert answer["lineage"]["batches"] == report["batches"] and answer["lineage"]["links"] == [link]
        checked.append(
            {
                "record_id": key,
                "date": a["event_date"],
                "hazard": a["hazard_type"],
                "csv_record": a["csv_record"],
                "warning_id": t["warning_id"],
                "trace_id": t["trace_id"],
                "event_id": t["event_id"],
                "tasks": t["task_units"],
                "job": entry["id"],
                "batches": report["batches"],
                "usage": dict(Counter(r["usage"] for r in report["items"])),
            }
        )
    for field in ("job", "warning_id", "trace_id", "event_id"):
        assert len({x[field] for x in checked}) == len(checked)
    (out / "archive-drafts.json").write_text(json.dumps(checked, indent=2, ensure_ascii=False), encoding="utf-8")
    return checked


async def check(ctn: Any, client: httpx.AsyncClient, out: Path) -> None:
    pool = ctn.bundle.durability
    counts = """SELECT (SELECT count(*) FROM warnings) AS warnings,(SELECT count(*) FROM chain_runs) AS chains,
              (SELECT count(*) FROM standardized_task_units) AS tasks,
              (SELECT count(*) FROM workflow_instances) AS workflows,
              (SELECT count(*) FROM warning_receipts) AS deliveries,
              (SELECT count(*) FROM handling_tasks) AS handling,
              (SELECT count(*) FROM assistant_alerts) AS alerts"""
    async with pool.acquire() as conn:
        extensions = {
            r["extname"]: r["extversion"]
            for r in await conn.fetch("SELECT extname,extversion FROM pg_extension WHERE extname IN ('postgis','vector')")
        }
        assert len(extensions) == 2
        before = dict(await conn.fetchrow(counts))
        existing = await conn.fetch(
            """SELECT id,result#>>'{trace,trace_id}' AS trace_id,result#>>'{trace,event_id}' AS event_id
            FROM dataset_jobs WHERE operation='replay' AND status='succeeded' AND requested_by<>$1""",
            ACTOR,
        )
        historical = await conn.fetch("""SELECT c.trace_id,c.event_id,c.warning_id,c.task_unit_ids,c.stages,
            coalesce(a.drill,false) AS drill,c.source_scope
            FROM chain_runs c JOIN warnings w USING(warning_id,event_id,trace_id)
            LEFT JOIN assistant_alerts a USING(warning_id)
            WHERE coalesce(a.drill,false) OR c.source_scope IN ('unverified','drill','replay')
            ORDER BY c.finished_at DESC""")
        records = await conn.fetch("""WITH ranked AS (
          SELECT dataset_id,version,record_id,region_code,occurred_at,record,
                 row_number() over (partition by dataset_id order by (record->>'value')::float DESC,occurred_at,record_id) AS n
          FROM dataset_records JOIN dataset_active USING(dataset_id,version)
          WHERE dataset_id IN ('precip-daily','precip-hourly') AND record->>'quality'='ok')
          SELECT * FROM ranked WHERE n<=5 ORDER BY dataset_id,n""")
    assert len(historical) >= 10 and len(records) == 10
    gaps = []
    for old in existing:
        stored = await inspect_chain(client, "event_id", old["event_id"])
        assert stored["links"][0]["trace_id"] == old["trace_id"]
        assert any(str(old["id"]) in item["batch_refs"] for item in stored["items"])
    checked: Counter[str] = Counter()
    for row in historical:
        report = await inspect_chain(client, "warning_id", row["warning_id"])
        link = report["links"][0]
        assert all(link[k] == row[k] for k in ("trace_id", "event_id", "warning_id", "task_unit_ids"))
        assert all(
            all(stage[k] == expected.get(k) for k in ("mode", "ok", "latency_ms"))
            for stage, expected in zip(link["stages"], row["stages"], strict=True)
        )
        for task_id in row["task_unit_ids"]:
            assert (await inspect_chain(client, "task_id", task_id))["links"] == report["links"]
        if row["drill"] or row["source_scope"] == "drill":
            assert link["source_scope"] == "drill"
            for action, phrase, ident in [
                ("warning.explain", "解释预警", row["warning_id"]),
                ("chain.explain", "链路追踪", row["trace_id"]),
                ("task.get", "查看任务单元", row["task_unit_ids"][0]),
            ]:
                frame = await ask(client, f"{phrase} {ident}", action)
                assert frame["lineage"]["links"] == report["links"] and frame["lineage"]["state"] == report["state"]
                if action == "task.get":
                    assert frame["task"]["task_unit_id"] == ident
                else:
                    assert frame["found"] and frame["warning_id"] == row["warning_id"]
                    assert frame["trace_id"] == row["trace_id"] and frame["event_id"] == row["event_id"]
                    assert frame["task_unit_ids"] == row["task_unit_ids"]
                checked[action] += 1
        gaps.append(
            {
                "scope": link["source_scope"],
                "warning_id": row["warning_id"],
                "trace_id": row["trace_id"],
                "event_id": row["event_id"],
                "tasks": len(row["task_unit_ids"]),
                "steps": len(row["stages"]),
                "receipts": len(report["items"]),
                "batches": len(report["batches"]),
                "state": report["state"],
            }
        )
    assert len(checked) == 3 and min(checked.values()) >= 5
    print("Historical checks", dict(checked), flush=True)
    (out / "duty-gaps.json").write_text(json.dumps(gaps, indent=2, ensure_ascii=False), encoding="utf-8")
    replays = [await replay(client, dict(row)) for row in records]
    drafts = await replay_archives(client, out)
    assert len({r["batch_id"] for r in replays}) == len({r["trace_id"] for r in replays}) == 10
    async with pool.acquire() as conn:
        after = dict(await conn.fetchrow(counts))
    assert before == after
    summary = {
        "extensions": extensions,
        "before": before,
        "after": after,
        "historical": dict(Counter(g["state"] for g in gaps)),
        "historical_task_links": sum(g["tasks"] for g in gaps),
        "previous_replays": len(existing),
        "tools": dict(checked),
        "verified_replays": len(replays),
        "verified_unpublished_drafts": len(drafts),
        "draft_task_links": sum(len(row["tasks"]) for row in drafts),
        "records_by_dataset": dict(Counter(r["dataset_id"] for r in replays)),
        "new_warning_ids": sum(r["warning_generated"] for r in replays),
        "zero_values": sum(r["mm"] == 0 for r in replays),
    }
    (out / "duty-replays.json").write_text(json.dumps(replays, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary), flush=True)


async def process_asset(client: httpx.AsyncClient, dataset: str, operation: str, version: str) -> str:
    path = f"{PREFIX}/{dataset}/jobs"
    spec = {"operation": operation, "version": version, "request_key": str(uuid5(NAMESPACE_URL, f"s3:{dataset}/{operation}/{version}"))}
    job = (await client.post(path, json=spec)).raise_for_status().json()
    for _ in range(400):
        job = (await client.get(path + "/" + job["id"])).raise_for_status().json()
        if job["status"] == "succeeded":
            return str(job["result"]["version"])
        if job["status"] == "failed":
            raise RuntimeError(job["error"])
        await asyncio.sleep(0.15)
    raise TimeoutError(f"{dataset} {operation}")


async def verify_s3_archives(ctn: Any, client: httpx.AsyncClient, out: Path) -> None:
    """Bootstrap only public offline cases in a new, empty test DB. No production clone required."""
    await process_asset(client, "knowledge-cases", "import", ctn.datasets.asset("knowledge-cases").version)
    cleaned = await process_asset(client, "nasa-glc", "clean", ctn.datasets.asset("nasa-glc").version)
    await process_asset(client, "nasa-glc", "import", cleaned)
    verified = await replay_archives(client, out, check_s3=True)
    print(f"S3 archive drafts {len(verified)}, tasks {sum(len(r['tasks']) for r in verified)}, no dispatch")


async def main(
    out: Path,
    *,
    s3: bool = False,
    after_archives: Callable[[Any, httpx.AsyncClient, Path], Awaitable[None]] | None = None,
) -> None:
    dsn = setup(out)
    from aegis.config import Settings

    Settings.model_config["env_file"] = None
    from aegis.api.app import create_app
    from aegis.container import create_container

    config = Settings(
        env="test",
        store_backend="postgres",
        pg_dsn=dsn,
        bus_backend="memory",
        agent_runtime="real",
        simulator_enabled=False,
        operator_key_auth_enabled=True,
        pg_apply_migrations_on_start=s3,
        delivery_mode="mock",
        retrieval_enabled=False,
    )
    assert not config.llm_api_key and not config.hazard_llm_api_key and not config.simulator_enabled
    ctn = create_container(config, with_simulator=False)
    await ctn.start(with_mock_agents=False, with_ingest_loop=False)
    try:
        assert ctn.datasets.ready and ctn.operator_auth and ctn.operator_auth.enabled and ctn.bundle.durability
        async with ctn.bundle.durability.acquire() as conn:
            assert await conn.fetchval("SELECT current_database()") == dsn.rsplit("/", 1)[1]
            await conn.execute(
                """INSERT INTO operators(operator_id,display_name,role,active)
                VALUES($1,'S2 Duty Verification','lead',true) ON CONFLICT DO NOTHING""",
                ACTOR,
            )
            await conn.execute(
                """INSERT INTO access_people(operator_id,person_id,duty_enabled)
                VALUES($1,$1,true) ON CONFLICT DO NOTHING""",
                ACTOR,
            )
        issued = await ctn.operator_auth.issue_key(ACTOR)
        try:
            transport = httpx.ASGITransport(app=create_app(config, container=ctn))
            headers = {"X-Aegis-Operator": ACTOR, "X-Aegis-Operator-Key": issued.plaintext}
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers=headers, trust_env=False) as client:
                if s3:
                    await verify_s3_archives(ctn, client, out)
                    if after_archives is not None:
                        await after_archives(ctn, client, out)
                else:
                    await check(ctn, client, out)
        finally:
            await ctn.operator_auth.revoke_key(ACTOR, issued.key.key_id)
    finally:
        await ctn.shutdown()


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "backend"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--s3-archives", action="store_true", help="Only bootstrap NASA GLC and knowledge cases in a fresh test database")
    args = parser.parse_args()
    asyncio.run(main(args.out.resolve(), s3=args.s3_archives))
