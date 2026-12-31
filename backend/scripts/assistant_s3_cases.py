"""Independent object checks. Only invoked from the disposable S3 verifier.

Freeze groups and object slots before sending questions. Never count a rerun of
a previously seen object as another independent case. Faults affect only the
named read in this process. Reports stay in the private verifier directory.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from scripts import assistant_s2_duty as duty

PROJECT = {"X-Aegis-Project": "paper"}
KINDS = ("parallel", "dependent", "clarification", "partial")
REGIONS = (
    "南木林县",
    "江孜县",
    "定日县",
    "萨迦县",
    "拉孜县",
    "昂仁县",
    "谢通门县",
    "白朗县",
    "仁布县",
    "康马县",
    "仲巴县",
    "亚东县",
    "聂拉木县",
    "萨嘎县",
    "岗巴县",
    "卡若区",
    "江达县",
    "贡觉县",
    "类乌齐县",
    "丁青县",
)
# Distinct research subjects for the second cohort, including five previously
# seen counties with a different hazard and an independently produced terrain study.
TERRAIN = (
    "桑珠孜区",
    "定结县",
    "吉隆县",
    "察雅县",
    "八宿县",
    "左贡县",
    "芒康县",
    "洛隆县",
    "边坝县",
    "巴宜区",
    "工布江达县",
    "米林县",
    "墨脱县",
    "察隅县",
    "朗县",
    "江孜县",
    "定日县",
    "萨迦县",
    "拉孜县",
    "南木林县",
)
HAZARDS = (("debris_flow", "泥石流"), ("avalanche", "雪崩"), ("lake_outburst", "冰湖溃决"), ("landslide", "滑坡"), ("rockfall", "崩塌危岩"))
ROOT = Path(__file__).resolve().parents[2]


# New subject pairs, distinct from the March terrain group. Reuse neither
# its runs nor its dates. Four counties recur with a different research hazard.
ADDITIONAL = (*REGIONS[5:], "波密县", "八宿县", "朗县", "萨迦县", "边坝县")
FRESH = TERRAIN[1:] + TERRAIN[:1]
INDEPENDENT = TERRAIN[2:12] + TERRAIN[13:17] + TERRAIN[12:13] + TERRAIN[17:] + TERRAIN[:2]


def subjects(holdout):
    if holdout == "independent":
        return INDEPENDENT
    if holdout == "fresh":
        return FRESH
    if holdout == "additional":
        return ADDITIONAL
    return TERRAIN if holdout else REGIONS


def freeze(out: Path, holdout):
    files = [
        *sorted((ROOT / "backend/src/aegis/services/assistant").rglob("*.py")),
        ROOT / "backend/src/aegis/api/assistant_api.py",
        ROOT / "backend/src/aegis/api/access.py",
        ROOT / "backend/src/aegis/container.py",
        ROOT / "backend/src/aegis/pipeline/workflow_chain.py",
        ROOT / "backend/src/aegis/pipeline/stages.py",
        ROOT / "backend/src/aegis/integrations/archive_replay.py",
        ROOT / "backend/src/aegis/integrations/dataset_lineage.py",
        ROOT / "backend/scripts/assistant_s3_drills.py",
        ROOT / "frontend/src/components/DatasetWorkbench.vue",
        ROOT / "frontend/src/api/datasets.ts",
        ROOT / "backend/src/aegis/integrations/dataset_workbench.py",
        ROOT / "backend/src/aegis/persistence/alerts.py",
        ROOT / "backend/src/aegis/persistence/geo.py",
        ROOT / "backend/src/aegis/persistence/postgres.py",
        ROOT / "frontend/src/api/access.ts",
        ROOT / "frontend/src/api/assistant.ts",
        ROOT / "frontend/src/composables/useAssistantSession.ts",
        ROOT / "frontend/src/components/assistant/AssistantPanel.vue",
        ROOT / "frontend/scripts/assistant-s3.mjs",
        ROOT / "frontend/scripts/assistant-s3-timing.mjs",
        ROOT / "backend/src/aegis/services/runs/store.py",
        ROOT / "backend/src/aegis/services/runs/service.py",
        ROOT / "backend/src/aegis/services/runs/evidence.py",
        ROOT / "backend/src/aegis/agents/hazards/terrain_catalog.py",
        ROOT / "backend/src/aegis/agents/hazards/literature.py",
        ROOT / "backend/src/aegis/agents/hazards/data_agent/tools/terrain_dem.py",
        ROOT / "backend/src/aegis/agents/hazards/data_agent/tools/terrain_features.py",
        ROOT / "backend/src/aegis/agents/hazards/data_agent/nodes/data_output_node.py",
        ROOT / "backend/src/aegis/agents/hazards/feedback_agent/study_audit.py",
        ROOT / "backend/scripts/terrain_skadi.json",
        ROOT / "backend/src/aegis/agents/hazards/research_agent/studies.py",
        ROOT / "backend/src/aegis/agents/hazards/offline_assets.py",
        ROOT / "backend/scripts/assistant_s3.py",
        Path(__file__),
        Path(duty.__file__),
    ]
    manifest = {
        "created": datetime.now(UTC).isoformat(),
        "routes": ["duty", "research"],
        "cases_per_kind": 5,
        "categories": KINDS,
        "duty": (
            "one row per UTC day starting May 2022"
            if holdout == "independent"
            else "one row per UTC day starting December 2022"
            if holdout == "fresh"
            else "one row per UTC day starting July 2022"
            if holdout == "additional"
            else "one row per UTC day starting March 2022"
            if holdout
            else "one row per month, oldest 20 months"
        ),
        "research": subjects(holdout),
        "study": "terrain" if holdout else "history",
        "local_dem": holdout,
        "hazards": HAZARDS,
        "pass_each": 19,
        "skip": ["live field"],
        "review": "automated only",
        "files": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
    }
    (out / "candidate.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")


async def rain_cases(ctn, client, holdout):
    dataset = "precip-daily"
    version = await duty.process_asset(client, dataset, "import", ctn.datasets.asset(dataset).version)
    async with ctn.bundle.durability.acquire() as conn:
        records = await conn.fetch(
            """
        SELECT DISTINCT ON (date_trunc($3::text,occurred_at at time zone 'UTC'))
               dataset_id, version, record_id, region_code, occurred_at, record
        FROM dataset_records
        WHERE dataset_id=$1 AND version=$2 AND occurred_at >= $4 AND record->>'quality'='ok' AND (record->>'value')::float BETWEEN 0 AND 5
        ORDER BY date_trunc($3::text,occurred_at at time zone 'UTC'), (record->>'value')::float DESC, occurred_at,record_id LIMIT 20""",
            dataset,
            version,
            "day" if holdout else "month",
            datetime(2022, {"fresh": 12, "additional": 7, "independent": 5}.get(holdout, 3), 1, tzinfo=UTC)
            if holdout
            else datetime(2019, 1, 1, tzinfo=UTC),
        )
    assert len(records) == 20
    cases = []
    for row in records:
        archive = await duty.replay(client, dict(row), ask_assistant=False)
        cases.append(archive)
    assert len({r["trace_id"] for r in cases}) == len({r["row"] for r in cases}) == 20
    return cases


async def create_case(client, ledger, region, hazard, label, holdout):
    kind = "terrain" if holdout else "history"
    title = "地形分析" if holdout else "历史"
    base = "/api/v1/hazards/runs"
    ids = []
    for focus in ("资料精度与溯源", "物源与出山口" if hazard == "debris_flow" else "区域分布与资料范围"):
        body = {
            "region": region,
            "hazard_types": [hazard],
            "study_kind": kind,
            "user_request": f"{region}{label}{title}研究，关注{focus}",
        }
        job = (await client.post(base, headers=PROJECT, json=body)).raise_for_status().json()["runs"][0]
        rid = job["run_id"]
        async with asyncio.timeout(120):
            while True:
                row = (await client.get(base + "/" + rid, headers=PROJECT)).raise_for_status().json()
                if row["status"] not in ("pending", "running"):
                    break
                await asyncio.sleep(0.25)
        # Undated catalogue records yield genuine partial studies. Retain them,
        # never promote them to a successful comparison or substitute a county.
        assert row["status"] in ("completed", "partial"), (region, row["status"])
        ids.append(rid)
    # Build the expected ordering independently, without calling the assistant query.
    raw = ledger._conn.execute(
        """SELECT r.run_id, e.receipt_json,r.result_json, r.status FROM runs r JOIN run_receipts e USING(run_id)
       JOIN research_ownership ON object_id=r.run_id WHERE project_id='paper' AND region=? AND hazard_type=?
       ORDER BY created_at DESC,run_id DESC""",
        (region, hazard),
    ).fetchall()
    assert len(raw) == 2 and set(ids) == {r[0] for r in raw}
    refs = []
    for rid, receipt, report, status in raw:
        frozen = json.loads(receipt)
        study = json.loads(report)["final_report"]["study"]
        assert study["region"] == region and study["kind"] == kind and study.get("sources")
        assert frozen["status"] == "verified" and frozen["inputs"] and frozen["outputs"]
        assert all(r["steps"] and r["version"] == study["version"] for r in frozen["inputs"])
        if holdout:
            window = study.get("terrain_window", {})
            tiles = [r for r in frozen["inputs"] if r["file"].endswith(".hgt.gz")]
            assert status == "completed" and window and not window["missing_tiles"], (
                region,
                status,
                study["summary"],
                study["limitations"],
            )
            assert window["valid"] == window["cells"] == window["width"] * window["height"]
            assert len(tiles) == len(window["tiles"]) > 0
            assert sum(r["terrain"]["tile_cells"] for r in tiles) - window["duplicate_posts"] == window["cells"]
            for item in tiles:
                name = Path(item["file"]).name.removesuffix(".hgt.gz")
                assert item["sha256"] == window["tiles"][name]["sha256"]
                assert any(step["tool"] == "terrain_dem.mosaic" for step in item["steps"])
                if item["dataset_id"] == "research-skadi":
                    assert item["artifact_sha256"] == study["terrain_manifest"]
            web = (await client.get(f"{base}/{rid}/evidence", headers=PROJECT)).raise_for_status().json()
            assert web["inputs"] == frozen["inputs"]
        refs.append(
            {
                **({"window": window, "terrain_receipts": tiles} if holdout else {}),
                "id": rid,
                "status": status,
                "metrics": study["metrics"],
                "limitations": study.get("limitations", []),
                "study_summary": study["summary"],
                "version": frozen["input_version"],
                "batch": frozen["inputs"][0]["batch_id"],
                "sources": [[r.get("excerpt_sha256") or r["sha256"], r["step"]] for r in frozen["inputs"]],
            }
        )
    return {"region": region, "hazard": label, "study": title, "runs": refs}


def questions(route, case):
    if route == "duty":
        subject = "链路追踪 " + case["trace_id"]
        return [
            subject + "，并查询在线智能体",
            subject + "，核对回放批次",
            subject + "，再查看第一个推演任务",
            subject + "，并查询指标量测",
        ]
    subject = "查询" + case["region"] + "最近两次" + case["hazard"] + case["study"] + "研究任务"
    other = "查看研究任务 " + case["runs"][1]["id"]
    return [
        subject + "，并" + other,
        subject + "，对比这两次研究的输入和结果，再查看差异回执",
        subject + "，再查询它的研究结果",
        subject + "，并" + other,
    ]


async def check_one(ctn, client, route, spec):
    kind, case = spec["kind"], spec["expected"]
    research = route == "research"
    target = ctn.assistant._registry.require("research.query" if research else "metric.report")
    execute = target.execute
    attempts = 0

    async def timeout(targets, params, ctx):
        nonlocal attempts
        if research and not params.run_id:
            return await execute(targets, params, ctx)
        attempts += 1
        raise TimeoutError("controlled S3 timeout")

    with patch.object(target, "execute", side_effect=timeout) if kind == "partial" else nullcontext():
        res = await client.post(
            "/api/v1/assistant/chat", headers=PROJECT if research else {}, json={"message": spec["question"], "progressive": True}
        )
    frames = [json.loads(s[5:]) for s in res.raise_for_status().text.splitlines() if s.startswith("data:")]
    assert frames[0]["llm_configured"] is False and frames[-1]["type"] == "done"
    assert all(f["turn_id"] == frames[0]["turn_id"] and f["seq"] == n for n, f in enumerate(frames, 1))
    assert not any(f["type"] in {"proposal", "error", "rejected"} for f in frames)
    intents = sorted([f for f in frames if f["type"] == "intent"], key=lambda f: f["step_index"])
    results = {f["step_index"]: f for f in frames if f["type"] == "result"}
    answer = frames[-2]
    spec["observed"] = {
        "source_links": [
            {key: r.get(key) for key in ("dataset_id", "run_id", "version", "batch_id", "input_index")}
            for frame in results.values()
            for r in frame.get("receipts", [])
        ],
        "subjects": [
            {"step": n, "trace": row.get("trace_id"), "runs": [x["run_id"] for x in row.get("research_runs", [])]}
            for n, row in results.items()
        ],
        "answer": answer.get("text", "")[:1000],
        "calls": [f.get("action") for f in intents],
        "dependencies": [f.get("depends_on") for f in intents],
        "attempts": attempts,
        "completed": answer.get("completed_steps"),
        "latency_ms": frames[-1]["latency_ms"],
    }
    total = 3 if research and kind == "dependent" else 2
    success = 1 if kind in ("partial", "clarification") else total
    assert answer["requested_steps"] == len(intents) == total and answer["completed_steps"] == success
    assert sorted(results) == list(range(1, success + 1))
    if kind == "partial":
        assert attempts == 2 and "已重试" in answer["text"]
    if kind == "clarification":
        assert intents[1]["action"] is None and "未完成" in answer["text"]
    if kind == "dependent":
        assert all(results[n]["depends_on"] == n - 1 for n in range(2, total + 1))
    left = results[1]
    if research:
        expected = case["runs"]
        ids = [x["id"] for x in expected]
        assert [x["run_id"] for x in left["research_runs"]] == ids
        assert [x["status"] for x in left["research_runs"]] == [x["status"] for x in expected]
        if kind == "parallel":
            assert [x["run_id"] for x in results[2]["research_runs"]] == ids[1:]
        if kind == "dependent":
            compare = results[2]["comparison"]
            assert all(r["status"] == "completed" for r in expected)
            assert compare["state"] == "verified" and compare["stages"]
            assert [(r["run_id"], r["version"], r["batches"]) for r in compare["runs"]] == [
                (r["id"], r["version"], [r["batch"]]) for r in expected
            ]
            refs = results[3]["receipts"]
            assert bool(refs) == (expected[0]["sources"] != expected[1]["sources"])
            for row in refs:
                run = expected[row["side"] - 1]
                assert (row["run_id"], row["version"], row["batch_id"]) == (run["id"], run["version"], run["batch"])
                assert [row["fingerprint"], row["step"]] == run["sources"][row["input_index"]]
    else:
        assert left["scope"] == "replay" and left["trace_id"] == case["trace_id"] and left["event_id"] == case["event_id"]
        assert any(
            r["batch_id"] == case["batch_id"]
            and r["version"] == case["version"]
            and r["agent"] == case["agent"]
            and r["usage"] == case["usage"]
            for r in left["lineage"]["items"]
        )
        if kind == "parallel":
            assert results[2]["action"] == "agent.list" and "online" in results[2]["agents"]
        if kind == "dependent":
            assert [r["batch_id"] for r in results[2]["receipts"]] == [case["batch_id"]]


async def evaluate(ctn, client, out, ledger, holdout=False):
    if holdout == "independent":
        assert len(set(INDEPENDENT)) == 20
        for group in (REGIONS, TERRAIN, ADDITIONAL, FRESH):
            assert all(region != old or i % 5 != j % 5 for i, region in enumerate(INDEPENDENT) for j, old in enumerate(group))
    if holdout == "fresh":
        assert len(set(FRESH)) == 20
        for group in (ADDITIONAL, TERRAIN):
            assert all(region != old or i % 5 != j % 5 for i, region in enumerate(FRESH) for j, old in enumerate(group))
    rain = await rain_cases(ctn, client, holdout)
    print("S3: 20 separate historical observation windows ready", flush=True)
    studies = []
    if holdout == "additional":
        assert len(set(ADDITIONAL)) == len(TERRAIN) == 20
        assert all(region != old or i % 5 != j % 5 for i, region in enumerate(ADDITIONAL) for j, old in enumerate(TERRAIN))
    for index, region in enumerate(subjects(holdout)):
        studies.append(await create_case(client, ledger, region, *HAZARDS[index % 5], holdout))
        if len(studies) % 5 == 0:
            print("S3 research pairs", len(studies), flush=True)
    path = out / "scenarios.json"
    groups = {
        name: [{"kind": KINDS[i // 5], "question": questions(name, case)[i // 5], "expected": case} for i, case in enumerate(cases)]
        for name, cases in [("duty", rain), ("research", studies)]
    }
    path.write_text(json.dumps(groups, ensure_ascii=False, indent=2), encoding="utf8")
    for route, items in groups.items():
        for item in items:
            try:
                await check_one(ctn, client, route, item)
                if item["kind"] == "partial":
                    # Fault injection has ended. Require actual service recovery
                    # before inducing the next independent fault; never clear the breaker.
                    headers = PROJECT if route == "research" else {}
                    prompt = "查看研究任务 " + item["expected"]["runs"][1]["id"] if headers else "查询指标量测"
                    resp = await client.post("/api/v1/assistant/chat", headers=headers, json={"message": prompt})
                    results = [json.loads(line[5:]) for line in resp.raise_for_status().text.splitlines() if line.startswith("data:")]
                    assert any(f["type"] == "result" and f["action"] == ("research.query" if headers else "metric.report") for f in results)
                    item["observed"]["recovered"] = True
                item["passed"] = True
            except (AssertionError, ValueError, KeyError, TypeError, IndexError) as exc:
                item.update(passed=False, reason=type(exc).__name__ + " " + str(exc)[:80])
        print(route, Counter(r["kind"] for r in items if r["passed"]), flush=True)
    (out / "scores.json").write_text(json.dumps(groups, ensure_ascii=False, indent=2), encoding="utf8")
    assert all(sum(int(item["passed"]) for item in group) >= 19 for group in groups.values())
