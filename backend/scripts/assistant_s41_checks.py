"""S4.1 equivalence oracle. Never compare generated login keys, clocks or timing samples."""

from __future__ import annotations

import hashlib
import json
from itertools import permutations
from pathlib import Path

from scripts import assistant_s2_duty as duty
from scripts.assistant_s0 import SINGLES

TABLES = (
    "access_people",
    "research_projects",
    "research_memberships",
    "operators",
    "warnings",
    "assistant_alerts",
    "handling_spaces",
    "handling_tasks",
    "chain_runs",
    "standardized_task_units",
    "workflow_instances",
    "dataset_versions",
    "dataset_records",
    "dataset_active",
    "dataset_consumption",
    "dataset_jobs",
)
DENIALS = frozenset(
    [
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
    ]
)


def load(folder: Path, name: str):
    return json.loads((folder / f"{name}.json").read_bytes())


def fingerprint(value) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


async def ledger(ctn, memory):
    result = {}
    async with ctn.bundle.durability.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        for table in TABLES:
            # Small dedicated fixture only. No free SQL identifiers supplied by the caller.
            rows = await conn.fetch(f'SELECT to_jsonb(t)::text FROM "{table}" t')
            result[table] = [len(rows), fingerprint(sorted(r[0] for r in rows))]
    for table in ("runs", "run_receipts", "research_ownership"):
        rows = [tuple(row) for row in memory._conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
        result[table] = [len(rows), fingerprint(rows)]
    return result


async def facts(ctn, client, store, seed):
    """Compare against both the original business artifacts and the other arm."""
    assert not ctn.assistant.llm_available and not ctn.assistant._sessions and not ctn.assistant._polish_cache
    assert not store._summary_rows and store._conn.execute("PRAGMA query_only").fetchone()[0] == 1
    profile = (await client.get("/api/v1/access/me")).raise_for_status().json()
    assert profile["operator_id"] == profile["person_id"] == duty.ACTOR and profile["duty_role"] == "lead"
    profile["projects"].sort(key=lambda p: p["project_id"])
    assert {p["project_id"]: p["can_start"] for p in profile["projects"]} == {"alpha": False, "beta": False, "paper": True}
    records = await ledger(ctn, store)
    assert records["warnings"][0] == records["chain_runs"][0] == 3 and records["handling_tasks"][0] == 15
    result = {"tables": records, "access": profile, "queries": {}, "drills": [], "papers": [], "rain": []}
    for file in sorted(seed.glob("exercise-*.json")):
        original = json.loads(file.read_bytes())
        frame = await duty.ask(client, original["question"], "warning.explain")
        assert frame["scope"] == "drill" and frame["duty_check"]["state"] == "ready"
        keys = ("warning_id", "event_id", "trace_id", "task_unit_ids", "duty_check", "lineage")
        actual = {k: frame[k] for k in keys}
        assert actual == {k: original["answer"][k] for k in keys}, file.name
        result["drills"].append([frame["warning_id"], fingerprint(actual)])
    for point in load(seed, "rain"):
        report = await duty.inspect_chain(client, "trace_id", point["trace_id"])
        [row] = [r for r in report["items"] if r["stage"] == "perceive" and r["batch_id"] == point["batch_id"]]
        assert row["version"] == point["version"] and row["batch_status"] == "verified"
        assert row["evidence"]["input"][0]["value"] == point["mm"] and row["evidence"]["event_id"] == point["event_id"]
        result["rain"].append([point["mm"], fingerprint(report)])
    for hazard, expected in load(seed, "paper-comparisons").items():
        question = "对比 " + " 和 ".join(row["run_id"] for row in expected["runs"])
        reply = await client.post("/api/v1/assistant/chat", json={"message": question}, headers={"X-Aegis-Project": "paper"})
        comparison = frames(reply)[0]["comparison"]
        assert comparison["state"] == "verified" and {k: comparison[k] for k in expected} == expected
        result["papers"].append([hazard, fingerprint(comparison)])
    # Repeat all ordered pairs at API level. The S3 browser harness subsequently checks
    # rendered results, handoff, real links and return targets using independent sessions.
    for (a, act), (b, other) in permutations(SINGLES, 2):
        question = a + "，并" + b
        response = await client.post("/api/v1/assistant/chat", json={"message": question, "progressive": True})
        rows = frames(response)
        actions = [act, other]
        assert [r["action"] for r in rows] == [v for v in actions if v != "research.query"]
        answer = {r["action"]: project(r) for r in rows}
        if "research.query" in actions:
            project_id = "paper"
            revision = next(p["revision"] for p in profile["projects"] if p["project_id"] == project_id)
            body = {"message": "查询最近 5 项研究任务", "progressive": True, "handoff": {"project_id": project_id, "revision": revision}}
            [follow] = frames(await client.post("/api/v1/assistant/chat", headers={"X-Aegis-Project": project_id}, json=body))
            assert follow["action"] == "research.query" and len(follow["research_runs"]) == 5
            answer[follow["action"]] = follow["research_runs"]
        result["queries"][question] = answer
    return result


def frames(response):
    stream = [json.loads(line[5:]) for line in response.raise_for_status().text.splitlines() if line.startswith("data:")]
    assert not stream[0]["llm_configured"] and stream[-1]["type"] == "done"
    assert not any(e["type"] in {"proposal", "error"} for e in stream)
    return sorted((e for e in stream if e["type"] == "result"), key=lambda r: r.get("step_index", 0))


def project(row):
    # Latency values, heartbeat age and request counters change during a live process.
    # Keep metric availability and inventory, including agent health and capabilities.
    if row["action"] == "metric.report":
        return sorted(row["metrics"])
    if row["action"] == "agent.list":
        agents = row["agents"]
        return {
            "online": agents["online"],
            "items": [
                {k: v for k, v in item.items() if k not in ("idle_seconds", "inflight", "served", "failed")} for item in agents["items"]
            ],
        }
    return {k: v for k, v in row.items() if k not in {"turn_id", "step_id", "seq", "latency_ms", "session_id"}}


def results(folder):
    data = load(folder, "facts")
    pairs = load(folder, "pairs")
    expected = {a + "，并" + b: [act, other] for (a, act), (b, other) in permutations(SINGLES, 2)}
    if len(pairs) != 42 or {p["question"]: p["actions"] for p in pairs} != expected or set(data["queries"]) != set(expected):
        raise ValueError("Missing, duplicated or mismatched ordered pair")
    for row in pairs:
        if set(data["queries"][row["question"]]) != set(row["actions"]):
            raise ValueError("Incomplete business result")
        row.pop("ms")
    revoked = load(folder, "revocation")
    if (
        len(revoked["blocked"]) != 21
        or set(revoked["blocked"]) != DENIALS
        or revoked["new_runs_after_revoke"] != 0
        or set(revoked["available"]) != {"beta_proposal", "duty_proposal", "beta_report", "duty_lineage"}
    ):
        raise ValueError("Revocation regression")
    data.update(pairs=pairs, revocation=revoked)
    for width in (1440, 390):
        drills, studies = (load(folder, kind + "-return-" + str(width)) for kind in ("drill", "study"))
        if len(drills) != 3 or not all(d["returned"] for d in drills) or not drills[0]["wrongVersionBlocked"]:
            raise ValueError("Incomplete duty navigation")
        if len(studies) != 3 or any(len(s["opened"]) != 2 for s in studies):
            raise ValueError("Incomplete research navigation")
        data[str(width)] = [drills, studies]
    return data


def differences(a, b):
    return sorted(key for key in a.keys() | b.keys() if key not in a or key not in b or fingerprint(a[key]) != fingerprint(b[key]))
