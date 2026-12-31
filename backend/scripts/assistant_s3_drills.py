"""Fresh duty ledgers from registered GLC rows. Only run inside the guarded S3 harness."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from scripts.assistant_s2_duty import STAGES, ask, inspect_chain

# Preselected independent dates. Do not substitute after seeing results.
EVENTS = {"nasa-glc:8964": "2016-06-18", "nasa-glc:6119": "2014-07-01", "nasa-glc:5039": "2013-07-06"}


async def exercise(ctn: Any, client: Any, out: Path, db: str) -> list[dict]:
    from aegis.integrations.archive_replay import prepare_event
    from aegis.pipeline.report_intake import report_signal

    cfg = ctn.settings
    if not (
        __debug__
        and cfg.env == "test"
        and cfg.bus_backend == "memory"
        and cfg.delivery_mode == "mock"
        and cfg.agent_runtime == "real"
        and not cfg.simulator_enabled
        and not cfg.llm_api_key
        and not cfg.hazard_llm_api_key
        and re.fullmatch(r"duty_[0-9a-f]{8}", db)
        and out.name == db.replace("_", "-")
    ):
        raise RuntimeError("Requires isolated S3 runtime")
    async with ctn.bundle.durability.acquire() as conn:
        assert await conn.fetchval("select current_database()") == db
        assert not await conn.fetchval("select exists(select from chain_runs)")
    drafts = json.loads((out / "archive-drafts.json").read_bytes())
    frozen = {row["record_id"]: row for row in drafts}
    rows = []
    for key, date in EVENTS.items():
        expected = frozen[key]
        steps: list[dict] = []
        clean = next(b for b in expected["batches"] if b["operation"] == "clean")
        parsed, refs, archive = await prepare_event(ctn.bundle.durability, ctn.datasets.root, clean["version"], key, steps.append)
        assert archive["event_date"] == expected["date"] == date and archive["csv_record"] == expected["csv_record"]
        assert clean["batch_id"] == refs[0]["batch_id"] == archive["source_batch_id"]
        source = {
            k: archive[k]
            for k in (
                "record_id",
                "event_date",
                "hazard_type",
                "csv_record",
                "file",
                "sha256",
                "normalized_record",
                "normalized_sha256",
                "suggested_level",
                "case_ids",
            )
        }
        source["quality"] = "ok"
        refs[0]["drill_source"] = source
        hits, verdict = report_signal(parsed, region=archive["region_code"], reporter=key, location=None)
        assert hits and verdict and not parsed.readings
        hits[0].evidence_refs.extend([f"date={date}", *[f"case={case}" for case in archive["case_ids"]]])
        verdict.data_provenance = verdict.data_provenance.model_copy(
            update={
                "data_kind": "mock",
                "is_mock": True,
                "method_version": "archive_drill.v1",
                "sources": [key, *archive["case_ids"]],
                "disclaimer": "历史资料独立演练，等级取自案例适用范围，未对外投递。",
            }
        )
        run = await ctn.chain.process(
            [], region_code=archive["region_code"], intake="archive_drill", preset_hits=hits, preset_verdict=verdict, data_inputs=refs
        )
        await ctn.bundle.durability.flush(timeout_ms=5000)
        t = run.as_dict()
        assert t["ok"] and t["acted"] and t["warning_id"] and t["task_units"], t["errors"]
        assert [s["name"] for s in t["stages"]] == STAGES and all(s["ok"] for s in t["stages"])
        assert run.warning and not run.warning.deliveries and run.warning.released_at
        assert t["reference_cases"] == archive["case_ids"] and t["risk"]["risk_level"] == archive["suggested_level"]
        assert t["stage_notes"]["data.drill"] and not t["stage_notes"].get("data.replay")
        assert all(t[field] != expected[field] for field in ("warning_id", "trace_id", "event_id"))
        assert not set(t["task_units"]).intersection(expected["tasks"])
        wid = t["warning_id"]
        report = await inspect_chain(client, "warning_id", wid)
        link = report["links"][0]
        question = f"预警 {wid} 为什么触发，还有哪些任务未完成？用的是哪批数据？"
        answer = await ask(client, question, "warning.explain")
        entry = {
            "source": source,
            "steps": steps,
            "trace": t,
            "question": question,
            "answer": answer,
            "lineage": report,
            "deliveries": run.warning.deliveries,
            "drill_at": run.warning.released_at,
        }
        (out / f"exercise-{key.split(':')[1]}.json").write_text(json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf8")
        print(
            "drill",
            key,
            wid,
            link["source_scope"],
            report["summary"],
            answer.get("scope"),
            answer.get("duty_check"),
            link.get("workflow_receipt"),
            flush=True,
        )
        assert link["source_scope"] == answer["scope"] == "drill"
        assert answer["duty_check"]["state"] == "ready"
        await verify_entry(client, entry, clean)
        rows.append(entry)
    for attr in ("warning_id", "trace_id", "event_id"):
        assert len({row["trace"][attr] for row in rows}) == len(EVENTS)
    assert sum(len(row["trace"]["task_units"]) for row in rows) == len({u for row in rows for u in row["trace"]["task_units"]})
    await check_gaps(ctn, out, rows[0])
    return rows


async def check_gaps(ctn: Any, out: Path, entry: dict) -> None:
    """Exercise PostgreSQL reads with isolated, rolled-back evidence faults."""
    from aegis.integrations.dataset_lineage import read_lineage

    wid, trace = entry["trace"]["warning_id"], entry["trace"]["trace_id"]
    checks = {}
    async with ctn.bundle.durability.acquire() as conn:

        async def read():
            return await read_lineage(
                conn, trace=None, event=None, warning=wid, task=None, limit=20, allowed=["nasa-glc", "knowledge-cases"], research=False
            )

        for key, mutation in {
            "missing_event": "evidence=evidence-'event_id'",
            "wrong_version": "version=version||'-other'",
            "wrong_hash": """evidence=jsonb_set(evidence, '{drill_source,sha256}', '"different"')""",
            "missing_case": "trace_id='trc_0000000000000000'",
            "unknown_source": "evidence=evidence-'drill_source'",
        }.items():
            tx = conn.transaction()
            await tx.start()
            try:
                dataset = "knowledge-cases" if key == "missing_case" else "nasa-glc"
                affected = await conn.execute(
                    f"UPDATE dataset_consumption SET {mutation} WHERE trace_id=$1 AND dataset_id=$2 AND stage='assess'",
                    trace,
                    dataset,
                )
                assert affected != "UPDATE 0"
                report = await read()
                assert report["state"] == "partial" and "drill_source" not in report["links"][0], key
                checks[key] = report["summary"]
            finally:
                await tx.rollback()
            assert (await read())["links"] == entry["lineage"]["links"]
    (out / "drill-gaps.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf8")


async def verify_entry(client: Any, entry: dict, clean: dict) -> None:
    source, report, t, answer = (entry[k] for k in ("source", "lineage", "trace", "answer"))
    link = report["links"][0]
    assert link["workflow_receipt"]["status"] == "succeeded" and link["drill_source"]["record_id"] == source["record_id"]
    assert report["state"] == "ready" and not report["truncated"]
    assert all(answer[k] == link[k] == t[k] for k in ("warning_id", "event_id", "trace_id"))
    assert source["record_id"] in answer["brief"] and "未对外投递" in answer["facts"] and "已发布" not in answer["brief"]
    assert answer["lineage"]["links"] == [link] and answer["lineage"]["batches"] == report["batches"]
    tasks = t["task_units"]
    check = answer["duty_check"]
    assert check["unknown"] == check["closed"] == 0 and check["open"] == len(tasks)
    assert tasks == link["task_unit_ids"] == [task["task_unit_id"] for task in check["tasks"]]
    assert all(task["status"] == "pending" for task in check["tasks"])
    assert len(report["batches"]) == 3 and clean in report["batches"]
    for batch in report["batches"]:
        job = (await client.get(batch["href"])).raise_for_status().json()
        assert job["status"] == "succeeded" and job["result"]["version"] == batch["version"]
        assert job["id"] == batch["batch_id"] and job["dataset_id"] == batch["dataset_id"]
        assert [s["id"] for s in batch["steps"]] == [s["id"] for s in job["steps"]]
        if batch["operation"] == "clean":
            steps = {s["id"]: s for s in job["steps"]}
            assert any(f["path"] == source["file"] and f["sha256"] == source["sha256"] for f in steps["source"]["output"])
            assert "_normalize_rows" in steps["transform"]["tool"] and steps["transform"]["rejected"] == 2
            assert steps["quality"]["kept"] > 0 and steps["quality"]["rejected"] is not None
    expected_usage = dict(zip(STAGES, ("platform", "platform", "answered", "linked", "linked"), strict=True))
    for stage in link["stages"]:
        assert stage["recorded"] and stage["ok"]
        receipts = [report["items"][i] for i in stage["receipt_indexes"]]
        assert {v for r in receipts for v in r["record_ids"]} == {source["record_id"], *source["case_ids"]}
        for row in receipts:
            assert row["trace_id"] == t["trace_id"] and row["evidence"]["event_id"] == t["event_id"]
            assert row["usage"] == expected_usage[stage["name"]] and row["batch_status"] == "verified"
            if stage["name"] in STAGES[2:]:
                assert row["agent"].startswith(stage["name"] + ".real")
    for field, identifier in [("event_id", t["event_id"]), ("trace_id", t["trace_id"]), *[("task_id", task) for task in tasks]]:
        other = await inspect_chain(client, field, identifier)
        assert other["links"] == [link] and other["batches"] == report["batches"]
        assert [r["id"] for r in other["items"]] == [r["id"] for r in report["items"]]
    for action, prefix, value in [("chain.explain", "链路追踪 ", t["trace_id"]), ("task.get", "查看任务单元 ", tasks[1])]:
        other = await ask(client, prefix + value, action)
        assert other["lineage"]["links"] == [link] and other["lineage"]["batches"] == report["batches"]
