"""Replay S4.3 through authenticated HTTP with a restored, isolated S4.1 snapshot."""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import assistant_s42 as harness
from scripts.assistant_s41_checks import ledger

DAY = "降水查证 八宿县 2022-09-01 日累计"
GRID = "降水查证 吉隆 2024-01-01 第1行第1列"
HOUR = "降水查证 定结县 2026-11-19 08:00 小时累计 北京时间"


async def evaluate_operations(ctn, client, store, out, folder, dist):
    cases = {}

    async def check(name, question, expected, project=None):
        start = time.perf_counter()
        frames = await harness.chat(client, project, question)
        ms = round((time.perf_counter() - start) * 1000, 2)
        assert all(f["seq"] == i and f["turn_id"] == frames[0]["turn_id"] for i, f in enumerate(frames, 1))
        assert not any(f["type"] in ("error", "proposal", "rejected") for f in frames)
        [answer] = [f for f in frames if f["type"] == "answer"]
        choice = answer.get("verification", {})
        print(name, choice, flush=True)
        assert choice.get("reason") == expected, (name, choice, answer["text"][:190])
        assert answer["completed_steps"] == int(choice["state"] == "verified")
        results = [f for f in frames if f["type"] == "result"]
        cases[name] = {**choice, "actions": [f["action"] for f in results], "ms": ms}
        return results, answer["text"]

    await check("before-import", HOUR, "not_imported")
    for dataset in ("precip-hourly", "precip-grid"):
        await harness.duty.process_asset(client, dataset, "import", ctn.datasets.asset(dataset).version)
    initial = await ledger(ctn, store)

    async def rainfall_signature():
        async with ctn.bundle.durability.acquire() as conn:
            return [
                tuple(r)
                for r in await conn.fetch(
                    """SELECT dataset_id,version,count(*) AS n,
                       encode(sha256(convert_to(string_agg(record::text,'|' ORDER BY record_id),'UTF8')),'hex')
                   FROM dataset_records WHERE dataset_id=ANY($1::text[]) GROUP BY dataset_id,version ORDER BY dataset_id,version""",
                    ["precip-grid", "precip-daily", "precip-hourly"],
                )
            ]

    inputs = await rainfall_signature()
    drills = [json.loads(file.read_bytes()) for file in sorted(folder.glob("exercise-*.json"))]
    drafts = json.loads((folder / "archive-drafts.json").read_bytes())
    for i, entry in enumerate(drills):
        original = entry["answer"]
        label = f"drill-{i}"
        (warning, receipt), text = await check(label, "值班查证 预警 " + original["warning_id"], "drill")
        for key in ("scope", "warning_id", "event_id", "trace_id", "duty_check", "task_unit_ids"):
            assert original[key] == warning[key], key
        assert "仅关联" in text and "nasa_glc._normalize_rows" in text and "明确引用" not in text
        first = receipt["receipts"][0]
        assert first["origin_warning"] == warning["warning_id"] and first["operation"] == "clean"
        assert first["batch_id"] == entry["lineage"]["links"][0]["drill_source"]["batch_id"]
        cases[label].update(open=warning["duty_check"]["open"], record=entry["source"]["record_id"])
    assert len(drills) == 3 and len(drafts) == 16
    first = drills[0]["answer"]
    for key in ("trace_id", "event_id", "task_unit_ids"):
        identifier = first[key][0] if key == "task_unit_ids" else first[key]
        items, _ = await check(key, "值班查证 " + identifier, "drill")
        assert items[0]["warning_id"] == first["warning_id"]
    for i, draft in enumerate(drafts):
        items, text = await check(f"draft-{i}", "值班查证 " + draft["warning_id"], "draft")
        assert items[0]["published"] is False and "未发布" in text and "duty_check" not in items[0]
    await check("unknown-id", "值班查证 wrn_00000000000000000000", "absent")
    # In a disposable clone only, withhold both independent source labels.
    # Restore them before comparing full ledger fingerprints. No synthetic events.
    wid = first["warning_id"]
    async with ctn.bundle.durability.acquire() as conn:
        assert (await conn.fetchval("SELECT current_database()")).replace("_", "-") == out.name
        flag = await conn.fetchval("SELECT drill FROM assistant_alerts WHERE warning_id=$1", wid)
        source = await conn.fetchval("SELECT source_scope FROM chain_runs WHERE warning_id=$1", wid)
        try:
            async with conn.transaction():
                await conn.execute("UPDATE assistant_alerts SET drill=false WHERE warning_id=$1", wid)
                await conn.execute("UPDATE chain_runs SET source_scope='unverified' WHERE warning_id=$1", wid)
            withheld, note = await check("source-withheld", "值班查证 " + wid, "unverified")
            assert not withheld and "来源待核实" in note
        finally:
            async with conn.transaction():
                await conn.execute("UPDATE assistant_alerts SET drill=$2 WHERE warning_id=$1", wid, flag)
                await conn.execute("UPDATE chain_runs SET source_scope=$2 WHERE warning_id=$1", wid, source)
        batch = first["lineage"]["links"][0]["drill_source"]["batch_id"]
        original = await conn.fetchval("SELECT result FROM dataset_jobs WHERE id=$1::text::uuid", batch)
        try:
            await conn.execute("UPDATE dataset_jobs SET result=$2 WHERE id=$1::text::uuid", batch, {**original, "version": "0" * 24})
            withheld, _ = await check("wrong-source-version", "值班查证 " + wid, "source_gap")
            assert not withheld
        finally:
            await conn.execute("UPDATE dataset_jobs SET result=$2 WHERE id=$1::text::uuid", batch, original)
    assert initial == await ledger(ctn, store)
    await check("wrong-identity", DAY, "denied", "alpha")
    await check("ambiguous", "降水查证 八宿县和定结县 2022-09-01 日累计", "scope")
    await check("outside", HOUR.replace("2026-11-19", "2022-09-01"), "empty")
    await check("wrong-grid", GRID.replace("第1行", "第99行"), "mismatch")
    for label, question, expected in [
        ("daily", DAY, "rain"),
        ("daily-zero", DAY.replace("09-01", "09-02"), "zero"),
        ("daily-range", DAY.replace("09-01", "09-01至2022-09-02"), "rain"),
        ("hourly-zero", HOUR, "zero"),
        ("hourly-utc", HOUR.replace("08:00", "00:00").replace("北京时间", "UTC"), "zero"),
        ("hourly-gap", HOUR.replace("08:00", "07:00至2026-11-19 08:00"), "gap"),
        ("grid-missing", GRID, "missing"),
        ("grid-wet", GRID.replace("第1行第1列", "第2行第10列"), "rain"),
    ]:
        [item], text = await check(label, question, expected)
        rain = item["rain"]
        assert ("无降水" in text) == (expected == "zero")
        if expected in {"missing", "gap"}:
            assert rain["value"] is None and "完整累计" in text
        for row in rain["samples"]:
            path = harness.replay.ROOT / row["file"]
            if question.startswith("降水查证 吉隆"):
                raw = json.loads(path.read_bytes())["frames"][row["ordinal"] - 1]
                value = raw["values"][(rain["window"]["row"] - 1) * 10 + rain["window"]["column"] - 1]
            else:
                with path.open(encoding="utf-8-sig") as f:
                    raw = list(csv.DictReader(f))[row["ordinal"] - 1]
                value = float(raw.get("precip_mm_h", raw.get("precip_mm")))
            assert row["value"] == value
        cases[label].update(value=rain["value"], missing=rain["missing"], absent=rain["absent"], version=rain["version"])
        path = f"/api/v1/datasets/{rain['dataset_id']}/versions/{rain['version']}/rain"
        params = {k: v for k, v in rain["window"].items() if v is not None and k != "dataset"}
        params.update(batch=rain["batch_id"], fingerprint=rain["fingerprint"])
        assert (await client.get(path, params=params)).raise_for_status().json() == rain
        assert (await client.get(path.replace(rain["version"], "0" * 24), params=params)).status_code == 409
        assert (await client.get(path, params={**params, "fingerprint": "0" * 64})).status_code == 409
        assert (await client.get(path, params={**params, "batch": "00000000-0000-0000-0000-000000000000"})).status_code == 409
        assert (await client.get(path, params=params, headers={"X-Aegis-Project": "alpha"})).status_code == 403

    daily = json.loads((folder / "rain.json").read_bytes())
    for i, original in enumerate(daily):
        label = f"consumption-{i}"
        (point, chain, receipts), answer = await check(label, DAY.replace("09-01", f"09-0{i + 1}") + "，哪个智能体用过？", "rain_chain")
        assert point["rain"]["value"] == original["mm"] and chain["trace_id"] == original["trace_id"]
        assert chain["event_id"] == original["event_id"] and original["agent"] in answer
        assert original["batch_id"] in {row["batch_id"] for row in receipts["receipts"]}
        cases[label]["agent"] = original["agent"]
    await check("no-consumption", HOUR + "，哪个智能体用过？", "no_replay")

    from aegis.services.assistant.actions.query import StationList

    tool = ctn.assistant._registry.require("station.list")
    assert isinstance(tool, StationList)
    with patch.object(tool, "_rain_reader", side_effect=ConnectionError("injected")) as failed:
        items, text = await check("disconnect", DAY, "timeout")
        assert failed.call_count == 2 and not items and "缺测" not in text
    if dist:
        await harness.browser(
            ctn,
            client,
            out,
            dist,
            operations={"warning": first["warning_id"], "draft": drafts[0]["warning_id"], "day": DAY, "grid": GRID, "hour": HOUR},
        )
    assert initial == await ledger(ctn, store)
    assert inputs == await rainfall_signature()
    harness.replay.save(out / "operations.json", {"cases": cases, "unchanged": True, "runs": initial["runs"][0], "rain": inputs})
    print("S4.3 cases", len(cases), "ledger verified", flush=True)


if __name__ == "__main__":
    harness.main(operations=True)
