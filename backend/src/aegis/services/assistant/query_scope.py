"""只读台账查询的地名与时间范围。使用平台站点编码，北京时间自然日，左闭右开。"""

from __future__ import annotations

import csv
import re
from datetime import UTC, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from aegis.config import Settings
from aegis.services.interpret.text_guard import number_tokens

_BEIJING = timezone(timedelta(hours=8))
_DAY = re.compile(r"今天|今日|昨天|昨日|前天|本周|上周|本月|上月|[0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?")
_INTERVAL = re.compile(r"(?:最近|过去|近|前)\s*(\d+|[零一二两三四五六七八九十百]+)\s*(?:个)?(小时|分钟|天|日|周)(?:以内|内)?")
_UNSUPPORTED = re.compile(
    r"上个月|这个月|今晚|上午|下午|昨晚|[0-9]时|[0-9]点|[0-9]:[0-9]|[0-9]月|[0-9]年|[0-9]{4}-[0-9]|"
    r"(?:近|过去|前|这).{0,5}(?:月|年|天|小时|分钟|星期)|小时|分钟|\d+天|一周内|上星期|本星期|"
    r"\d+月|\d+日|上半年|下半年|去年|今年|上季度|本季度|明天|明日"
)
_TIME_HINT = "请指定一个时间段，例如「近 24 小时」「昨天」或「2026-12-01 至 2026-12-03」。"


def strip_window(text: str) -> str:
    """在解析地名和条数前移除已核对的时间范围。"""
    days = list(_DAY.finditer(text))
    if days:
        return text[: days[0].start()] + text[days[-1].end() :]
    return _INTERVAL.sub("", text)


def query_window(text: str, *, now: datetime | None = None) -> dict[str, str]:
    """不把日期当条数，不将无法解析的时间范围静默扩为全时段。"""
    end = (now or datetime.now(UTC)).astimezone(_BEIJING)
    today = end.replace(hour=0, minute=0, second=0, microsecond=0)
    days = list(_DAY.finditer(text))
    periods = list(_INTERVAL.finditer(text))
    rest = _DAY.sub("", _INTERVAL.sub("", text))
    if len(periods) > 1 or len(days) > 2 or (periods and days) or _UNSUPPORTED.search(rest):
        raise ValueError(_TIME_HINT)
    if periods:
        value, unit = periods[0].groups()
        minutes = int(next(iter(number_tokens(value)))) * {"分钟": 1, "小时": 60, "天": 1440, "日": 1440, "周": 10080}[unit]
        if not 0 < minutes <= 10 * 366 * 1440:
            raise ValueError(_TIME_HINT)
        start = end - timedelta(minutes=minutes)
    elif days:
        if re.search(r"(?:上周|本周)[一二三四五六日天]|(?:今天|昨天|昨日|今日|前天|日|\d)\s*(?:之前|之后|以前|以后|以来)", text):
            raise ValueError(_TIME_HINT)
        if len(days) == 2 and text[days[0].end() : days[1].start()].strip() not in {"至", "到", "~", "～", "—", "-"}:
            raise ValueError(_TIME_HINT)

        def day_span(value: str) -> tuple[datetime, datetime]:
            if value in {"本周", "上周"}:
                start = today - timedelta(days=today.weekday() + (7 if value == "上周" else 0))
                return start, start + timedelta(days=7)
            if value in {"本月", "上月"}:
                start = today.replace(day=1)
                if value == "上月":
                    start = (start - timedelta(days=1)).replace(day=1)
                return start, (start + timedelta(days=32)).replace(day=1)
            if value[0].isdigit():
                try:
                    year, month, day = map(int, re.findall(r"\d+", value))
                    start = datetime(year, month, day, tzinfo=_BEIJING)
                except ValueError:
                    raise ValueError(_TIME_HINT) from None
            else:
                start = today - timedelta(days={"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}[value])
            return start, start + timedelta(days=1)

        try:
            start, end = day_span(days[0].group())[0], day_span(days[-1].group())[1]
        except OverflowError:
            raise ValueError(_TIME_HINT) from None
        if start >= end:
            raise ValueError(_TIME_HINT)
    else:
        return {}
    try:
        return {"since": start.astimezone(UTC).isoformat(), "until": end.astimezone(UTC).isoformat()}
    except OverflowError:
        raise ValueError(_TIME_HINT) from None


@lru_cache(maxsize=4)
def _station_names(path: Path, mtime: int) -> tuple[tuple[str, str], ...]:
    suffix = "县域降水代理点"
    pairs = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            name = (row.get("name_zh") or "").strip()
            code = (row.get("region_code") or "").strip()
            if name.endswith(suffix) and re.fullmatch(r"[0-9]{6}", code):
                place = name.removesuffix(suffix).strip()
                if len(place) >= 2:
                    pairs.append((place, code))
    return tuple(pairs)


def ledger_label(code: str, settings: Settings) -> str:
    from aegis.services.map_weather import _hourly_paths

    path, _ = _hourly_paths(settings)
    try:
        places = {place for place, region in _station_names(path, path.stat().st_mtime_ns) if region == code}
    except (OSError, csv.Error, UnicodeError):
        return code
    return places.pop() if len(places) == 1 else code


def ledger_region(text: str, explicit: str | None, default: str | None, settings: Settings | None) -> str | None:
    """编码与地名都严格按本地台账解释，不能将外部地理区划编码套入平台。"""
    from aegis.config import get_settings
    from aegis.services.map_weather import _hourly_paths

    path, _ = _hourly_paths(settings or get_settings())
    try:
        names = _station_names(path, path.stat().st_mtime_ns)
    except (OSError, csv.Error, UnicodeError):
        names = ()
    codes = {code for name, code in names if name in text or (len(name) > 2 and name[-1] in "县区市" and name[:-1] in text)}
    if explicit:
        codes.add(explicit)
    if len(codes) > 1:
        raise ValueError("区划不唯一。请将不同地区分开查询。")
    if not codes and _has_place(text):
        raise ValueError("站点台账无法确认这个地名，请提供平台的 6 位区划码。")
    return next(iter(codes), default)


@lru_cache(maxsize=1)
def _known_places() -> frozenset[str]:
    from aegis.agents.hazards.data_agent.tools.live_precipitation import PrecipError, load_points

    try:
        return frozenset(
            name for row in load_points() for name in [row["name"], *row.get("aliases", []), row.get("prefecture", "")] if len(name) >= 2
        )
    except (OSError, PrecipError, KeyError, TypeError):
        return frozenset()


def _has_place(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]{2,}(?:县|市|自治州)", text)) or any(place in text for place in _known_places())
