"""S4.3 safety boundaries. Real archive and database checks live in scripts/assistant_s43.py."""

from datetime import UTC, datetime, timedelta

import pytest

from aegis.config import Settings
from aegis.integrations.rain_evidence import EvidenceMismatch, RainWindow, assemble
from aegis.services.assistant.operational_verification import OperationalPlan, parse_request, rain_decision

SCOPE = "duty:1"
DAY = "降水查证 八宿县 2022-09-01 日累计"
HOUR = "降水查证 定结县 2026-11-19 08:00 小时累计 北京时间"
WARNING = "值班查证 wrn_0123456789abcdef"
SETTINGS = Settings(_env_file=None)


def request(text=DAY):
    result = parse_request(text, None, SETTINGS)
    assert result and not result.clarify
    return result


def period(text=DAY):
    window = request(text).window
    assert window
    return window


def sample(amount=0):
    stamp = datetime(2022, 9, 1, 12, tzinfo=UTC)
    record_id = "PR-540321-01:2022-09-01"
    data = {
        "occurred_at": stamp.isoformat(),
        "aggregation": "24h",
        "timezone": "Asia/Shanghai",
        "unit": "mm",
        "region_code": "540321",
        "record_id": record_id,
        "original_id": record_id,
        "row": 1,
        "file": "station_daily.csv",
        "original": {"station_id": "PR-540321-01", "region_code": "540321", "date": "2022-09-01", "precip_mm": amount},
        "value": amount,
        "quality": "missing" if amount is None else "ok",
    }
    return {"occurred_at": stamp, "record_id": record_id, "record": data}


def job():
    return {
        "version": "a" * 24,
        "result_version": "a" * 24,
        "batch": "b" * 36,
        "operation": "import",
        "steps": [{"id": "quality", "tool": "normalize"}],
    }


def test_timezones_and_window_endpoints():
    day = period()
    assert day.end == datetime(2022, 9, 1, 12, tzinfo=UTC)
    assert day.interval == timedelta(days=1)
    hour = period(HOUR)
    assert hour.interval == timedelta(hours=1)
    assert hour == period(HOUR.replace("08:00", "00:00").replace("北京时间", "UTC"))
    assert hour == period(HOUR.replace("08:00", "00:00Z").replace("北京时间", ""))
    assert period(DAY.replace("09-01", "09-01至2022-10-01")).count == 31
    assert hour.dataset != day.dataset
    assert period(DAY.replace("09-01", "09-01至2022-09-03")).count == 3
    assert parse_request("查询最近两条预警", None, SETTINGS) is None


@pytest.mark.parametrize(
    "bad",
    [
        DAY + "和巴宜区",
        DAY + " 540221",
        DAY.replace("09-01", "02-30"),
        DAY.replace("09-01", "09-01至2022-10-02"),
        DAY.replace("09-01", "09-01至2022-08-31"),
        DAY.replace("日累计", "小时累计"),
        HOUR.replace("08:00", "08:30"),
        HOUR + " UTC",
        HOUR.replace("小时累计", "日累计"),
        HOUR.replace("北京时间", "UTC+9"),
        "查证吉隆2024-01-01日降水",
        "降水查证 2024-01-01 第1行第1列",
        "降水查证 波密县 2022-01-02",
        "值班查证 wrn_abcd",
        WARNING + " 以及 trc_0123456789abcdef",
        WARNING + "，并查询最近 2 条预警",
    ],
)
def test_ambiguous_never_expands_scope(bad):
    q = parse_request(bad, None, SETTINGS)
    assert q and q.clarify and not q.action
    with pytest.raises(ValueError):
        OperationalPlan(q, SCOPE).take(SCOPE)


@pytest.mark.parametrize(("rows", "reason"), [([], "empty"), ([sample(None)], "missing"), ([sample(0)], "zero"), ([sample(0.15)], "rain")])
def test_zero_and_absence(rows, reason):
    w = period()
    facts = assemble(w, job(), rows)
    check = rain_decision(w, {"rain": facts})
    assert check.reason == reason
    assert ("无降水" in check.text) == (reason == "zero")
    assert (check.state == "verified") == (reason in {"zero", "rain"})


def test_window_gaps_and_stale_receipts():
    w = period(DAY.replace("09-01", "09-01至2022-09-02"))
    facts = assemble(w, job(), [sample(0.15)])
    assert facts["state"] == "gap" and facts["value"] is None
    facts["value"] = 0
    with pytest.raises(ValueError):
        rain_decision(w, {"rain": facts})
    with pytest.raises(EvidenceMismatch):
        assemble(w, job(), [sample(), sample()])
    with pytest.raises(EvidenceMismatch):
        assemble(w, {**job(), "version": "b" * 24}, [sample()])


@pytest.mark.parametrize(
    "mutation",
    [
        {"unit": "cm"},
        {"aggregation": "1h"},
        {"timezone": "UTC"},
        {"quality": "missing"},
        {"region_code": "540221"},
        {"value": True},
        {"value": -1},
        {"value": float("nan")},
        {"original_id": "other"},
        {"value": 1.2},
    ],
)
def test_inconsistent_observations_rejected(mutation):
    row = sample()
    row["record"].update(mutation)
    with pytest.raises(EvidenceMismatch):
        assemble(period(), job(), [row])


def test_grid_missing_does_not_use_peak():
    w = RainWindow(dataset="precip-grid", region="540234", row=1, column=1, end=period().end)
    key = "gyirong-grid:2022-09-01"
    row = sample(123)
    row["record_id"] = key
    row["record"].update(
        region_code=w.region,
        record_id=key,
        original_id=key,
        original={"grid": {"lats": [27.95], "lons": [84.95, 85.05]}, "values": [None, 123], "peak": 123, "end": "2022-09-01"},
    )
    assert assemble(w, job(), [row])["state"] == "missing"
    assert assemble(w.model_copy(update={"column": 2}), job(), [row])["value"] == 123


def test_identity_and_scope_pinned_across_steps():
    plan = OperationalPlan(request(WARNING), SCOPE)
    step = plan.take(SCOPE)
    with pytest.raises(ValueError):
        plan.take(SCOPE)
    link = {
        **step.args,
        "event_id": "evt_0123456789ab",
        "trace_id": "trc_0123456789abcdef",
        "source_scope": "drill",
        "task_unit_ids": [],
        "drill_source": {"version": "a" * 24},
    }
    frame = {**link, "scope": "drill", "action": "warning.explain", "lineage": {"links": [link], "batches": []}}
    assert plan.resolve(SCOPE, frame).choice == "chain"
    with pytest.raises(ValueError):
        plan.take("duty:2")
    assert plan.take(SCOPE).args == {"event_id": link["event_id"], "trace_id": link["trace_id"]}
    link["drill_source"]["version"] = "b" * 24
    assert plan.resolve(SCOPE, {**frame, "action": "chain.explain"}).reason == "mismatch"
    with pytest.raises(ValueError):
        plan.take(SCOPE)


def test_multiple_replays_never_choose_arbitrary_trace():
    q = request(DAY + "，哪个智能体用过？")
    plan = OperationalPlan(q, SCOPE)
    plan.take(SCOPE)
    result = plan.resolve(SCOPE, {"action": "station.list", "rain": assemble(period(), job(), [sample()]), "rain_refs": [{}, {}]})
    assert result.reason == "no_replay" and result.state == "partial"
    with pytest.raises(ValueError):
        plan.take(SCOPE)
