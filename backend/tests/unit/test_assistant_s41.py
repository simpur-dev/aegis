"""Failure cases for S4.1 equivalence. No application databases or models."""

from __future__ import annotations

import json
from itertools import permutations
from pathlib import Path

import pytest
from scripts import assistant_s41 as controller
from scripts import assistant_s41_checks as checks


def test_pin_does_not_allow_editing_manifest_and_inputs_together(tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "snapshot_files", lambda p: {"db": controller.digest(p / "db")})
    (tmp_path / "db").write_bytes(b"first")
    doc = {"reference": "fixed", "image": "pg", "artifacts": controller.snapshot_files(tmp_path)}
    file = tmp_path / "seed.json"
    controller.save(file, doc)
    pin = controller.digest(file)
    controller.verify_seed(tmp_path, pin, "pg", "fixed")
    with pytest.raises(ValueError):
        controller.verify_seed(tmp_path, pin, "other-image", "fixed")
    (tmp_path / "db").write_bytes(b"edited")
    with pytest.raises(ValueError):
        controller.verify_seed(tmp_path, pin, "pg", "fixed")
    doc["artifacts"] = controller.snapshot_files(tmp_path)
    file.write_text(json.dumps(doc), encoding="utf8")
    with pytest.raises(ValueError):
        controller.verify_seed(tmp_path, pin, "pg", "fixed")
    with pytest.raises(FileExistsError):
        controller.save(file, doc)


def test_worker_paths_must_be_private():
    with pytest.raises(ValueError):
        controller.private(controller.ROOT / "data")
    with pytest.raises(ValueError):
        controller.private(controller.ROOT / ".tmp-verify" / ".." / "reports")


def test_semantic_comparison_excludes_timing_but_keeps_zero_missing_and_business_ids():
    result = {"action": "station.list", "step_index": 1, "items": [{"value": 0, "station_id": "ab"}]}
    a = checks.project({**result, "seq": 1, "turn_id": "a", "latency_ms": 10})
    assert a == checks.project({**result, "seq": 2, "turn_id": "b", "latency_ms": 500})
    for reading in [{"value": None, "station_id": "ab"}, {"value": 0, "station_id": "cd"}]:
        b = checks.project({**result, "items": [reading]})
        assert checks.differences({"facts": a}, {"facts": b}) == ["facts"]


def test_capacity_and_health_are_not_ignored():
    def project(**attrs):
        return checks.project({"action": "agent.list", "agents": {"online": 1, "items": [{"agent_id": "x", "healthy": True, **attrs}]}})

    assert project(served=10, inflight=2, idle_seconds=1) == project(served=2, inflight=0)
    assert project(healthy=False) != project()
    assert project(max_concurrency=3) != project(max_concurrency=4)


@pytest.fixture
def run(tmp_path: Path):
    pairs = [{"question": a + "，并" + b, "actions": [x, y], "ms": 17} for (a, x), (b, y) in permutations(checks.SINGLES, 2)]
    controller.save(tmp_path / "facts.json", {"queries": {p["question"]: dict.fromkeys(p["actions"], True) for p in pairs}})
    controller.save(tmp_path / "pairs.json", pairs)
    controller.save(
        tmp_path / "revocation.json",
        {
            "blocked": sorted(checks.DENIALS),
            "new_runs_after_revoke": 0,
            "available": ["beta_proposal", "duty_proposal", "beta_report", "duty_lineage"],
        },
    )
    for w in (1440, 390):
        controller.save(tmp_path / f"drill-return-{w}.json", [{"returned": True, "wrongVersionBlocked": True}] * 3)
        controller.save(tmp_path / f"study-return-{w}.json", [{"opened": [1, 2]}] * 3)
    return tmp_path


@pytest.mark.parametrize("fault", ["duplicate", "missing_step", "repeated_denial", "new_run", "bad_link", "missing_paper"])
def test_duplicate_or_missing_evidence_never_counts_as_equivalence(run, fault):
    assert len(checks.results(run)["pairs"]) == 42
    file = {
        "duplicate": "pairs",
        "missing_step": "facts",
        "new_run": "revocation",
        "repeated_denial": "revocation",
        "bad_link": "drill-return-390",
        "missing_paper": "study-return-1440",
    }[fault]
    data = checks.load(run, file)
    if fault == "duplicate":
        data[0] = data[1]
    elif fault == "missing_step":
        next(iter(data["queries"].values())).popitem()
    elif fault == "repeated_denial":
        data["blocked"][0] = data["blocked"][1]
    elif fault == "new_run":
        data["new_runs_after_revoke"] = 1
    elif fault == "bad_link":
        data[0]["wrongVersionBlocked"] = False
    else:
        data[1]["opened"].pop()
    (run / (file + ".json")).write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError):
        checks.results(run)


def test_read_only_snapshot_reopens_after_lease_cleanup(tmp_path, monkeypatch):
    import gzip
    import sqlite3
    from contextlib import closing

    from scripts.assistant_s41_runtime import research_copy

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    seed = tmp_path / "runs.sqlite.gz"
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE run_leases (owner TEXT)")
        db.execute("INSERT INTO run_leases VALUES('prior-owner')")
        db.commit()
        seed.write_bytes(gzip.compress(db.serialize()))
    before = controller.digest(seed)
    for _ in range(2):
        with research_copy(seed, restore=True) as copy:
            assert copy._conn.execute("SELECT owner FROM run_leases").fetchone()[0] == "prior-owner"
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                copy._conn.execute("DELETE FROM run_leases")
        assert controller.digest(seed) == before
