"""Local S4 readiness check only. No model clients, no billable trials, no exports."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import sys
import zipfile
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ("duty", "data", "research")
SEED = 431901


def verify_baseline(lock: Path) -> str:
    frozen = json.loads(lock.read_bytes())
    bundle = lock.with_name("sources.zip")
    if hashlib.sha256(bundle.read_bytes()).hexdigest() != frozen["archive_sha256"] or frozen["model_planning"] is not False:
        raise ValueError("固定组归档不匹配")
    with zipfile.ZipFile(bundle) as archive:
        for field, expected in frozen["files"].items():
            if (
                hashlib.sha256(archive.read(field)).hexdigest() != expected
                or hashlib.sha256((ROOT / field).read_bytes()).hexdigest() != expected
            ):
                raise ValueError(f"固定组文件发生变化 {field}")
    for field, checksum in frozen["verification"].items():
        if hashlib.sha256((lock.parent.parent / field).read_bytes()).hexdigest() != checksum:
            raise ValueError(f"验收证据发生变化 {field}")
    return frozen["archive_sha256"]


def schedule(slots: dict[str, list[str]]) -> list[dict]:
    """Three paired blocks, balanced BC/CB within every business and repetition."""
    if (
        set(slots) != set(GROUPS)
        or any(len(v) != 10 for v in slots.values())
        or len({key for group in slots.values() for key in group}) != 30
    ):
        raise ValueError("需要三组各十个独立题位")
    rng = random.Random(SEED)
    result = []
    for repeat in range(1, 4):
        pairs = []
        for topic in GROUPS:
            for j, key in enumerate(slots[topic]):
                order = "BC" if (j + repeat) % 2 else "CB"
                pairs.append((key, order))
        rng.shuffle(pairs)
        for key, order in pairs:
            for arm in order:
                result.append({"slot": key, "repeat": repeat, "group": arm, "session": f"{key}-{repeat}-{arm}", "status": "not_run"})
    return result


async def prepare(ctn, client, out: Path, *, baseline: str) -> None:
    from aegis.services.runs import service
    from scripts import assistant_s2_duty as duty
    from scripts import assistant_s3_cases as cases
    from scripts.assistant_s3_drills import EVENTS

    def save(name, doc):
        with (out / name).open("x", encoding="utf-8") as stream:
            json.dump(doc, stream, ensure_ascii=False, indent=2)

    prior = {
        (v, cases.HAZARDS[i % 5][0])
        for group in (cases.TERRAIN, cases.REGIONS, cases.ADDITIONAL, cases.FRESH, cases.INDEPENDENT)
        for i, v in enumerate(group)
    }
    subjects = [(v, *next(h for h in cases.HAZARDS if (v, h[0]) not in prior)) for v in cases.TERRAIN[:10]]
    records = json.loads((out / "archive-drafts.json").read_bytes())
    drafts = []
    for record in records:
        if record["record_id"] not in EVENTS and all(r["date"] != record["date"] for r in drafts):
            drafts.append(record)
    drafts = drafts[:10]
    version = await duty.process_asset(client, "precip-daily", "import", ctn.datasets.asset("precip-daily").version)
    ctn.settings.dataset_research_enabled = True
    async with ctn.bundle.durability.acquire() as conn:
        await conn.execute("INSERT INTO research_projects(project_id,name) VALUES('paper','S4 offline')")
        await conn.execute("INSERT INTO research_memberships(project_id,person_id,can_start) VALUES('paper',$1,true)", duty.ACTOR)
        rows = await conn.fetch(
            """SELECT DISTINCT ON (date_trunc('day',occurred_at at time zone 'UTC'))
                  dataset_id, version, record_id, region_code, occurred_at, record
               FROM dataset_records WHERE dataset_id='precip-daily' AND version=$1 AND occurred_at >= $2
                  AND occurred_at < $3 AND record->>'quality'='ok' AND (record->>'value')::float BETWEEN 0 AND 5
               ORDER BY date_trunc('day',occurred_at at time zone 'UTC'), (record->>'value')::float, record_id LIMIT 10""",
            version,
            datetime(2022, 9, 1, tzinfo=UTC),
            datetime(2022, 10, 1, tzinfo=UTC),
        )
    assert len(drafts) == len(rows) == len(subjects) == 10
    save(
        "selection.json",
        {"baseline": baseline, "archive": [r["record_id"] for r in drafts], "rain": [r["record_id"] for r in rows], "terrain": subjects},
    )
    rain = [await duty.replay(client, dict(row), ask_assistant=False) for row in rows]
    assert any(r["mm"] == 0 for r in rain) and any(r["mm"] > 0 for r in rain)
    os.environ["AEGIS_TERRAIN_ENABLED"] = "1"
    memory = service.RunStore(Path(":memory:"))
    store = service.RunService(memory)
    store._next_reap = float("inf")
    service.reset_run_service(store)
    try:
        studies = [await cases.create_case(client, memory, *subject, True) for subject in subjects]
    finally:
        service.reset_run_service()
        memory.close()
    assert len({r["id"] for case in studies for r in case["runs"]}) == 20
    slots = {topic: [f"{topic}-{i + 1:02d}" for i in range(10)] for topic in GROUPS}
    bank = {k: v for group, data in zip(GROUPS, [drafts, rain, studies], strict=True) for k, v in zip(slots[group], data, strict=True)}
    plan = schedule(slots)
    assert Counter(r["group"] for r in plan) == {"B": 90, "C": 90}
    assert len({r["session"] for r in plan}) == 180
    save("local-objects.json", bank)
    save("schedule.json", plan)
    save(
        "preflight.json",
        {
            "baseline": baseline,
            "seed": SEED,
            "mode": "local_materials_only",
            "independent_formal_set": False,
            "outbound_allowed": False,
            "pilot_budget": None,
            "formal_budget": None,
            "paid_requests": 0,
            "completed_experiments": 0,
            "reserved_slots": len(plan),
            "approval_required": ["model", "destination", "allowed_fields", "pilot_budget"],
            "not_ready": ["scenario_scoring", "dynamic_planner", "reproducible_session_reset", "request_meter"],
        },
    )
    print("S4 local-only readiness", len(drafts), len(rain), len(studies), len(plan), "zero trials")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "backend"))
    from scripts import assistant_s2_duty as duty

    parser = argparse.ArgumentParser()
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.out.exists():
        parser.error("Use a fresh private output directory with assertions enabled.")
    digest = verify_baseline(args.lock.resolve(strict=True))
    asyncio.run(duty.main(args.out.resolve(), s3=True, after_archives=partial(prepare, baseline=digest)))
