"""One isolated S4.1 worker. Only the controller starts these processes."""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import re
import sqlite3
import sys
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import assistant_s2_duty as duty
from scripts import assistant_s3 as s3
from scripts import assistant_s3_drills as drills

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def research_copy(source: Path, *, restore: bool):
    from aegis.services.runs import service

    store = service.RunStore(Path(":memory:"))
    try:
        if restore:
            with gzip.open(source, "rb") as f:
                store._conn.deserialize(f.read())
            store._conn.execute("PRAGMA query_only=ON")
        else:
            if any(Path(str(source) + ext).exists() for ext in ("-wal", "-journal")):
                raise RuntimeError("Close the research archive before replay.")
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                src.backup(store._conn)
        assert store._conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        runs = service.RunService(store)
        runs._next_reap = float("inf")
        service.reset_run_service(runs)
        yield store
    finally:
        service.reset_run_service()
        # RunStore.close clears leases. Only the disposable in-memory copy
        # may leave query-only mode, after all assertions and client work.
        if restore:
            store._conn.execute("PRAGMA query_only=OFF")
        store.close()


async def seed(ctn, client, out: Path, *, archive: Path, db: str):
    """Generate IDs once. No test arm will rebuild or resubmit the business objects."""
    ctn.settings.dataset_research_enabled = True
    async with ctn.bundle.durability.acquire() as conn:
        for project in ("alpha", "beta", "paper"):
            await conn.execute("INSERT INTO research_projects(project_id,name) VALUES($1,$1)", project)
            await conn.execute(
                "INSERT INTO research_memberships(project_id,person_id,can_start) VALUES($1,$2,$3)",
                project,
                duty.ACTOR,
                project == "paper",
            )
    with research_copy(archive, restore=False) as memory:
        await drills.exercise(ctn, client, out, db)
        await s3.verify_papers(client, out)
        # Real daily values, including zero, are read by original record and time.
        dataset = "precip-daily"
        version = await duty.process_asset(client, dataset, "import", ctn.datasets.asset(dataset).version)
        rows = []
        async with ctn.bundle.durability.acquire() as conn:
            for record in ("PR-540321-01:2022-09-01", "PR-540321-01:2022-09-02"):
                row = await conn.fetchrow(
                    "SELECT dataset_id,version,record_id,region_code,occurred_at,record FROM dataset_records "
                    "WHERE dataset_id=$1 AND version=$2 AND record_id=$3",
                    dataset,
                    version,
                    record,
                )
                assert row
                rows.append(dict(row))
        samples = [await duty.replay(client, row, ask_assistant=False) for row in rows]
        assert [s["mm"] for s in samples] == [0.15, 0.0]
        (out / "rain.json").write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf8")
        await ctn.bundle.durability.flush(timeout_ms=5000)
        assert not memory._conn.in_transaction
        assert not memory._conn.execute("SELECT 1 FROM runs WHERE status IN ('pending','running')").fetchone()
        with gzip.open(out / "runs.sqlite.gz", "xb", compresslevel=5) as f:
            f.write(memory._conn.serialize())


