"""Offline studies must preserve scope, source identity, dates, zeros and missing values."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from aegis.agents.hazards import offline_assets as assets
from aegis.agents.hazards.feedback_agent.study_audit import audit_study
from aegis.agents.hazards.manager_agent.nodes.task_analyze_node import task_analyze_node
from aegis.agents.hazards.research_agent.studies import analyze
from aegis.agents.hazards.study_kind import classify_study
from aegis.services.assistant.actions.research import research_args


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("查询波密县泥石流历史事件", "history"),
        ("区域坡度", "terrain"),
        ("历史事件复原", "reconstruction"),
        ("正负样本比较", "susceptibility"),
        ("实时风险研判", "live"),
        ("请求模拟推演", "standard"),
    ],
)
def test_goal(query, expected):
    assert classify_study(query) == expected
    assert classify_study(query, "history") == "history"


def test_mock_cannot_return_successful_offline_study():
    from types import SimpleNamespace

    from aegis.agents.mock import MockAgent

    request = SimpleNamespace(payload={"hazard_type": "debris_flow", "study_kind": "history", "region": "波密县"})
    result = MockAgent._hazard_workflow(None, request)
    assert result["task_status"] == "failed" and not result["agent_status"]
    assert result["final_report"]["study"]["status"] == "unavailable"
    assert "AEGIS_AGENT_RUNTIME=real" in result["error_message"]


def test_explicit_scope_conflict():
    result = task_analyze_node({"hazard_type": "debris_flow", "task_type": "data_only", "study_kind": "terrain"})
    assert result["error_message"] and "完整分析" in result["error_message"]
    assert not result["research_intent"].get("study_kind")


def test_assistant_keeps_location_separate():
    args, error = research_args("research.start", "发起波密县泥石流易发性研究")
    assert not error and args["region"] == "波密县" and classify_study(args["user_request"]) == "susceptibility"
    args, error = research_args("research.query", "查询波密最近的泥石流地形研究任务")
    assert not error and args["region"] == "波密" and args["study_kind"] == "terrain"
    assert research_args("research.query", "查询波密泥石流地形与易发性研究任务")[1]


def test_replay_request_keeps_date_out_of_region():
    text = "发起吉隆县2026年8月26日泥石流事件复原研究"
    args, error = research_args("research.start", text)
    assert not error and args["region"] == "吉隆县"
    assert assets.requested_day(args) == "2026-08-26"
    assert research_args("research.start", text.replace("26日", "32日"))[1]


def test_exact_day_and_cells():
    day = "2024-09-28"
    assert assets.requested_day({"user_request": "复盘2024年9月28日"}) == day
    assert assets.requested_day({"analysis_time": "2024-02-31"}) == "invalid"
    assert not assets.event_day({"time": day, "date_min_raw": "2024", "date_max_raw": "2024"})
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE summaries(name,payload);
        CREATE TABLE assets(path,sha256);
        INSERT INTO assets VALUES ('2024.json','hash');
        CREATE TABLE rain(day,point,mm);
        INSERT INTO rain VALUES ('2024-09-28','0',0),('2024-09-28','1',NULL);
        """)
        meta = {"path": "2024.json", "source": "CHM_PRE", "grid": {"lats": [28], "lons": [85, 85.1], "step_lat": 0.1, "step_lon": 0.1}}
        db.execute("INSERT INTO summaries VALUES (?,?)", ("2024", json.dumps(meta)))
        event = {"time": day, "latitude": 28, "longitude": 85, "event_id": "hit"}
        events = [
            event,
            {**event, "longitude": 85.1, "event_id": "missing"},
            {**event, "longitude": 95},
            {**event, "time": "2024-09-29"},
            {**event, "date_min_raw": "2024", "date_max_raw": "2025"},
        ]
        readings = assets._rain(db, {}, day, events)["readings"]
        assert [(r["event_id"], r["mm"]) for r in readings] == [("hit", 0), ("missing", None)]


def evidence():
    return {
        "region": "波密县",
        "hazard_type": "debris_flow",
        "processed_data": {
            "region_filter": {"mode": "spatial", "study_area": {"resolved": True, "radius_km": 50}},
            "data_source": "historical_catalog",
            "is_mock": False,
            "events": [{"event_id": "x", "time": "2014-07-01"}],
        },
        "environment": {"offline": {"version": "v1", "files": [{"file": "one.csv", "sha256": "a" * 64}]}},
    }


def test_audit_detects_changed_source_or_timestamp():
    data = evidence()
    study = analyze("history", "debris_flow", "波密县", data)
    assert audit_study(data, study, "debris_flow", "event")["status"] == "no_issues"
    for name, field, value in [("sources", "sha256", "b" * 64), ("timeline", "time", "2021-01-01"), ("timeline", "event_id", "y")]:
        wrong = deepcopy(study)
        wrong[name][0][field] = value
        assert audit_study(data, wrong, "debris_flow", "event")["status"] == "needs_review"


def test_missing_index_and_unlocated_or_mock_do_not_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "INDEX", tmp_path / "missing.sqlite")
    env = assets.local_environment({}, {"study_kind": "history"}, "debris_flow", "波密县")
    assert env["offline"]["issues"] and not assets.INDEX.exists()
    for key, value in [("is_mock", True), ("region_filter", {"mode": "text"})]:
        data = evidence()
        data["processed_data"][key] = value
        study = analyze("history", "debris_flow", "波密县", data)
        assert study["status"] == "unavailable" and not study["timeline"]
