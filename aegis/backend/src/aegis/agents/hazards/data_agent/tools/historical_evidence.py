"""历史案例证据聚合（定性研判的证据底座）。

把 Data Agent 检索到的**真实历史事件**聚合成可引用、可核验的证据摘要：

    {case_count, time_span, trigger_profile, severity_profile,
     matched_triggers, recent_cases, reference_cases, evidence_notes}

【红线】
1. 只做**描述性统计**（计数、极值、分布、占比），不做推断、不补缺失值：
   字段为 None 就跳过该项，并在 `evidence_notes` 里说明"该字段缺失 N 条"。
2. 它产出的是"历史发生过什么"，**不是**"当前风险是多少"——风险等级由
   Risk 的定性路径结合当前环境另行判断，这里不越界给定级。
3. `reference_cases` 只带可追溯的标识 + 原始字段，供报告引用与人工复核。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

#: 目录里的严重度分级（NASA GLC 口径）→ 序数，便于比较；未知不计入。
_SIZE_ORDINAL = {"small": 1, "medium": 2, "large": 3, "very_large": 4, "huge": 5}

#: 触发来源（目录口径）→ 规范触发键，用于和用户意图里的 triggers 对齐。
_TRIGGER_NORMALIZE = {
    "downpour": "rainfall",
    "rain": "rainfall",
    "continuous_rain": "rainfall",
    "monsoon": "rainfall",
    "snowfall_snowmelt": "snowmelt",
    "snowmelt": "snowmelt",
    "earthquake": "earthquake",
    "construction": "human",
    "mining": "human",
    "freeze_thaw": "freeze_thaw",
}


def _year(event: dict) -> int | None:
    """从事件时间串里取年份（失败返回 None，不猜）。"""
    raw = str(event.get("time") or "")
    head = raw[:4]
    return int(head) if head.isdigit() else None


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def build_historical_evidence(
    events: list,
    *,
    triggers: list[str] | None = None,
    time_window_days: int | None = None,
    max_reference_cases: int = 8,
) -> dict:
    """把真实历史事件聚合成定性证据摘要。

    参数:
        events: Data Agent 检索出的历史事件（可为空）
        triggers: 研究意图解析出的触发因素（用于标注"历史是否印证了该触发"）
        time_window_days: 意图里的时间窗口（只用于标注最新案例距今年限，不做过滤——
                          历史目录本身不是实时数据，用"近 N 天"过滤会恒空，那是假筛选）
        max_reference_cases: 引用案例条数上限
    """
    triggers = list(triggers or [])
    total = 0
    years: list[int] = []
    trigger_counter: Counter[str] = Counter()
    size_counter: Counter[str] = Counter()
    severity_max = 0
    fatality_values: list[float] = []
    matched_trigger_events = 0
    missing_fatality = 0
    missing_trigger = 0
    candidates: list[dict] = []

    for event in events:
        if not isinstance(event, dict):
            continue
        total += 1
        year = _year(event)
        if year is not None:
            years.append(year)

        raw_trigger = str(event.get("trigger") or "").strip().lower()
        if raw_trigger and raw_trigger != "unknown":
            norm = _TRIGGER_NORMALIZE.get(raw_trigger, raw_trigger)
            trigger_counter[norm] += 1
            if triggers and norm in triggers:
                matched_trigger_events += 1
        else:
            missing_trigger += 1

        size = str(event.get("size") or "").strip().lower()
        if size in _SIZE_ORDINAL:
            size_counter[size] += 1
            severity_max = max(severity_max, _SIZE_ORDINAL[size])

        fatalities = _num(event.get("fatality_count"))
        if fatalities is None:
            missing_fatality += 1
        else:
            fatality_values.append(fatalities)

        candidates.append(event)

    # 引用案例：优先"严重度高 + 带年份"，不按 id 排序（id 无业务含义）
    def _rank(item: dict) -> tuple:
        size = _SIZE_ORDINAL.get(str(item.get("size") or "").strip().lower(), 0)
        fatalities = _num(item.get("fatality_count")) or 0.0
        year = _year(item) or 0
        return (size, fatalities, year)

    reference_cases = [
        {
            "event_id": str(item.get("event_id") or ""),
            "time": str(item.get("time") or ""),
            "region": str(item.get("region") or ""),
            "trigger": str(item.get("trigger") or ""),
            "size": str(item.get("size") or ""),
            "fatality_count": _num(item.get("fatality_count")),
            "source_name": str(item.get("source_name") or ""),
            "source_link": str(item.get("source_link") or ""),
        }
        for item in sorted(candidates, key=_rank, reverse=True)[:max_reference_cases]
    ]

    notes: list[str] = []
    if total == 0:
        notes.append("该区域/灾种在历史目录中没有命中案例：定性研判缺少本地历史经验。")
    if missing_fatality:
        notes.append(f"死亡人数字段缺失 {missing_fatality}/{total} 条（目录未记录，不补 0）。")
    if missing_trigger:
        notes.append(f"触发字段缺失/未知 {missing_trigger}/{total} 条。")
    if triggers:
        notes.append(
            f"研究意图中的触发因素 {triggers} 在历史案例中被提及 {matched_trigger_events}/{total} 条"
            f"（'历史印证该触发'的证据强度）。"
        )

    return {
        "case_count": total,
        "time_span": {
            "earliest_year": min(years) if years else None,
            "latest_year": max(years) if years else None,
            "latest_age_years": (2026 - max(years)) if years else None,
        },
        "trigger_profile": dict(trigger_counter.most_common()),
        "severity_profile": {
            "size_distribution": dict(size_counter),
            "max_size_ordinal": severity_max,
            "max_size_label": next((k for k, v in _SIZE_ORDINAL.items() if v == severity_max), "") if severity_max else "",
            "fatality_max": max(fatality_values) if fatality_values else None,
            "fatality_sum": sum(fatality_values) if fatality_values else None,
            "fatality_samples": len(fatality_values),
        },
        "matched_triggers": triggers,
        "matched_trigger_events": matched_trigger_events,
        "intent_time_window_days": time_window_days,
        "reference_cases": reference_cases,
        "evidence_notes": notes,
    }


__all__ = ["build_historical_evidence"]
