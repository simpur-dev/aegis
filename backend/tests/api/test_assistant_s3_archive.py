"""Opt-in S3 checks on an isolated S2 snapshot. No migrations or writes to that file."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from aegis.api.app import create_app
from aegis.domain.operator import Operator
from aegis.services.access import Access, request_access
from aegis.services.assistant.actions.research_compare import compare_runs
from aegis.services.operators import OperatorService
from aegis.services.runs import RunService, RunStore, evidence
from aegis.services.runs import service as runs

ARCHIVE = os.getenv("AEGIS_S3_TEST_ARCHIVE")


@pytest.mark.skipif(not ARCHIVE, reason="provide an authorised offline S2 alpha/beta snapshot")
async def test_archived_research_pairs(container, monkeypatch):
    assert ARCHIVE
    path = Path(ARCHIVE).resolve(strict=True)
    assert not Path(str(path) + "-wal").exists()
    ledger = RunStore(Path(":memory:"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        source.backup(ledger._conn)
    service = RunService(ledger)
    service._next_reap = float("inf")
    ledger._conn.execute("PRAGMA query_only=ON")
    monkeypatch.setattr(runs, "_service", service)
    actor = Operator(operator_id="research-test", display_name="离线复核", role="duty")
    container.operators = OperatorService(SimpleNamespace(get_operator=AsyncMock(return_value=actor)))
    app = create_app(container.settings, container=container)

    async def valid():
        return True

    token = request_access.set(Access("research-test", "offline", "alpha", "1", revalidate=valid))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

            async def ask(text):
                r = await client.post(
                    "/api/v1/assistant/chat", json={"message": text, "progressive": True}, headers={"X-Aegis-Operator": actor.operator_id}
                )
                assert r.status_code == 200
                frames = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
                assert all(f["turn_id"] == frames[0]["turn_id"] and f["seq"] == i for i, f in enumerate(frames, 1))
                assert frames[-1]["type"] == "done"
                result = next((f for f in frames if f["type"] == "result"), None)
                assert result and "comparison" in result, [(f.get("action"), f.get("text"), f.get("message")) for f in frames]
                return result

            version = evidence.input_version()
            assert version
            ids = []
            for hazard in ("debris_flow", "avalanche", "lake_outburst"):
                pair = [
                    row[0]
                    for row in ledger._conn.execute(
                        """SELECT run_id FROM runs JOIN research_ownership ON object_id=run_id
                    WHERE project_id='alpha' AND status='completed' AND region='波密县' AND hazard_type=?
                    AND json_extract(request_json,'$.study_kind')='history' AND json_extract(request_json,'$.input_version')=?
                    ORDER BY created_at DESC,run_id DESC LIMIT 2""",
                        (hazard, version),
                    )
                ]
                assert len(pair) == 2
                ids.extend(pair)
                answer = await ask("对比 " + pair[0] + " 和 " + pair[1])
                comparison = answer["comparison"]
                assert comparison["state"] == "verified", comparison["summary"]
                assert [r["run_id"] for r in comparison["runs"]] == pair
                for rid in pair:
                    frozen = ledger.evidence(rid)
                    assert frozen == evidence.build_receipt(rid, ledger.get(rid)["result"], version)
                    for item in frozen["inputs"]:
                        assert evidence.fingerprint(evidence.source_path(item["file"])) == item["sha256"]
                        assert item["steps"] and item["batch_id"]
                print(hazard, comparison["summary"])
            assert len(set(ids)) == 6
            # A real project, with the exact two parents pinned before the comparison.
            path = (
                "查询波密县历史泥石流研究任务，选择最近两次已完成的同类研究，"
                "比较使用的数据集和文献，解释结果差异，再打开存在差异的数据处理记录。"
            )
            response = await client.post(
                "/api/v1/assistant/chat", json={"message": path, "progressive": True}, headers={"X-Aegis-Operator": actor.operator_id}
            )
            frames = [json.loads(s[5:]) for s in response.text.splitlines() if s.startswith("data:")]
            assert frames[-2].get("completed_steps") == 3, frames[-2]
            results = {f["step_index"]: f for f in frames if f["type"] == "result"}
            assert [row["run_id"] for row in results[2]["comparison"]["runs"]] == ids[:2]
            assert results[2]["depends_on"] == 1 and results[3]["depends_on"] == 2
            assert results[3]["action"] == "evidence.inspect" and results[3]["receipts"] == []
            # Never update the copied ledger. Corrupt just one returned Python
            # object to test the stop conditions against actual S2 snapshots.
            pair = ids[:2]
            for field in ("version", "sha256", "batch_id", "artifact", "artifact_sha256", "steps", "output"):
                corrupted = ledger.evidence(pair[0])
                if field == "output":
                    corrupted["outputs"][0]["sha256"] = "0" * 64
                else:
                    corrupted["inputs"][0][field] = "0" * 64
                source = SimpleNamespace(
                    get=ledger.get, evidence=lambda rid, bad=corrupted: bad if rid == pair[0] else ledger.evidence(rid)
                )
                assert compare_runs(source, pair)["state"] == "incomplete"
            # Even a well-formed SHA cannot disagree with another receipt of the same index.
            conflicted = ledger.evidence(pair[0])
            conflicted["inputs"][0]["artifact_sha256"] = "1" * 64
            source = SimpleNamespace(get=ledger.get, evidence=lambda rid: conflicted if rid == pair[0] else ledger.evidence(rid))
            assert compare_runs(source, pair)["state"] == "incomplete"
            for field in ("region", "metrics", "citations", "citation_status"):
                modified = ledger.get(pair[0])
                modified["result"]["final_report"]["study"][field] = "changed"
                source = SimpleNamespace(get=lambda rid, bad=modified: bad if rid == pair[0] else ledger.get(rid), evidence=ledger.evidence)
                assert compare_runs(source, pair)["state"] == "incomplete"
            assert compare_runs(ledger, pair[:1])["state"] == "incomplete"
            mixed = await ask("对比 " + ids[0] + " 和 " + ids[-1])
            assert mixed["comparison"]["state"] == "incomplete"
            foreign = ledger._conn.execute(
                "SELECT object_id FROM research_ownership WHERE project_id='beta' AND object_id LIKE 'run_%' LIMIT 1"
            ).fetchone()[0]
            denied = await ask("对比 " + ids[0] + " 和 " + foreign)
            assert denied["comparison"]["state"] == "incomplete" and foreign not in str(denied)
            result = await ask("对比波密最近两次泥石流研究，哪项输入变了，哪些环节的结果不同？")
            latest = ledger._conn.execute("""SELECT run_id FROM runs JOIN research_ownership ON object_id=run_id
                    WHERE project_id='alpha' AND region='波密县' AND hazard_type='debris_flow'
                    ORDER BY created_at DESC,run_id DESC LIMIT 2""").fetchall()
            assert [r["run_id"] for r in result["research_runs"]] == [r[0] for r in latest]
            print("最近两次", result["comparison"]["summary"])
            if result["comparison"].get("suggestions"):
                for suggestion in result["comparison"]["suggestions"]:
                    again = await ask(suggestion["question"])
                    assert again["comparison"]["state"] == "verified", again["comparison"]["summary"]
                    assert all(r["study_label"] == suggestion["label"] for r in again["research_runs"])
    finally:
        request_access.reset(token)
        ledger._conn.execute("PRAGMA query_only=OFF")
        ledger.close()
