"""End-to-end workbench verification with an isolated PostgreSQL database."""

from __future__ import annotations

import asyncio
import hashlib
import os
from dataclasses import replace
from typing import Any
from uuid import uuid4

import httpx
import pytest

from aegis.agents.mock import MockAgent
from aegis.api.app import create_app
from aegis.config import Settings
from aegis.connectors.base import DataSource
from aegis.connectors.simulator import HazardScenarioSimulator
from aegis.container import create_container
from aegis.domain.enums import Action, AgentType
from aegis.domain.messages import TelemetryReading, utc_now
from aegis.integrations.dataset_catalog import Asset
from aegis.retrieval.port import IndexFilter
from aegis.services.operator_auth import OperatorAuthService

DSN = os.getenv("AEGIS_TEST_DATASET_PG_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="AEGIS_TEST_DATASET_PG_DSN requires an isolated workbench database")


class LiveReadings(DataSource):
    name = "mqtt"  # exercise the registered MQTT path with the isolated test fixture

    async def collect(self) -> list[TelemetryReading]:
        simulator = HazardScenarioSimulator(scenario="surge", seed=42)
        readings = [
            record.model_copy(update={"source": self.name}) for record in simulator.collect_at(utc_now()) if record.region_code == "540121"
        ]
        return [
            *readings,
            TelemetryReading(
                station_id="workbench-rain", region_code="540121", metric="precip_mm_h", value=12, unit="mm", source=self.name
            ),
        ]


async def test_real_storage_tasks_and_five_stage_evidence(tmp_path, monkeypatch):
    config = Settings(
        _env_file=None,
        store_backend="postgres",
        pg_dsn=DSN,
        bus_backend="memory",
        agent_runtime="mock",
        simulator_enabled=False,
        retrieval_enabled=True,
        retrieval_model_dir=str(tmp_path),
        dataset_live_chain_enabled=True,
        retrieval_budget_ms=1500,
    )
    ctn = create_container(config, with_simulator=False)
    observed: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    respond = MockAgent._respond

    def capture(agent, request):
        payload = respond(agent, request)
        if agent.agent_type == AgentType.PERCEIVE and request.payload.get("intake") == "replay":
            payload["trigger_hits"] = [
                {
                    "rule_id": "R-WORKBENCH-PREVIEW",
                    "hazard_type": "debris_flow",
                    "region_code": request.payload["region_code"],
                    "score": 0.8,
                }
            ]
        # A deterministic planning double explicitly cites one reference received in its request.
        if agent.agent_type == AgentType.PLAN and request.action == Action.PLAN_STU.value:
            docs = [row for row in request.payload["retrieved_context"] if row.get("dataset_ref")]
            if docs and payload["task_units"]:
                payload["task_units"][0]["input_data_refs"].append({"type": "object", "id": docs[0]["doc_id"]})
        observed.append((request.trace_id, request.action, request.payload, payload))
        return payload

    monkeypatch.setattr(MockAgent, "_respond", capture)
    await ctn.start(with_mock_agents=True)
    try:
        assert ctn.datasets.ready, ctn.datasets.unavailable
        async with ctn.bundle.durability.acquire() as conn:
            await conn.execute(
                """INSERT INTO operators(operator_id,display_name,role,active)
                   VALUES('wb-lead','Workbench lead','lead',true),('wb-duty','Workbench duty','duty',true)
                   ON CONFLICT DO NOTHING"""
            )
            assert await conn.fetchval("SELECT count(*) FROM pg_extension WHERE extname IN ('postgis','vector')") == 2
        for _ in range(30):
            async with ctn.bundle.durability.acquire() as conn:
                pending = await conn.fetchval("SELECT count(*) FROM dataset_jobs WHERE status IN ('queued','running')")
            if not pending:
                break
            await asyncio.sleep(0.1)
        assert not pending, "隔离的验收库中仍有未完成任务"
        app = create_app(config, container=ctn)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://workbench") as client:
            prefix = "/api/v1/datasets"
            headers = {"X-Aegis-Operator": "wb-lead"}

            async def wait(asset: str, job_id: str):
                for _ in range(180):
                    job = (await client.get(f"{prefix}/{asset}/jobs/{job_id}")).raise_for_status().json()
                    if job["status"] in {"failed", "succeeded"}:
                        return job
                    await asyncio.sleep(0.1)
                pytest.fail(f"Job did not finish: {asset} / {job_id}")

            async def submit(asset: str, op: str, version: str | None = None, replay=None):
                body = {"operation": op, "version": version or ctn.datasets.asset(asset).version, "request_key": str(uuid4())}
                if replay:
                    body["replay"] = replay
                path = f"{prefix}/{asset}/jobs"
                response = await client.post(path, json=body, headers=headers)
                assert response.status_code == 202, response.text
                result = response.json()
                again = await client.post(path, json=body, headers=headers)
                assert again.json()["id"] == result["id"]
                return await wait(asset, result["id"])

            async def success(asset, op, version=None, replay=None):
                done = await submit(asset, op, version, replay)
                assert done["status"] == "succeeded", done
                return done

            imported = await asyncio.gather(
                *(
                    success(key, "import")
                    for key in (
                        "nasa-glc",
                        "knowledge-cases",
                        "stations",
                        "precip-hourly",
                    )
                )
            )
            nasa, knowledge, _, hourly = [job["result"]["version"] for job in imported]
            await success("knowledge-cases", "index", knowledge)
            page = (
                (await client.get(f"{prefix}/nasa-glc/versions/{nasa}/records", params={"bounds": [84, 26, 99, 32], "limit": 2}))
                .raise_for_status()
                .json()
            )
            assert page["items"] and page["items"][0]["coordinate"]
            docs = await ctn.datasets.dense_topk(ctn.retrieval.embedder.embed(["泥石流 转移 撤离"])[0], limit=3, filter=IndexFilter())
            assert docs and docs[0].doc.doc_id.startswith("dataset:knowledge-cases:")

            sample = await client.post(
                f"{prefix}/nasa-glc/jobs",
                json={"operation": "validate", "version": ctn.datasets.asset("nasa-glc").version, "request_key": str(uuid4())},
                headers={"X-Aegis-Operator": "wb-duty"},
            )
            assert sample.status_code == 403
            blocked = await client.post(
                f"{prefix}/tpdc-himalaya-geohazard-2006-2009/jobs",
                json={
                    "operation": "import",
                    "version": ctn.datasets.asset("tpdc-himalaya-geohazard-2006-2009").version,
                    "request_key": str(uuid4()),
                },
                headers=headers,
            )
            assert blocked.status_code == 403

            ctn.ingest.add_source(LiveReadings())
            await ctn.ingest.ingest_once()
            live = (await client.get(f"{prefix}/telemetry/consumption")).raise_for_status().json()["items"]
            assert {item["stage"] for item in live} >= {"perceive", "assess", "execute", "feedback"}
            trace = live[0]["trace_id"]
            assert {Action.ASSESS_HAZARD.value, Action.PLAN_STU.value, Action.EXECUTE_WARN.value, Action.FEEDBACK_ATTRIBUTE.value} <= {
                event[1] for event in observed if event[0] == trace
            }
            assert any(event[2].get("readings") or event[2].get("evidence") for event in observed if event[0] == trace)
            plan = (await client.get(f"{prefix}/knowledge-cases/consumption", params={"trace": trace})).raise_for_status().json()["items"]
            assert any(item["stage"] == "plan" and item["evidence"]["output"]["citations"] for item in plan), observed
            warning = live[0]["evidence"]["warning_id"]
            links = (await client.get(f"{prefix}/lineage", params={"warning_id": warning})).raise_for_status().json()["items"]
            assert links and all(item["trace_id"] == trace for item in links)
            batch_id = live[0]["batch_id"]
            stage = ctn.ingest.round_detail(batch_id).stages[-1]
            assert stage.key == "live_chain" and stage.status == "ok"
            assert stage.result_samples[0]["trace_id"] == trace
            for _ in range(25):
                if await ctn.datasets.telemetry_history(1, batch_id=batch_id):
                    break
                await asyncio.sleep(0.1)
            assert await ctn.datasets.telemetry_history(1, batch_id=batch_id)

            count = ctn.store.warnings.size
            replayed = await success(
                "precip-hourly",
                "replay",
                hourly,
                {
                    "region_code": "540121",
                    "from_at": "2026-11-19T00:00:00Z",
                    "to_at": "2026-11-21T00:00:00Z",
                },
            )
            historical = replayed["result"]["trace"]
            assert historical["stage_notes"]["data.replay"]
            assert [stage["name"] for stage in historical["stages"]] == ["perceive", "assess", "plan", "execute", "feedback"]
            assert ctn.store.warnings.size == count
            recorded = (
                (await client.get(f"{prefix}/precip-hourly/consumption", params={"trace": historical["trace_id"]}))
                .raise_for_status()
                .json()["items"]
            )
            assert recorded and all(item["evidence"]["replay"] for item in recorded)

            missing = replace(ctn.datasets.asset("nasa-glc"), raw_paths=("test/unavailable.csv",))
            monkeypatch.setitem(ctn.datasets.assets, missing.id, missing)
            failed = await submit(missing.id, "clean")
            assert failed["status"] == "failed" and failed["steps"][-2]["id"] == "source"

            # Force a real SQL error inside the import transaction after staging its write.
            original_stage = ctn.datasets._stage_rows

            async def broken_insert(conn, job: dict, data: dict, rows: list):
                await original_stage(conn, job, data, rows)
                await conn.execute("SELECT 1/0")

            template: Asset = ctn.datasets.asset("nasa-glc")
            monkeypatch.setattr(ctn.datasets, "_stage_rows", broken_insert)
            failed_write = await submit(template.id, "import")
            assert failed_write["status"] == "failed"
            current = (await client.get(prefix)).raise_for_status().json()
            assert next(item["active"]["version"] for item in current["items"] if item["id"] == template.id) == nasa
            monkeypatch.setattr(ctn.datasets, "_stage_rows", original_stage)

            async with ctn.bundle.durability.acquire() as conn:
                interrupted = uuid4()
                await conn.execute(
                    """INSERT INTO dataset_jobs(id,dataset_id,input_version,operation,requested_by,request_key,input,status,lease_until)
                       VALUES($1,'stations',$2,'validate','wb-lead',$3,'{}','running',now()-interval '1 second')""",
                    interrupted,
                    ctn.datasets.asset("stations").version,
                    uuid4(),
                )
            await asyncio.sleep(1.1)
            interrupted_job = (await client.get(f"{prefix}/stations/jobs/{interrupted}")).raise_for_status().json()
            assert interrupted_job["status"] == "failed"

            file = tmp_path / "bad.jsonl"
            source = b'{"record_id":"not-a-valid-envelope"}\n'
            file.write_bytes(source)
            corrupted = replace(
                template,
                files=(
                    {
                        "path": file.name,
                        "role": "normalized",
                        "present": True,
                        "bytes": len(source),
                        "sha256": hashlib.sha256(source).hexdigest(),
                    },
                ),
            )
            monkeypatch.setitem(ctn.datasets.assets, template.id, corrupted)
            with monkeypatch.context() as isolated:
                isolated.setattr(ctn.datasets, "root", tmp_path)
                bad = await submit(template.id, "import")
            assert bad["status"] == "failed" and bad["steps"][-2]["id"] == "quality"
            assert bad["steps"][-2]["rejected"] == 1

            auth = OperatorAuthService(ctn.bundle.durability, ctn.operators, enabled=True)
            monkeypatch.setattr(ctn, "operator_auth", auth)
            key = await auth.issue_key("wb-lead")
            body = {"operation": "validate", "version": ctn.datasets.asset("stations").version, "request_key": str(uuid4())}
            assert (await client.post(f"{prefix}/stations/jobs", headers=headers, json=body)).status_code == 401
            authenticated = await client.post(
                f"{prefix}/stations/jobs", headers={**headers, "X-Aegis-Operator-Key": key.plaintext}, json=body
            )
            assert authenticated.status_code == 202
            assert (await wait("stations", authenticated.json()["id"]))["status"] == "succeeded"

            monkeypatch.setattr(ctn.datasets, "embedder", None)
            index_off = await client.post(
                f"{prefix}/knowledge-cases/jobs",
                headers={**headers, "X-Aegis-Operator-Key": key.plaintext},
                json={"operation": "index", "version": knowledge, "request_key": str(uuid4())},
            )
            assert index_off.status_code == 503
    finally:
        await ctn.shutdown()
