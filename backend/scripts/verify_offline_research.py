"""Exercise offline studies through the real in-process gateway, isolated from operational ledgers."""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
OUT = ROOT / "reports/research-offline-v1"
OUTPUT = OUT / time.strftime("%Y%m%d-%H%M%S")
HZ = ["debris_flow", "landslide", "rockfall", "avalanche", "lake_outburst"]
REQUIRE_CITATIONS = "--require-citations" in sys.argv


def verify_rain():
    import sqlite3
    from contextlib import closing

    from aegis.agents.hazards.offline_assets import INDEX

    cells = missing = zeros = 0
    with closing(sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)) as db:
        for year in range(2020, 2025):
            doc = json.loads((BACKEND / f"data/precip/map_rain/{year}.json").read_bytes())
            for frame in doc["frames"]:
                rows = db.execute("SELECT mm FROM rain WHERE day=? ORDER BY CAST(point AS INTEGER)", (frame["end"],))
                values = [row[0] for row in rows]
                assert values == frame["values"]
                cells += len(values)
                missing += values.count(None)
                zeros += values.count(0)
    assert cells == 146160 and missing and zeros
    print("CHM_PRE verified", cells, "missing", missing, "zero", zeros, flush=True)


async def verify():
    import httpx

    from aegis.api.app import create_app
    from aegis.config import Settings
    from aegis.container import create_container
    from aegis.domain.operator import Operator
    from aegis.services.operators import OperatorService
    from aegis.services.runs import RunService, RunStore, reset_run_service

    class TestRoster:
        """Only an isolated identity for the confirmation step. No access to development accounts."""

        async def get_operator(self, operator_id: str) -> Operator | None:
            if operator_id == "duty-01":
                return Operator(operator_id="duty-01", display_name="离线验证席位", role="duty")
            return None

    verify_rain()
    settings = Settings(
        _env_file=None, env="test", agent_runtime="real", bus_backend="memory", store_backend="memory", delivery_mode="mock"
    )
    container = create_container(settings, with_simulator=False)
    container.operators = OperatorService(TestRoster())
    await container.start()
    try:
        await container.transport.idle()
        store = RunStore(OUTPUT / "runs.sqlite")
        service = RunService(store)
        service.bind(container)
        reset_run_service(service)
        app = create_app(settings, container=container)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            await cases(client)
    finally:
        await container.shutdown()
        reset_run_service(None)


