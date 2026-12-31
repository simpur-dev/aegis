"""S4.2 offline candidate. Never run it against a business database or the original research archive."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import assistant_s2_duty as duty
from scripts import assistant_s41 as replay
from scripts.assistant_s41_checks import differences, ledger, results
from scripts.assistant_s41_runtime import research_copy

REFERENCE = "1118bdd58ec89ad73772af977519d2e87eb49e714474471cb056c86837a89144"
QUESTION = "波密最近两次泥石流研究为什么有差异？已有资料够用就给我出处，确有缺口再告诉我是否需要补做。"
TERRAIN = "科研查证 波密县最近两次泥石流地形研究"
CHAT = "/api/v1/assistant/chat"


async def chat(client, project, text, **extra):
    headers = {"X-Aegis-Project": project} if project else {}
    res = await client.post(CHAT, headers=headers, json={"message": text, "progressive": True, **extra})
    res.raise_for_status()
    frames = [json.loads(line[5:]) for line in res.text.splitlines() if line.startswith("data:")]
    assert [e["type"] for e in frames].count("done") == 1
    return frames


async def prepare(ctn, client, store):
    """One offline calibration job. Only this fixture setup may write to the in-memory copy."""
    assert store._conn.execute("PRAGMA database_list").fetchone()[2] == ""
    async with ctn.bundle.durability.acquire() as conn:
        result = await conn.execute("UPDATE research_memberships SET can_start=true WHERE person_id=$1 AND project_id='alpha'", duty.ACTOR)
        assert result == "UPDATE 1"
    os.environ["AEGIS_TERRAIN_ENABLED"] = "1"
    store._conn.execute("PRAGMA query_only=OFF")
    try:
        frames = await chat(client, "alpha", "发起波密县泥石流地形研究，关注坡度")
        proposals = [f for f in frames if f["type"] == "proposal"]
        assert len(proposals) == 1 and proposals[0]["action"] == "research.start", [f.get("text") for f in frames]
        headers = {"X-Aegis-Project": "alpha"}
        path = f"/api/v1/assistant/actions/{proposals[0]['action_id']}/confirm"
        response = (await client.post(path, headers=headers, json={})).raise_for_status().json()
        assert response["status"] == "executed", response.get("reason")
        rid = response["result"]["research_runs"][0]["run_id"]
        async with asyncio.timeout(120):
            while True:
                row = (await client.get("/api/v1/hazards/runs/" + rid, headers=headers)).raise_for_status().json()
                if row["status"] not in {"pending", "running"}:
                    break
                await asyncio.sleep(0.2)
        assert row["status"] == "completed", row.get("error")
        return rid
    finally:
        store._conn.execute("PRAGMA query_only=ON")
        async with ctn.bundle.durability.acquire() as conn:
            await conn.execute("UPDATE research_memberships SET can_start=false WHERE person_id=$1 AND project_id='alpha'", duty.ACTOR)


async def browser(ctn, client, out, dist, *, operations=None, selector=False):
    """Serve the private production bundle and API on one ephemeral loopback socket."""
    import socket

    import uvicorn
    from starlette.responses import FileResponse
    from starlette.staticfiles import StaticFiles

    from aegis.api.app import create_app

    app = create_app(ctn.settings, container=ctn)
    app.add_api_route("/assistant", lambda: FileResponse(dist / "index.html"), include_in_schema=False)
    app.mount("/", StaticFiles(directory=dist))
    server = uvicorn.Server(
        uvicorn.Config(app, lifespan="off", log_level="error", access_log=False, timeout_keep_alive=1, timeout_graceful_shutdown=5)
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        raise RuntimeError("Isolated preview unavailable")
                    await asyncio.sleep(0.05)
            payload = {
                "port": port,
                "out": str(out),
                "operator": duty.ACTOR,
                "question": QUESTION,
                "operations": operations,
                "key": client.headers["X-Aegis-Operator-Key"],
            }
            proc = await asyncio.create_subprocess_exec(
                "node",
                "scripts/assistant-s44.mjs" if selector else "scripts/assistant-s43.mjs" if operations else "scripts/assistant-s42.mjs",
                cwd=replay.ROOT / "frontend",
                stdin=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), timeout=120)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert proc.returncode == 0
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=12)
            assert not server.server_state.tasks and not server.server_state.connections, "Preview did not drain"


async def evaluate(ctn, client, store, out, dist):
    rid = await prepare(ctn, client, store)
    initial = await ledger(ctn, store)
    cases = {}

    async def check(label, project, message, expected, **extra):
        started = time.monotonic()
        frames = await chat(client, project, message, **extra)
        answers = [f for f in frames if f["type"] == "answer"]
        assert len(answers) == 1 and not any(f["type"] in {"proposal", "error"} for f in frames), [e["type"] for e in frames]
        decision = answers[0].get("verification", {})
        assert decision.get("reason") == expected, (label, decision, answers[0].get("text"))
        assert all(e.get("action") in (None, "research.query", "evidence.inspect") for e in frames)
        cases[label] = {**decision, "ms": round((time.monotonic() - started) * 1000)}
        print(label, decision, cases[label]["ms"], flush=True)
        return frames

    for hazard in ("泥石流", "雪崩", "冰湖溃决"):
        frames = await check(hazard, "paper", QUESTION.replace("泥石流", hazard), "citations")
        diff = next(e["comparison"] for e in frames if "comparison" in e)
        assert not any(m["changed"] for m in diff["metrics"])
        refs = next(e["receipts"] for e in frames if "receipts" in e)
        pages = []
        for row in refs:
            proof = (
                (await client.get(f"/api/v1/hazards/runs/{row['run_id']}/evidence", headers={"X-Aegis-Project": "paper"}))
                .raise_for_status()
                .json()
            )
            source = proof["inputs"][row["input_index"]]
            assert source["excerpt_sha256"] == row["fingerprint"] and source["batch_id"] == row["batch_id"]
            pages.append(source["page"])
        assert len(set(pages)) == 2
        cases[hazard]["pages"] = pages

    version = await check("version", "alpha", TERRAIN, "inputs")
    pinned = next(e["comparison"]["runs"] for e in version if "comparison" in e)
    assert pinned[0]["run_id"] == rid and pinned[0]["version"] != pinned[1]["version"]
    cases["version"]["versions"] = [r["version"] for r in pinned]
    refs = next(e["receipts"] for e in version if "receipts" in e)
    assert {r["run_id"] for r in refs} == {r["run_id"] for r in pinned}
    for r in refs:
        proof = (
            (await client.get(f"/api/v1/hazards/runs/{r['run_id']}/evidence", headers={"X-Aegis-Project": "alpha"}))
            .raise_for_status()
            .json()
        )
        source = proof["inputs"][r["input_index"]]
        assert (r["version"], r["batch_id"], r["tools"]) == (
            proof["input_version"],
            source["batch_id"],
            [s["tool"] for s in source["steps"]],
        )
    cases["version"]["receipts"] = len(refs)
    old = store._conn.execute(
        "SELECT run_id FROM runs JOIN research_ownership ON object_id=run_id WHERE project_id='alpha' AND region='波密县' "
        "AND hazard_type='debris_flow' AND status='completed' AND json_extract(request_json,'$.study_kind')='terrain' "
        "AND json_extract(request_json,'$.input_version') IS NULL LIMIT 1"
    ).fetchone()[0]
    await check("missing", "alpha", f"科研查证 {rid} 和 {old}", "evidence_gap")
    await check("mixed", "alpha", QUESTION, "incomparable")
    await check("single", "alpha", TERRAIN.replace("最近两次", "最近两次部分完成的"), "single")
    await check("empty", "paper", TERRAIN, "empty")
    repeated = await check("repeat", "alpha", TERRAIN, "inputs")
    assert next(e["comparison"]["runs"] for e in repeated if "comparison" in e) == pinned
    denied = await check("cross_project", "beta", f"科研查证 {rid} 和 {old}", "unavailable")
    assert rid not in str(denied) and old not in str(denied)
    duty_frames = await check("duty", None, QUESTION, "denied")
    query = next(e["handoff"]["question"] for e in duty_frames if "handoff" in e)
    profile = (await client.get("/api/v1/access/me")).raise_for_status().json()
    revision = next(row["revision"] for row in profile["projects"] if row["project_id"] == "paper")
    await check("resume", "paper", query, "citations", handoff={"project_id": "paper", "revision": revision})
    with patch.object(store, "summaries", side_effect=TimeoutError) as read:
        await check("timeout_injected", "paper", QUESTION, "timeout")
        assert read.call_count == 2
    await check("same_inputs", "alpha", "科研查证 波密最近两次泥石流历史研究", "stages")
    if dist:
        await browser(ctn, client, out, dist)
    assert initial == await ledger(ctn, store)
    from aegis.services.assistant.actions import research

    original = research.compare_runs
    loop = asyncio.get_running_loop()

    async def revoke():
        async with ctn.bundle.durability.acquire() as conn:
            await conn.execute("UPDATE research_memberships SET active=false WHERE project_id='alpha' AND person_id=$1", duty.ACTOR)

    def stale(*args, **kwargs):
        value = original(*args, **kwargs)
        asyncio.run_coroutine_threadsafe(revoke(), loop).result(timeout=3)
        return value

    with patch.object(research, "compare_runs", side_effect=stale):
        blocked = await chat(client, "alpha", TERRAIN)
        assert blocked[-2]["code"] == "E_ACCESS_CHANGED" and blocked[-1]["type"] == "done"
        assert blocked[0]["session_id"] == blocked[-1]["session_id"]
        assert all(e["seq"] == i and e["turn_id"] == blocked[0]["turn_id"] for i, e in enumerate(blocked, 1))
        assert not any(e["type"] in {"proposal", "answer", "result"} for e in blocked) and rid not in str(blocked)
        cases["revoke"] = {"state": "denied", "code": blocked[-2]["code"]}
    after = await ledger(ctn, store)
    assert after["runs"] == initial["runs"] and after["research_memberships"] != initial["research_memberships"]
    replay.save(out / "verification.json", {"cases": cases, "fixture_runs": 1, "runs": initial["runs"][0], "new_runs_during_reads": 0})


async def exercise(out: Path, folder: Path, db: str, dist: Path | None, *, operations: bool = False, selector: bool = False):
    dsn = duty.setup(out)
    if selector:
        from scripts.assistant_s44 import evaluate_selection as check
    elif operations:
        from scripts.assistant_s43 import evaluate_operations as check
    else:
        check = evaluate

    async def run(ctn, client, store):
        if selector or operations:
            await check(ctn, client, store, out, folder, dist)
        else:
            await check(ctn, client, store, out, dist)

    await in_clone(dsn, folder, db, run, operations=operations, batch="offline44" if selector else "")


async def in_clone(dsn: str, folder: Path, db: str, run, *, operations: bool = False, batch: str = ""):
    """Shared clone lifecycle. Caller installs its own network policy before application imports."""
    if not re.fullmatch(r"duty_[a-f0-9]{8}", db) or not re.fullmatch(r"postgresql://s0:[a-zA-Z0-9_-]+@127\.0\.0\.1:55493/" + db, dsn):
        raise ValueError("Expected a disposable verification database")
    import httpx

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
        pg_apply_migrations_on_start=False,
        delivery_mode="mock",
        retrieval_enabled=False,
        assistant_research_verification_enabled=True,
        assistant_duty_verification_enabled=operations or bool(batch),
        assistant_decision_batch=batch,
    )
    assert not config.llm_api_key and not config.hazard_llm_api_key
    from aegis.services.llm.llm_gateway import LlmGateway

    ctn = create_container(config, with_simulator=False, llm_gateway=LlmGateway(settings=config) if batch else None)
    await ctn.start(with_mock_agents=False, with_ingest_loop=False)
    try:
        ctn.settings.dataset_research_enabled = True
        assert ctn.datasets.ready and ctn.operator_auth.enabled
        async with ctn.bundle.durability.acquire() as conn:
            assert await conn.fetchval("SELECT current_database()") == db
            assert not await conn.fetchval("SELECT count(*) FROM operator_keys")
        issued = await ctn.operator_auth.issue_key(duty.ACTOR)
        try:
            transport = httpx.ASGITransport(app=create_app(config, container=ctn))
            headers = {"X-Aegis-Operator": duty.ACTOR, "X-Aegis-Operator-Key": issued.plaintext}
            async with httpx.AsyncClient(transport=transport, base_url="http://local", headers=headers, trust_env=False) as client:
                with research_copy(folder / "runs.sqlite.gz", restore=True) as store:
                    await run(ctn, client, store)
        finally:
            await ctn.operator_auth.revoke_key(duty.ACTOR, issued.key.key_id)
    finally:
        await ctn.shutdown()


def main(*, operations: bool = False, selector: bool = False):
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--seed-sha256", required=True)
    parser.add_argument("--dist", type=Path, help="Additionally run the production fixed path and compare against B1")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--candidate-only", action="store_true", help="Skip the additional fixed-path comparison")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions are required.")
    dist = replay.private(args.dist) if args.dist else None
    if dist and not (dist / "index.html").is_file():
        parser.error("Build a production preview first.")
    folder = replay.private(args.seed)
    if args.worker:
        out = replay.private(args.worker)
        db = os.environ["S2_DUTY_DSN"].rsplit("/", 1)[-1]
        assert out.parent == replay.WORK and not out.exists() and out.name == db.replace("_", "-")
        replay.verify_seed(folder, args.seed_sha256, os.environ["S42_IMAGE"], REFERENCE)
        asyncio.run(exercise(out, folder, db, dist, operations=operations, selector=selector))
        return
    image = subprocess.check_output(["docker", "image", "inspect", replay.IMAGE, "--format", "{{.Id}}"], text=True).strip()
    if not re.fullmatch("sha256:[a-f0-9]{64}", image) or replay.digest(replay.LOCK) != replay.LOCK_DIGEST:
        raise RuntimeError("Unrecognized image or S3 baseline lock")
    for fixed in [False, True] if dist and not args.candidate_only else [False]:
        replay.verify_seed(folder, args.seed_sha256, image, REFERENCE)
        tag = secrets.token_hex(4)
        out = replay.private(replay.WORK / f"duty-{tag}")
        print(f"Starting {'fixed' if fixed else 'candidate'} in {out.name}", flush=True)
        with replay.postgres(tag, image, restore=True) as (cid, db, env):
            with (folder / "postgres.dump").open("rb") as stream:
                subprocess.run(
                    ["docker", "exec", "-i", cid, "pg_restore", "-U", "s0", "-d", db, "--no-owner", "--no-privileges", "--exit-on-error"],
                    stdin=stream,
                    check=True,
                )
            if fixed:
                replay.worker(env, out, "--seed", str(folder), "--dist", str(replay.private(args.dist)))
                baseline = results(replay.ROOT / "reports/assistant-s41-20261231/B1")
                assert not differences(baseline, results(out)), "Legacy response drift"
                print("Legacy 10 partitions match B1", flush=True)
            else:
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(Path(__file__).with_name("assistant_s44.py"))
                        if selector
                        else str(Path(__file__).with_name("assistant_s43.py"))
                        if operations
                        else __file__,
                        "--seed",
                        str(folder),
                        "--seed-sha256",
                        args.seed_sha256,
                        "--worker",
                        str(out),
                        *(["--dist", str(dist)] if dist else []),
                    ],
                    env=dict(env, S42_IMAGE=image),
                    check=True,
                )
        replay.verify_seed(folder, args.seed_sha256, image, REFERENCE)


if __name__ == "__main__":
    main()
