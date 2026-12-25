"""研究意图 → 取数/比对 的落点测试。

覆盖两件事：
1. `build_historical_evidence` 在给定研究意图时，优先引用"触发因素相同"的先例，
   且 `case_comparison` 焦点会多取案例（决定"比多少"）。
2. `probe_current_environment` 按意图时间窗聚合小时降水（决定"看多长"）。
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta

from aegis.agents.hazards.data_agent.tools.environment_probe import (
    _probe_precip_hourly,
    probe_current_environment,
)
from aegis.agents.hazards.data_agent.tools.historical_evidence import build_historical_evidence
from aegis.agents.hazards.research_intent import analyze_research_intent


def _event(event_id: str, trigger: str, size: str, year: int, region: str = "波密") -> dict:
    return {
        "event_id": event_id,
        "time": f"{year}-07-01T00:00:00",
        "region": region,
        "trigger": trigger,
        "size": size,
        "fatality_count": 0,
        "source_name": "NASA GLC",
        "source_link": "https://example.org",
    }


class TestResearchIntent:
    def test_extracts_focus_triggers_window_and_region(self) -> None:
        intent = analyze_research_intent(
            "对比波密近 3 天的历史降雨型泥石流案例，判断当前风险",
            hazard_type="debris_flow",
        )
        assert intent["focus"] == "case_comparison"
        assert "rainfall" in intent["triggers"]
        assert intent["time_window_days"] == 3
        assert intent["region"] == "波密"

    def test_case_comparison_adds_terrain_needs(self) -> None:
        intent = analyze_research_intent("对比类似案例", hazard_type="debris_flow")
        assert "catchment_area_km2" in intent["data_needs"]

    def test_non_case_focus_does_not_add_terrain_needs(self) -> None:
        intent = analyze_research_intent("判断当前风险", hazard_type="debris_flow")
        assert "catchment_area_km2" not in intent["data_needs"]


class TestHistoricalEvidenceAlignment:
    def test_trigger_matched_case_is_referenced_first(self) -> None:
        events = [
            _event("big-quake", "earthquake", "huge", 2015),
            _event("small-rain", "downpour", "small", 2010),
        ]
        evidence = build_historical_evidence(events, triggers=["rainfall"])
        assert next(c["event_id"] for c in evidence["reference_cases"]) == "small-rain"
        assert evidence["analog_case_ids"] == ["small-rain"]
        assert evidence["trigger_matched_reference_cases"] == 1

    def test_without_triggers_severity_ordering_is_kept(self) -> None:
        events = [
            _event("small-rain", "downpour", "small", 2010),
            _event("big-quake", "earthquake", "huge", 2015),
        ]
        evidence = build_historical_evidence(events)
        assert next(c["event_id"] for c in evidence["reference_cases"]) == "big-quake"
        assert evidence["analog_case_ids"] == []

    def test_case_comparison_raises_reference_limit(self) -> None:
        events = [_event(f"e{i}", "downpour", "small", 2000 + i) for i in range(12)]
        default = build_historical_evidence(events)
        focused = build_historical_evidence(events, focus="case_comparison")
        assert default["reference_case_limit"] == 8
        assert len(default["reference_cases"]) == 8
        assert focused["reference_case_limit"] == 10
        assert len(focused["reference_cases"]) == 10

    def test_time_window_is_noted_not_used_as_filter(self) -> None:
        events = [_event("e1", "downpour", "small", 2010)]
        evidence = build_historical_evidence(events, time_window_days=3)
        assert evidence["case_count"] == 1
        assert any("未用于过滤历史目录" in note for note in evidence["evidence_notes"])


class TestEnvironmentWindow:
    def _write_csv(self, path, rows: list[tuple[datetime, float]]) -> None:
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["datetime_utc", "region_code", "station_id", "precip_mm_h"])
            for moment, value in rows:
                writer.writerow([moment.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "540121", "PR-540121-01", value])

    def test_window_uses_max_within_window(self, tmp_path, monkeypatch) -> None:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        path = tmp_path / "hourly.csv"
        self._write_csv(path, [(now - timedelta(hours=1), 3.0), (now - timedelta(hours=3), 25.0)])
        monkeypatch.setenv("AEGIS_PRECIP_HOURLY_FILE", str(path))

        latest_only = _probe_precip_hourly("林芝", window_hours=1)
        assert latest_only["available"] is True
        assert latest_only["value"] == 3.0
        assert latest_only["samples"] == 1

        six_hours = _probe_precip_hourly("林芝", window_hours=6)
        assert six_hours["available"] is True
        assert six_hours["value"] == 25.0
        assert six_hours["samples"] == 2
        assert six_hours["window_hours"] == 6

    def test_probe_exposes_window_hours(self, tmp_path, monkeypatch) -> None:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        path = tmp_path / "hourly.csv"
        self._write_csv(path, [(now - timedelta(hours=1), 3.0)])
        monkeypatch.setenv("AEGIS_PRECIP_HOURLY_FILE", str(path))

        result = probe_current_environment("林芝", window_hours=72)
        assert result["window_hours"] == 72
        assert result["factors"].get("rainfall_mm_h") == 3.0