async def browser(ctn, client, out, seed_path, dist):
    import shutil

    import uvicorn

    from aegis.api.app import create_app
    from scripts.assistant_s0 import SINGLES
    from scripts.assistant_s41_checks import load

    for name in ("paper-comparisons.json", "terrain-runs.json"):
        shutil.copyfile(seed_path / name, out / name)
    exercises = [load(seed_path, "exercise-" + key.split(":")[1]) for key in drills.EVENTS]
    draft = load(seed_path, "archive-drafts")[0]
    payload = {
        "operator": duty.ACTOR,
        "key": client.headers["X-Aegis-Operator-Key"],
        "out": str(out),
        "singles": SINGLES,
        "dist": str(dist),
        "benchmark": False,
        "warning": draft["warning_id"],
        "clean": next(b["batch_id"] for b in draft["batches"] if b["operation"] == "clean"),
        "exercises": [
            {
                "question": row["question"],
                "source": row["lineage"]["links"][0]["drill_source"],
                "warning": row["trace"]["warning_id"],
                "tasks": row["trace"]["task_units"],
            }
            for row in exercises
        ],
    }
    # Bind before sending a temporary token. Avoid a different server taking the port.
    import socket

    server = uvicorn.Server(uvicorn.Config(create_app(ctn.settings, container=ctn), lifespan="off", access_log=False, log_level="error"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 57127))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        raise RuntimeError("Test server stopped")
                    await asyncio.sleep(0.05)
            env = {
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "COMSPEC",
                    "USERPROFILE",
                    "TEMP",
                    "TMP",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "HOME",
                    "PLAYWRIGHT_BROWSERS_PATH",
                    "PROGRAMFILES",
                    "PATHEXT",
                    "WINDIR",
                    "PROGRAMDATA",
                    "HOMEDRIVE",
                    "HOMEPATH",
                }
            }
            env["AEGIS_API_TARGET"] = "http://127.0.0.1:57127"
            proc = await asyncio.create_subprocess_exec(
                "node", "scripts/assistant-s3.mjs", cwd=ROOT / "frontend", env=env, stdin=asyncio.subprocess.PIPE
            )
            try:
                await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), timeout=360)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert proc.returncode == 0
        finally:
            server.should_exit = True
            await task


async def replay(out: Path, folder: Path, dist: Path, db: str):
    dsn = duty.setup(out)
    import httpx

    from aegis.config import Settings

    Settings.model_config["env_file"] = None
    from aegis.api.app import create_app
    from aegis.container import create_container
    from scripts.assistant_s41_checks import facts, ledger, load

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
    )
    assert not config.llm_api_key and not config.hazard_llm_api_key
    ctn = create_container(config, with_simulator=False)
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
                    initial = await facts(ctn, client, store, folder)
                    (out / "facts.json").write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf8")
                    print("Restored ledger and API facts checked", flush=True)
                    await browser(ctn, client, out, folder, dist)
                    assert initial["tables"] == await ledger(ctn, store), "Unexpected ledger mutation during read-only replay"
                    await s3.revocation(ctn, client, out, store, db, initial["drills"][0][0])
                    changed = await ledger(ctn, store)
                    assert changed["research_memberships"] != initial["tables"]["research_memberships"]
                    assert changed["runs"] == initial["tables"]["runs"]
                    (out / "isolation.json").write_text(
                        json.dumps(
                            {
                                "cold_sessions": True,
                                "empty_summary_cache": True,
                                "query_only": True,
                                "unchanged_after_reads": True,
                                "grants_before": initial["tables"]["research_memberships"][1],
                                "grants_after": changed["research_memberships"][1],
                                "run_count": changed["runs"][0],
                            }
                        ),
                        encoding="utf8",
                    )
            assert load(out, "revocation")["new_runs_after_revoke"] == 0
        finally:
            await ctn.operator_auth.revoke_key(duty.ACTOR, issued.key.key_id)
    finally:
        await ctn.shutdown()


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--dist", type=Path)
    args = parser.parse_args()
    db = os.environ.get("S2_DUTY_DSN", "").rsplit("/", 1)[-1]
    out = args.out.resolve()
    if (
        not __debug__
        or out.exists()
        or not re.fullmatch("duty_[0-9a-f]{8}", db)
        or out.name != db.replace("_", "-")
        or not out.is_relative_to(ROOT / ".tmp-verify/assistant-s41")
    ):
        parser.error("Use the S4.1 controller and a fresh isolated directory.")
    if args.archive:
        asyncio.run(duty.main(out, s3=True, after_archives=partial(seed, archive=args.archive.resolve(strict=True), db=db)))
    else:
        asyncio.run(replay(out, args.seed.resolve(strict=True), args.dist.resolve(strict=True), db))


if __name__ == "__main__":
    run()
