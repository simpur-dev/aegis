"""USGS 附表 1 原始场次、日历范围与未核验时刻的回归。"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aegis.agents.hazards import usgs_postfire as up
from aegis.agents.hazards.xlsx_reader import read_sheet


def _row(**fields):
    return {
        "Fire_SegID": "seg",
        "Response": "0",
        "UTM_Zone": "11",
        "UTM_X": "368133.5",
        "UTM_Y": "3823232",
        "StormDate": "41104",
        "StormStart": "41104.25",
        "StormEnd": "41104.5",
        **fields,
    }


def _build(monkeypatch, rows, **kwargs):
    monkeypatch.setattr("aegis.agents.hazards.xlsx_reader.read_sheet", lambda path, sheet: rows)
    return up.build_usgs_postfire_same_frame("in-memory.xlsx", **kwargs)


def test_multiple_storms_are_distinct_and_stable(monkeypatch):
    first = _row()
    second = _row(StormStart="41104.6", StormEnd="41104.7", Response="1")
    frame = _build(monkeypatch, [first, second, first])
    assert len(frame["negatives"]) == len(frame["positives"]) == 1
    assert len(frame["cross_file_conflicts"]) == 1
    assert "重复" in frame["cross_file_conflicts"][0]["reason"]
    pos, neg = frame["positives"][0], frame["negatives"][0]
    assert pos["sample_id"] != neg["sample_id"]
    assert pos["observation_record_ref"] != neg["observation_record_ref"]
    assert pos["evidence_class"] == "confirmed_event"
    assert neg["evidence_class"] == "confirmed_non_event"
    assert neg["time_start"] == "2012-07-14T06:00:00+00:00"
    assert neg["time_end"] == "2012-07-14T12:00:00+00:00"
    assert _build(monkeypatch, [second, first], max_rows=1)["positives"] == [pos]
    assert _build(monkeypatch, [first, second], max_rows=1)["negatives"] == [neg]


def test_conflicting_labels_for_identical_storm_are_quarantined(monkeypatch):
    frame = _build(monkeypatch, [_row(), _row(Response="1")])
    assert not frame["positives"] and not frame["negatives"]
    assert frame["cross_file_conflicts"][0]["count"] == 2


def test_cross_day_storm_uses_recorded_gmt_interval(monkeypatch):
    row = _row(StormDate="9/10-9/12/2002", StormStart="37509.631944444445", StormEnd="37511.538194444445")
    sample = _build(monkeypatch, [row])["negatives"][0]
    assert sample["time"] == "2002-09-10"
    assert sample["time_start"] == "2002-09-10T15:10:00+00:00"
    assert sample["time_end"] == "2002-09-12T12:55:00+00:00"
    assert sample["quality"]["storm_window_status"] == "verified"
    assert sample["quality"]["storm_window_timezone"] == "GMT"
    assert sample["source_storm"]["StormDate"] == "9/10-9/12/2002"


def test_summary_preserves_window_quality_and_unverified_licence(monkeypatch):
    from aegis.agents.hazards.same_frame import same_frame_dataset

    frame = _build(monkeypatch, [_row(Response="1"), _row(Fire_SegID="other", StormStart="", StormEnd="")])
    summary = same_frame_dataset(frame)["summary"]
    assert summary["storm_window_counts"] == {"verified": 1, "missing": 1}
    assert summary["formal_use"]["formal_use_allowed"] is False


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        ("NaN", "NaN", "missing"),
        ("bad", "41104.5", "invalid_clock"),
        ("41104.5", "inf", "invalid_clock"),
        ("41104.5", "41104.5", "non_positive_interval"),
        ("41104.6", "41104.3", "non_positive_interval"),
        ("39642.3", "39642.5", "date_not_verified"),
    ],
)
def test_unverified_clock_only_uses_date_bounds(monkeypatch, start, end, reason):
    frame = _build(monkeypatch, [_row(StormDate="2012-07-14", StormStart=start, StormEnd=end)])
    sample = frame["negatives"][0]
    assert sample["sample_id"] == "usgs-postfire:seg:2012-07-14"
    assert sample["observation_record_ref"] == "ofr20161106:seg:2012-07-14"
    assert sample["time_start"] == "2012-07-14" and sample["time_end"] == "2012-07-15"
    assert sample["quality"]["storm_window_precision"] == "date_only"
    assert sample["source_storm"]["StormStart"] == start
    assert frame["storm_window_counts"] == {reason: 1}


def test_invalid_dates_do_not_claim_a_valid_key(monkeypatch):
    rows = [_row(StormDate=raw) for raw in ("", "0", "60", "NaN", "inf", "2/31/2002", "9/12-9/10/2002", "1e20")]
    frame = _build(monkeypatch, [*rows, _row(UTM_X="NaN"), _row(StormDate="7/14/2012")])
    assert len(frame["cross_file_conflicts"]) == len(rows) + 1
    assert frame["negatives"][0]["sample_id"] == "usgs-postfire:seg:2012-07-14"
    assert up.excel_serial_to_date(41104.9).isoformat() == "2012-07-14"


def test_usgs_appendix_one_matches_every_local_source_record():
    path = Path(__file__).resolve().parents[4] / "data/validation/sources/usgs_ofr20161106_appx1.xlsx"
    if not path.is_file():
        pytest.skip("本机未安装 USGS OFR 2016-1106 附表 1")
    rows = read_sheet(path, up.USGS_POSTFIRE_SHEET)
    frame = up.build_usgs_postfire_same_frame(path)
    assert not frame["rejected_negatives"] and not frame["cross_file_conflicts"]
    assert len(frame["positives"]) == 334 and len(frame["negatives"]) == 1216
    assert frame["storm_window_counts"] == {"verified": 742, "missing": 160, "non_positive_interval": 2, "date_not_verified": 646}
    samples = frame["positives"] + frame["negatives"]
    assert len({s["sample_id"] for s in samples}) == len({s["observation_record_ref"] for s in samples}) == len(rows) == 1550

    def event_key(row):
        return tuple(row[key] for key in ("Fire_SegID", "StormDate", "StormStart", "StormEnd"))

    indexed = {event_key(s["source_storm"]): s for s in samples}
    days = Counter((r["Fire_SegID"], r["StormDate"]) for r in rows)
    assert len(indexed) == len({event_key(r) for r in rows}) == 1550
    assert sum(n > 1 for n in days.values()) == 7
    origin = datetime(1899, 12, 30, tzinfo=UTC)
    for row in rows:
        sample = indexed[event_key(row)]
        assert sample["label"] == ("event" if row["Response"] == "1" else "non_event")
        assert sample["covariates"]["storm_accum_mm"] == row["StormAccum_mm"]
        if row["StormDate"] == "9/10-9/12/2002":
            assert sample["quality"]["storm_window_status"] == "verified"
            assert sample["time"] == "2002-09-10"
        else:
            day = (origin + timedelta(days=int(row["StormDate"]))).date().isoformat()
            assert sample["time"] == day
            if days[row["Fire_SegID"], row["StormDate"]] == 1:
                assert sample["sample_id"] == f"usgs-postfire:{row['Fire_SegID']}:{day}"
        if sample["quality"]["storm_window_status"] == "verified":
            for column, field in (("StormStart", "time_start"), ("StormEnd", "time_end")):
                expected = origin + timedelta(minutes=round(float(row[column]) * 1440))
                assert datetime.fromisoformat(sample[field]) == expected
