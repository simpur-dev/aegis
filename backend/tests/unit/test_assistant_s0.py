"""Offline checks for the assistant baseline. No service, credentials or snapshot required."""

import hashlib

import httpx
import pytest
from scripts import assistant_s0 as s0


@pytest.fixture
def report():
    return {
        "checks": {"warning_ids": True, "spaces": True, "versions": True},
        "routing": {"submitted": 52, "terminals": {"complete": 52}, "singles": 7, "pairs": 0, "pairs_one_result": 42},
        "database": {"warning_sources": {"field": 10}},
        "research": {"candidates": 10},
        "catalog": {
            "jobs": [{"matched": True, "status": "succeeded"}],
            "assets": [
                {
                    "dataset": "precip-daily",
                    "active": "v1",
                    "active_rows": 10,
                    "records_match": True,
                    "version_matches": True,
                    "files": 1,
                    "matched": 1,
                    "missing": 0,
                    "mismatched": 0,
                }
            ],
        },
    }


def test_counts_cannot_promote_or_hide_pair_defect(report):
    assert s0.assess(report) == 0
    assert report["assessment"]["status"] == "manual_review"
    assert not report["assessment"]["automatic_promotion"]
    assert report["routing"]["pairs"] == 0


def test_dataset_scope_skips_only_field_positive_cases(report):
    report["database"]["warning_sources"] = {"drill": 20, "unverified": 6}
    assert s0.assess(report) == 0
    verdict = report["assessment"]
    assert verdict["candidates"]["field_warnings"] == 0
    assert verdict["skipped_count"] == 1 and set(verdict["skipped"]) == {"field_warnings"}
    assert verdict["required_samples"] == {"data_records": 10, "research_runs": 10}
    assert not verdict["shortfalls"] and verdict["status"] == "manual_review"
    assert s0.assess(report, require_field=True) == 2
    assert report["assessment"]["skipped"] == {}
    assert report["assessment"]["shortfalls"] == {"field_warnings": 10}
    report["checks"]["warning_ids"] = False
    assert s0.assess(report) == 1
    assert "warning_ids" in report["assessment"]["technical_errors"]


@pytest.mark.parametrize(("verified", "active", "expected"), [(True, None, 0), (False, None, 2), (True, "active", 2)])
def test_only_absent_optional_imerg_with_verified_points_can_fall_back(report, monkeypatch, verified, active, expected):
    monkeypatch.setattr(s0, "verify_era5", lambda root: {"verified": verified})
    assets = report["catalog"]["assets"]
    assets.append({**assets[0], "dataset": "gyirong-era5", "active": None})
    assets.append({**assets[0], "dataset": "gyirong-imerg", "active": active, "matched": 0, "missing": 1})
    assert s0.assess(report) == expected
    assert report["assessment"]["missing_file_datasets"] == ["gyirong-imerg"]
    assert bool(report["assessment"]["required_missing_file_datasets"]) == (expected != 0)
    assets[-1].update(missing=0, mismatched=1)
    assert s0.assess(report) == 1


def test_nonfield_sources_no_research_and_missing_artifact_are_gaps(report):
    report["database"]["warning_sources"] = {"drill": 20, "replay": 7, "unverified": 6}
    report["research"] = {"returned": 15, "reports": 15}
    report["catalog"]["assets"].append({"dataset": "gyirong-imerg", "active": None, "matched": 0, "missing": 1, "mismatched": 0})
    report["catalog"]["jobs"].append({"matched": True, "status": "failed"})
    assert s0.assess(report) == 2
    assert report["assessment"]["shortfalls"] == {"research_runs": 10}
    assert report["assessment"]["missing_file_datasets"] == ["gyirong-imerg"]
    assert report["assessment"]["job_statuses"]["failed"] == 1
    assert not report["assessment"]["technical_errors"]
    assert report["checks"]["present_file_integrity"]


def test_empty_ledger_never_passes(report):
    report["catalog"] = {"assets": [], "jobs": []}
    report["database"]["warning_sources"] = None
    report["research"] = {"returned": 0}
    assert s0.assess(report) == 2
    assert set(report["assessment"]["shortfalls"]) == {"data_records", "research_runs"}
    assert report["checks"]["jobs"] is None
    assert report["checks"]["records"] is None


def test_checksum_or_transport_error_is_distinct_from_shortage(report):
    report["catalog"]["assets"][0].update(matched=0, mismatched=1)
    report["routing"]["terminals"] = {"complete": 51, "timeout": 1}
    assert s0.assess(report) == 1
    assert set(report["assessment"]["technical_errors"]) == {"incomplete_streams", "present_file_integrity"}
    assert report["assessment"]["shortfalls"] == {"data_records": 10}


def test_files_distinguish_absence_hash_and_path_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(s0, "ROOT", tmp_path.resolve())
    (tmp_path / "sample").write_bytes(b"abc")
    ok = {"path": "sample", "present": True, "bytes": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}
    assert s0.inspect_file(ok) == "matched"
    assert s0.inspect_file({**ok, "bytes": 2}) == "mismatched"
    assert s0.inspect_file({**ok, "sha256": "0" * 64}) == "mismatched"
    assert s0.inspect_file({"path": "not-present", "present": False}) == "missing"
    assert s0.inspect_file({"path": "../outside", "present": False}) == "mismatched"


def test_research_needs_details_and_agent_activity():
    runs = [{"run_id": f"run_{n:016x}", "status": "completed"} for n in range(7)]
    runs[-1]["status"] = "partial"
    details = {
        row["run_id"]: dict(**row, agents=[{}], events=[{}], report_available=True, region="波密县", hazard_type="landslide")
        for row in runs
    }
    details[runs[1]["run_id"]]["events"] = []
    details[runs[1]["run_id"]]["region"] = "卡若区"
    details[runs[2]["run_id"]]["report_available"] = False
    details[runs[2]["run_id"]]["region"] = "丁青县"
    details[runs[3]["run_id"]]["region"] = " 波密县 "
    details[runs[4]["run_id"]]["hazard_type"] = "debris_flow"
    details[runs[5]["run_id"]]["region"] = None
    details[runs[6]["run_id"]]["region"] = "吉隆县"

    def handle(request: httpx.Request):
        tail = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"runs": runs} if tail == "runs" else details[tail])

    with httpx.Client(base_url="http://test.invalid", transport=httpx.MockTransport(handle)) as client:
        result = s0.research_checks(client)
    assert result == {"returned": 7, "statuses": {"completed": 6, "partial": 1}, "reports": 6, "candidates": 2}
