"""Calendar and query scope regressions. No machine timezone dependency."""

from datetime import UTC, datetime

import pytest

from aegis.services.assistant.query_scope import query_window, strip_window

NOW = datetime(2026, 12, 29, 0, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "start", "stop"),
    [
        ("今天", "2026-12-28T16:00:00", "2026-12-29T16:00:00"),
        ("昨日", "2026-12-27T16:00:00", "2026-12-28T16:00:00"),
        ("本周", "2026-12-27T16:00:00", "2027-01-03T16:00:00"),
        ("本月", "2026-11-30T16:00:00", "2026-12-31T16:00:00"),
        ("最近 24 小时", "2026-12-28T00:30:00", "2026-12-29T00:30:00"),
        ("过去两天内", "2026-12-27T00:30:00", "2026-12-29T00:30:00"),
        ("2026-11-01 至 2026-11-02", "2026-10-31T16:00:00", "2026-11-02T16:00:00"),
        ("2026年12月1日", "2026-11-30T16:00:00", "2026-12-01T16:00:00"),
    ],
)
def test_local_calendar_window(text: str, start: str, stop: str) -> None:
    query = f"查询{text}波密最近两条研究任务"
    assert query_window(query, now=NOW) == {"since": start + "+00:00", "until": stop + "+00:00"}
    assert strip_window(query) == "查询波密最近两条研究任务"


@pytest.mark.parametrize(
    "text", ["2026-02-29", "近0小时", "上周三", "昨天或今天", "近 7 天和过去 1 小时", "昨天上午", "2026-12-10到2026-12-01"]
)
def test_reject_uncertain_windows(text: str) -> None:
    with pytest.raises(ValueError, match="时间段"):
        query_window(text, now=NOW)