async def cases(client):
    base = "/api/v1/hazards/runs"
    results = {}

    async def check(name, kind, region="波密县", hazards=None, query="", day="", expected=None):
        start = time.monotonic()
        response = await client.post(
            base,
            json={
                "hazard_types": hazards or ["debris_flow"],
                "region": region,
                "study_kind": kind,
                "user_request": query,
                "analysis_time": day,
            },
        )
        assert response.status_code == 202, response.text[:400]
        for row in response.json()["runs"]:
            key = name + "-" + row["hazard_type"]
            url = base + "/" + row["run_id"]
            for _ in range(1000):
                status = (await client.get(url)).raise_for_status().json()
                if status["status"] not in {"running", "pending"}:
                    break
                await asyncio.sleep(0.15)
            assert status["status"] not in {"failed", "running", "pending"}, str(status)[:1200]
            report = (await client.get(url + "/report")).raise_for_status().json()
            study = report["final_report"].get("study")
            assert study and study["kind"] == (expected or kind), str(report)[:700]
            print(key, status["task_status"], study["label"], study["summary"], round(time.monotonic() - start, 2), flush=True)
            assert not report.get("risk_result") and not report.get("warning_result")
            assert not report["final_report"].get("response_advice") and study["formal_grade"] is None
            if study["kind"] != "live":
                assert set(report["agent_status"]) == {"data_agent", "research_agent", "feedback_agent"}, report["agent_status"]
                assert study["audit"] and all(c["passed"] for c in study["audit"]), study
                assert study["sources"] and all(len(c["sha256"]) == 64 for c in study["sources"])
                if REQUIRE_CITATIONS:
                    assert study["citation_status"] == "ready", study.get("citation_note")
                    assert len(study["citations"]) == (2 if row["hazard_type"] in {"avalanche", "lake_outburst"} else 1)
                    assert all(c["scope"] == "reference_only" and c["page"] >= 1 for c in study["citations"])
            else:
                assert not study.get("citations")
            for fmt, ext in [("markdown", "md"), ("html", "html")]:
                content = (await client.get(url + "/export", params={"format": fmt})).raise_for_status().json()["content"]
                assert study["title"] in content and study["summary"] in content, content[:250]
                for cite in study.get("citations", []):
                    assert all(cite[k] in content for k in ("title", "excerpt", "section", "locator", "sha256")), key
                (OUTPUT / (key + "." + ext)).write_text(content, encoding="utf8")
            for suffix, obj in [("status", status), ("report", report)]:
                (OUTPUT / (row["run_id"] + "-" + suffix + ".json")).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
            results[key] = {"run_id": row["run_id"], "status": status["task_status"], "study": study}

    await check("history", "history", hazards=HZ)
    if REQUIRE_CITATIONS:
        version = results["history-avalanche"]["study"]["version"]
        url = "/api/v1/hazards/literature/pages"
        for term, title, page in [("风运雪", "雪崩形成", 5), ("NDWI", "新藏公路", 4), ("出山口中心", "西藏自治区", 25)]:
            hits = (await client.get(url, params={"q": term, "version": version})).raise_for_status().json()["hits"]
            assert any(hit["title"].startswith(title) and hit["page"] == page for hit in hits), hits
            if term == "NDWI":
                assert all(hit["title"].startswith(title) for hit in hits)
                assert hits[0]["page"] == 4 and "冰湖边界" in hits[0]["topics"]
        assert (await client.get(url, params={"q": "  ", "version": version})).status_code == 422
        assert (await client.get(url, params={"q": "地质", "version": "0" * 64})).status_code == 503
        print("Verified three local publications and rejected invalid versions.", flush=True)
    assert {e["event_id"] for e in results["history-debris_flow"]["study"]["timeline"]} == {"6119", "5039"}
    inventories = {item["group"]: item["count"] for item in results["history-debris_flow"]["study"]["inventory"]}
    assert inventories["nasa-glc"] == 2 and inventories["sciencedb-tibet-road-geohazard-2022"] == 52
    assert any(item["group"] == "zenodo-parlung-zangbo-glacial-lakes" for item in results["history-lake_outburst"]["study"]["inventory"])
    await check("terrain", "auto", hazards=HZ, query="分析研究区地形与坡度", expected="terrain")
    for hazard in HZ:
        assert results["terrain-" + hazard]["study"]["status"] == "ready"
    assert any(m["value"] == 312000 for m in results["terrain-debris_flow"]["study"]["metrics"])
    await check("sample", "susceptibility", hazards=["debris_flow", "avalanche", "rockfall"])
    for hazard, p, n in [("debris_flow", 334, 1216), ("avalanche", 1301, 2230), ("rockfall", 1020, 440)]:
        ref = results["sample-" + hazard]["study"]["reference"]
        assert (ref["positive"], ref["negative"], ref["local"]) == (p, n, False)
    await check("bomi", "reconstruction", day="2014-07-01")
    bomi = results["bomi-debris_flow"]["study"]
    assert [e["event_id"] for e in bomi["timeline"]] == ["6119"] and not bomi.get("rain")
    await check("gyirong", "reconstruction", "吉隆县", day="2026-08-26")
    series = results["gyirong-debris_flow"]["study"]["rain"]["series"]
    assert [s["total_mm"] for s in series] == [9.5, 8.0] and all(len(s["values"]) == 24 for s in series)
    await check("skip", "live")
    workflow = "/api/v1/hazards/workflow"
    if REQUIRE_CITATIONS:
        for hazard, question, topic in [
            ("avalanche", "风运雪对雪层的影响", "风运雪"),
            ("lake_outburst", "NDWI 与人工目视解译的结合", "冰湖边界"),
            ("debris_flow", "对照 3.2 气象水文，核实降雨资料", "降雨资料"),
        ]:
            response = await client.post(
                workflow, json={"region": "波密县", "hazard_type": hazard, "study_kind": "history", "user_request": question}
            )
            study = response.raise_for_status().json()["final_report"]["study"]
            assert study["citations"][0]["topic"] == topic, study.get("citations")
        print("Verified request-specific passage ranking.", flush=True)
    single = await client.post(workflow, json={"region": "波密县", "hazard_type": "debris_flow", "study_kind": "history"})
    assert single.raise_for_status().json()["final_report"]["study"] == results["history-debris_flow"]["study"]
    multi = await client.post(
        workflow + "/multi", json={"region": "波密县", "hazard_types": ["landslide", "rockfall"], "study_kind": "history"}
    )
    group = multi.raise_for_status().json()["results"]
    assert len(group) == 2
    for report in group:
        assert report["final_report"]["study"] == results["history-" + report["hazard_type"]]["study"]
    print("Synchronous and background study results agree.", flush=True)
    assert results["skip-debris_flow"]["study"]["status"] == "skipped"
    assert (await client.post(base, json={"study_kind": "invalid", "hazard_type": "landslide"})).status_code == 422
    listing = (await client.get(base)).raise_for_status().json()
    assert {r["run_id"] for r in listing["runs"]} == {r["run_id"] for r in results.values()}
    for phrase, key in [
        ("查询波密最近的泥石流地形研究任务", "terrain-debris_flow"),
        ("查询波密泥石流历史分析研究任务", "history-debris_flow"),
        ("查询吉隆泥石流事件复原研究任务", "gyirong-debris_flow"),
    ]:
        reply = await client.post("/api/v1/assistant/chat", json={"message": phrase})
        frames = [json.loads(line[5:]) for line in reply.raise_for_status().text.splitlines() if line.startswith("data:")]
        rows = [r for frame in frames if frame["type"] == "result" for r in frame.get("research_runs", [])]
        assert [r["run_id"] for r in rows] == [results[key]["run_id"]], str(frames)[:450]
        print(phrase, rows[0]["outcome"], flush=True)
    for filename, obj in [("results.json", results), ("runs.json", listing)]:
        (OUTPUT / filename).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")
    headers = {"X-Aegis-Operator": "duty-01"}
    reply = await client.post("/api/v1/assistant/chat", headers=headers, json={"message": "发起吉隆县2026年8月26日泥石流事件复原研究"})
    frames = [json.loads(line[5:]) for line in reply.raise_for_status().text.splitlines() if line.startswith("data:")]
    proposals = [frame for frame in frames if frame["type"] == "proposal"]
    assert len(proposals) == 1 and proposals[0]["action"] == "research.start", str(frames)[-500:]
    assert proposals[0]["args"]["region"] == "吉隆县"
    assert (await client.get(base)).json() == listing
    path = f"/api/v1/assistant/actions/{proposals[0]['action_id']}/confirm"
    confirmed = (await client.post(path, headers=headers, json={})).raise_for_status().json()
    assert confirmed["status"] == "executed"
    rid = confirmed["result"]["research_runs"][0]["run_id"]
    await client.post(path, headers=headers, json={})
    assert len((await client.get(base)).json()["runs"]) == len(results) + 1
    for _ in range(200):
        info = (await client.get(base + "/" + rid)).json()
        if info["status"] not in ("pending", "running"):
            break
        await asyncio.sleep(0.15)
    replay = (await client.get(base + "/" + rid + "/report")).raise_for_status().json()
    assert replay["final_report"]["study"] == results["gyirong-debris_flow"]["study"]
    (OUTPUT / "assistant-replay.json").write_text(
        json.dumps(replay["final_report"]["study"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("Assistant replay and duplicate confirmation verified", flush=True)


if __name__ == "__main__":
    OUTPUT.mkdir(parents=True, exist_ok=False)
    print(OUTPUT, flush=True)
    os.chdir(BACKEND)
    for key in list(os.environ):
        if key.startswith(("AEGIS_", "OPENAI_", "DEEPSEEK_", "LANGCHAIN_", "LANGSMITH_", "OTEL_")):
            del os.environ[key]
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        OTEL_SDK_DISABLED="true",
        HF_HUB_OFFLINE="1",
        AEGIS_HAZARD_RUNS_DB=str(OUTPUT / "runs.sqlite"),
        AEGIS_HAZARD_FEEDBACK_MEMORY=str(OUTPUT / "history.json"),
        AEGIS_HAZARD_LLM_ENABLED="0",
        AEGIS_HAZARD_LLM_BASE_URL="http://127.0.0.1:1/v1",
        AEGIS_HAZARD_DATA_SOURCE_MODE="real",
        AEGIS_PRECIP_LIVE_ENABLED="0",
        AEGIS_WEATHER_LIVE_ENABLED="0",
        AEGIS_AMAP_GEOCODE_ENABLED="0",
        AEGIS_SATELLITE_ENABLED="0",
        AEGIS_LANDCOVER_ENABLED="0",
        AEGIS_LITERATURE_ENABLED="0",
        AEGIS_TERRAIN_ENABLED="1",
        AEGIS_ZONES_ENABLED="1",
    )
    logging.disable(logging.WARNING)

    def offline(event, args):
        if event == "socket.connect" and args[1][0] not in ("127.0.0.1", "::1"):
            raise RuntimeError("External connections disabled for offline verification")

    sys.addaudithook(offline)
    asyncio.run(verify())
