"""Run from backend/ against the isolated S2 duty verifier DB, with a closed S2 archive.

Use --out ../.tmp-verify/assistant-s3/<new-folder> and --archive <alpha/beta runs.sqlite>.
Requires frontend dev dependencies and Playwright Chromium. No model or field access.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from functools import partial
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]


async def verify_papers(client: httpx.AsyncClient, out: Path) -> None:
    """Six fresh, confirmed jobs. Compare against actual stored citation pages, in request order."""
    headers = {"X-Aegis-Project": "paper"}

    async def chat(message, expected):
        response = await client.post("/api/v1/assistant/chat", headers=headers, json={"message": message, "progressive": True})
        response.raise_for_status()
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        rows = [f for f in events if f["type"] == expected]
        assert len(rows) == 1, [(e["type"], e.get("code"), str(e.get("text", ""))[:120]) for e in events]
        return rows[0]

    changes = {}
    for hazard, name, topics in [
        ("debris_flow", "泥石流", ("资料精度与溯源", "物源与出山口")),
        ("avalanche", "雪崩", ("沟槽、路径与运动区", "风运雪与风速")),
        ("lake_outburst", "冰湖溃决", ("遥感影像与边界", "公路路基与道路损害")),
    ]:
        runs = []
        refs = []
        for topic in topics:
            proposal = await chat(f"发起波密县{name}历史研究，关注{topic}", "proposal")
            assert proposal["action"] == "research.start" and proposal["args"]["region"] == "波密县"
            path = f"/api/v1/assistant/actions/{proposal['action_id']}/confirm"
            response = await client.post(path, headers=headers, json={})
            response.raise_for_status()
            decision = response.json()
            assert decision["status"] == "executed", decision.get("reason")
            row = decision["result"]["research_runs"][0]
            assert row["hazard_type"] == hazard
            rid = row["run_id"]
            runs.append(rid)
            url = f"/api/v1/hazards/runs/{rid}"
            async with asyncio.timeout(90):
                while True:
                    state = (await client.get(url, headers=headers)).raise_for_status().json()
                    if state["status"] not in {"pending", "running"}:
                        break
                    await asyncio.sleep(0.2)
            assert state["status"] == "completed", (hazard, state["status"], state.get("error"))
            receipt = (await client.get(url + "/evidence", headers=headers)).raise_for_status().json()
            assert receipt["status"] == "verified", receipt.get("reason")
            refs.append({(r["page"], r["excerpt_sha256"]) for r in receipt["inputs"] if r["step"] == "literature.retrieve"})
        assert runs[0] != runs[1] and refs[0] != refs[1], (hazard, refs)
        result = await chat("对比 " + " 和 ".join(runs), "result")
        diff = result["comparison"]
        assert diff["state"] == "verified" and [r["run_id"] for r in diff["runs"]] == runs, diff["summary"]
        assert diff["changes"] and all(r["fields"] == ["citation"] for r in diff["changes"]), diff["summary"]
        assert len(diff["metrics"]) == 3 and all(r["changed"] is False for r in diff["metrics"]), diff["summary"]
        expected = {"debris_flow": [14, 25], "avalanche": [4, 5], "lake_outburst": [4, 10]}
        assert [[ref["page"] for ref in side] for side in diff["changes"][0]["citations"]] == [[n] for n in expected[hazard]]
        for change in diff["changes"]:
            for idx, group in enumerate(change["citations"]):
                assert group and all((ref["page"], ref["excerpt_sha256"]) in refs[idx] for ref in group)
        changes[hazard] = {key: diff[key] for key in ("summary", "metrics", "changes", "stages", "runs")}
        print(hazard, [[c[0] for c in group] for group in refs], diff["summary"], flush=True)
    (out / "paper-comparisons.json").write_text(json.dumps(changes, ensure_ascii=False, indent=2), encoding="utf8")

    # Exercise the proposal, approval, actual four-tile calculation and both frozen receipts.
    os.environ["AEGIS_TERRAIN_ENABLED"] = "1"
    terrain = {}
    for focus in ("坡度", "高程分析"):
        proposal = await chat(f"发起八宿县崩塌危岩地形研究，关注{focus}", "proposal")
        assert proposal["action"] == "research.start" and proposal["args"]["region"] == "八宿县"
        confirm = await client.post(f"/api/v1/assistant/actions/{proposal['action_id']}/confirm", headers=headers, json={})
        decision = confirm.raise_for_status().json()
        assert decision["status"] == "executed", decision.get("reason")
        run = decision["result"]["research_runs"][0]
        assert run["hazard_type"] == "rockfall"
        url = "/api/v1/hazards/runs/" + run["run_id"]
        async with asyncio.timeout(120):
            while True:
                state = (await client.get(url, headers=headers)).raise_for_status().json()
                if state["status"] not in {"pending", "running"}:
                    break
                await asyncio.sleep(0.25)
        assert state["status"] == "completed", state.get("error")
        receipt = (await client.get(url + "/evidence", headers=headers)).raise_for_status().json()
        rows = [r for r in receipt["inputs"] if r.get("terrain")]
        assert receipt["status"] == "verified" and len(rows) == 4
        pages = await client.get("/api/v1/hazards/literature/pages", headers=headers, params={"version": rows[0]["version"], "q": "地质"})
        assert pages.raise_for_status().json()["hits"] and pages.json()["version"] == rows[0]["version"]
        assert {Path(r["file"]).name[:7] for r in rows} == {"N29E096", "N29E097", "N30E096", "N30E097"}
        terrain[run["run_id"]] = rows
    assert len(terrain) == 2
    result = await chat("对比 " + " 和 ".join(terrain), "result")
    assert result["comparison"]["state"] == "verified", result["comparison"]["summary"]
    (out / "terrain-runs.json").write_text(json.dumps(terrain, ensure_ascii=False, indent=2), encoding="utf8")


async def browser(
    ctn, client, out, *, sourcepath, db, dist, benchmark, scenarios, access_only, holdout, profile_reads=False, drills_only=False
):
    import uvicorn

    from scripts import assistant_s2_duty as check
    from scripts.assistant_s0 import SINGLES

    ctn.settings.dataset_research_enabled = True
    from aegis.api.app import create_app
    from aegis.services.runs import service

    async with ctn.bundle.durability.acquire() as conn:
        for project in ("alpha", "beta", "paper"):
            await conn.execute("INSERT INTO research_projects(project_id,name) VALUES($1,$1)", project)
            await conn.execute(
                "INSERT INTO research_memberships(project_id,person_id,can_start) VALUES($1,$2,$3)",
                project,
                check.ACTOR,
                project == "paper",
            )
    assert sourcepath.exists() and not Path(str(sourcepath) + "-wal").exists()
    memory = service.RunStore(Path(":memory:"))
    with closing(sqlite3.connect(sourcepath.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        source.backup(memory._conn)
    store = service.RunService(memory)
    store._next_reap = float("inf")
    service.reset_run_service(store)
    from scripts.assistant_s3_cases import freeze

    freeze(out, holdout)
    if drills_only:
        from scripts.assistant_s3_drills import exercise

        try:
            await exercise(ctn, client, out, db)
        finally:
            service.reset_run_service()
            memory.close()
        return
    if profile_reads or scenarios or access_only or holdout:
        try:
            if profile_reads:
                from scripts.assistant_s3_profile import measure

                await measure(client, out)
            elif access_only:
                warning = json.loads((out / "archive-drafts.json").read_text(encoding="utf8"))[0]["warning_id"]
                await revocation(ctn, client, out, memory, db, warning)
            else:
                from scripts.assistant_s3_cases import evaluate

                # The offline study guard requires a locally pinned tile before
                # build_terrain. Keep the process-wide external network ban.
                if holdout:
                    os.environ["AEGIS_TERRAIN_ENABLED"] = "1"
                await evaluate(ctn, client, out, memory, holdout)
        finally:
            service.reset_run_service()
            memory.close()
        return
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(ctn.settings, container=ctn), host="127.0.0.1", port=57127, lifespan="off", access_log=False, log_level="error"
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(40):
            if server.started:
                break
            await asyncio.sleep(0.1)
        assert server.started
        from scripts.assistant_s3_drills import exercise

        exercises = await exercise(ctn, client, out, db)
        await verify_papers(client, out)
        env = {k: v for k, v in os.environ.items() if k not in ("POSTGRES_PASSWORD", "S2_DUTY_DSN")}
        env.update(AEGIS_API_TARGET="http://127.0.0.1:57127")
        proc = await asyncio.create_subprocess_exec(
            "node", "scripts/assistant-s3.mjs", cwd=ROOT / "frontend", env=env, stdin=asyncio.subprocess.PIPE
        )
        sample = json.loads((out / "archive-drafts.json").read_text(encoding="utf8"))[0]
        payload = {
            "operator": check.ACTOR,
            "key": client.headers["X-Aegis-Operator-Key"],
            "out": str(out),
            "singles": SINGLES,
            "warning": sample["warning_id"],
            "exercises": [
                {
                    "question": row["question"],
                    "source": row["lineage"]["links"][0]["drill_source"],
                    "warning": row["trace"]["warning_id"],
                    "tasks": row["trace"]["task_units"],
                }
                for row in exercises
            ],
            "clean": next(row["batch_id"] for row in sample["batches"] if row["operation"] == "clean"),
            "dist": str(dist) if dist else None,
            "benchmark": benchmark,
        }
        try:
            await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), timeout=420 if benchmark else 180)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        assert proc.returncode == 0
        await revocation(ctn, client, out, memory, db, exercises[0]["trace"]["warning_id"])
    finally:
        server.should_exit = True
        await task
        service.reset_run_service()
        memory.close()


async def revocation(ctn, client, out, memory, db, warning):
    # Use only newly issued temporary principals and the disposable duty_<tag> DB.
    import threading

    from aegis.services.assistant.actions import research
    from scripts import assistant_s2_duty as check

    alpha = {"X-Aegis-Project": "alpha"}
    beta = {"X-Aegis-Project": "beta"}

    def rid(project):
        return memory._conn.execute(
            "SELECT run_id FROM runs JOIN research_ownership ON object_id=run_id "
            "WHERE project_id=? AND status='completed' ORDER BY created_at DESC LIMIT 1",
            (project,),
        ).fetchone()[0]

    pre = "/api/v1/hazards/runs/"
    a, b = rid("alpha"), rid("beta")
    assert (await client.get(pre + a + "/evidence", headers=alpha)).status_code == 200
    assert (await client.get(pre + a + "/evidence", headers=beta)).status_code == 404
    assert (await client.get(pre + a + "/evidence")).status_code == 403
    assert (await client.get("/api/v1/datasets/lineage", params={"warning_id": warning}, headers=alpha)).status_code == 403
    assert (await client.get(pre + b + "/export", headers=beta)).status_code == 403
    assert (await client.get(pre + b + "/report", headers=beta)).status_code == 200
    async with ctn.bundle.durability.acquire() as conn:
        assert (await conn.fetchval("SELECT current_database()")) == db
        await conn.execute(
            "UPDATE research_memberships SET can_start=true, can_export=true WHERE project_id IN ('alpha','beta') AND person_id=$1",
            check.ACTOR,
        )
    assert (await client.get(pre + a + "/export", headers=alpha)).status_code == 200

    async def pending(headers, question):
        response = await client.post("/api/v1/assistant/chat", headers=headers, json={"message": question})
        frames = [json.loads(s[5:]) for s in response.raise_for_status().text.splitlines() if s.startswith("data:")]
        proposals = [f for f in frames if f["type"] == "proposal"]
        assert len(proposals) == 1, [(f["type"], f.get("text")) for f in frames]
        return "/api/v1/assistant/actions/" + proposals[0]["action_id"], frames[0]["session_id"]

    old, session = await pending(alpha, "发起波密县泥石流历史研究")
    other, _ = await pending(beta, "发起波密县雪崩历史研究")
    drill = (
        (await client.post("/api/v1/assistant/actions", json={"action": "drill.start", "params": {"scenario": "surge", "ticks": 1}}))
        .raise_for_status()
        .json()
    )
    duty = "/api/v1/assistant/actions/" + drill["action_id"]
    for path, headers in [(old, alpha), (other, beta), (duty, {})]:
        assert (await client.get(path, headers=headers)).raise_for_status().json()["status"] == "proposed"
    assert (await client.get(old, headers=beta)).status_code in (403, 404)
    count = memory._conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    profile = (await client.get("/api/v1/access/me")).raise_for_status().json()
    rev = next(p["revision"] for p in profile["projects"] if p["project_id"] == "alpha")
    transfer = {"message": "查询最近 5 项研究任务", "handoff": {"project_id": "alpha", "revision": rev}, "progressive": True}
    chat_url = "/api/v1/assistant/chat"
    for context, body in [
        (alpha, {**transfer, "session_id": session}),
        (beta, transfer),
        ({}, transfer),
        (alpha, {**transfer, "handoff": {"project_id": "alpha", "revision": rev + ".stale"}}),
        (alpha, {**transfer, "region_code": "540121"}),
        (alpha, {**transfer, "reporter": "测试员"}),
    ]:
        assert (await client.post(chat_url, headers=context, json=body)).status_code == 403
    for message in ("发起波密县泥石流历史研究", f"查看研究任务 {a}", "查询最近 5 项研究任务，并发起演练"):
        bad = await client.post(chat_url, headers=alpha, json={**transfer, "message": message})
        assert "E_HANDOFF_INVALID" in bad.text and not any(k in bad.text for k in ('"type":"proposal"', '"type":"result"'))
    resumed = (await client.post(chat_url, headers=alpha, json=transfer)).raise_for_status()
    assert '"research_runs"' in resumed.text and b not in resumed.text
    fn = research.compare_runs
    started, release = threading.Event(), threading.Event()

    def delayed(*args):
        result = fn(*args)
        started.set()
        if not release.wait(6):
            raise TimeoutError
        return result

    research.compare_runs = delayed
    try:
        chat = asyncio.create_task(
            client.post(
                "/api/v1/assistant/chat",
                headers=alpha,
                json={"message": "对比波密最近两次已完成的泥石流历史灾害分析研究任务", "progressive": True},
            )
        )
        assert await asyncio.to_thread(started.wait, 6)
        async with ctn.bundle.durability.acquire() as conn:
            assert (await conn.fetchval("SELECT current_database()")) == db
            await conn.execute("UPDATE research_memberships SET active=false WHERE project_id='alpha' AND person_id=$1", check.ACTOR)
        release.set()
        response = await chat
        assert '"comparison"' not in response.text and '"research_runs"' not in response.text
    finally:
        research.compare_runs = fn
        release.set()
    for suffix in ("", "/report", "/evidence", "/export"):
        assert (await client.get(pre + a + suffix, headers=alpha)).status_code == 403
    revoked = await client.post("/api/v1/assistant/chat", headers=alpha, json={"message": "继续", "session_id": session})
    assert revoked.status_code == 403
    assert (await client.post(chat_url, headers=alpha, json=transfer)).status_code == 403
    assert (await client.post(old + "/confirm", headers=alpha, json={})).status_code == 403
    for headers in (beta, {}):
        attempt = await client.post(old + "/confirm", headers=headers, json={})
        assert attempt.status_code in (403, 404) or attempt.json().get("status") == "rejected"
        switched = await client.post(
            "/api/v1/assistant/chat",
            headers=headers,
            json={"message": "查询最近的研究任务", "session_id": session, "progressive": True},
        )
        frames = [json.loads(s[5:]) for s in switched.raise_for_status().text.splitlines() if s.startswith("data:")]
        assert frames[0]["session_id"] != session and frames[0]["context_reset"] and a not in switched.text
    for path, headers in [(other, beta), (duty, {})]:
        assert (await client.get(path, headers=headers)).raise_for_status().json()["status"] == "proposed"
    assert memory._conn.execute("SELECT count(*) FROM runs").fetchone()[0] == count
    assert (await client.get(pre + b + "/report", headers=beta)).status_code == 200
    assert (await client.get("/api/v1/datasets/lineage", params={"warning_id": warning})).status_code == 200
    print("revocation during alpha read: blocked current result + status, evidence, export and report; beta and duty available")
    (out / "revocation.json").write_text(
        json.dumps(
            {
                "blocked": [
                    "handoff_stale_revision",
                    "handoff_wrong_scope",
                    "handoff_old_session",
                    "handoff_after_revocation",
                    "handoff_object_id",
                    "handoff_write",
                    "handoff_region",
                    "handoff_reporter",
                    "project_to_duty_lineage",
                    "duty_to_project_receipt",
                    "cross_project_receipt",
                    "read_only_export",
                    "inflight",
                    "session",
                    "status",
                    "evidence",
                    "report",
                    "export",
                    "stale_confirm",
                    "other_project_confirm",
                    "duty_confirm",
                ],
                "available": ["beta_proposal", "duty_proposal", "beta_report", "duty_lineage"],
                "new_runs_after_revoke": 0,
            }
        ),
        encoding="utf8",
    )


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "backend"))
    from scripts import assistant_s2_duty as check

    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--scenarios", action="store_true", help="Run the two isolated 20-case suites separately from the browser suite")
    parser.add_argument("--holdout", action="store_true", help="Run the separate terrain and 2022 precipitation cohort")
    parser.add_argument(
        "--additional",
        dest="holdout",
        action="store_const",
        const="additional",
        help="Use the July 2022 cohort and distinct terrain subjects",
    )
    parser.add_argument(
        "--independent",
        dest="holdout",
        action="store_const",
        const="independent",
        help="Independent May 2022 and terrain subjects for the historical drill gate",
    )
    parser.add_argument("--drills-only", action="store_true")
    parser.add_argument("--access-only", action="store_true")
    parser.add_argument(
        "--fresh",
        dest="holdout",
        action="store_const",
        const="fresh",
        help="Unseen region/hazard combinations and December daily observations",
    )
    parser.add_argument("--profile-reads", action="store_true", help="Time four real authenticated reads in the disposable database")
    parser.add_argument("--dist", type=Path, help="Local production build to preview")
    parser.add_argument("--benchmark", action="store_true", help="Include S0-style timing in a production preview")
    args = parser.parse_args()
    if not __debug__ or args.out.exists():
        parser.error("Assertions must be enabled. Use a fresh output folder.")
    db = os.environ.get("S2_DUTY_DSN", "").rsplit("/", 1)[-1]
    if args.benchmark and not args.dist:
        parser.error("The timing comparison requires a production build")
    dist = args.dist.resolve(strict=True) if args.dist else None
    if dist and not (dist / "index.html").is_file():
        parser.error("Invalid frontend build")
    verify = partial(
        browser,
        sourcepath=args.archive.resolve(strict=True),
        db=db,
        dist=dist,
        benchmark=args.benchmark,
        scenarios=args.scenarios,
        access_only=args.access_only,
        drills_only=args.drills_only,
        profile_reads=args.profile_reads,
        holdout=args.holdout,
    )
    asyncio.run(check.main(args.out.resolve(), s3=True, after_archives=verify))
