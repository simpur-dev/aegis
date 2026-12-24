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
    focus: str = "",
    max_reference_cases: int = 8,
    analog_candidates: list | None = None,
    local_context: dict | None = None,
    analog_pool: dict | None = None,
    study_area: dict | None = None,
    region_scope: dict | None = None,
) -> dict:
    """把真实历史事件聚合成定性证据摘要。

    参数:
        events: Data Agent 检索出的历史事件（可为空）
        triggers: 研究意图解析出的触发因素（用于标注"历史是否印证了该触发"）
        time_window_days: 意图里的时间窗口（只用于标注，不做历史过滤——历史目录不是实时数据）
        focus: 研究焦点（case_comparison 时引用更多案例，供对比分析）
        max_reference_cases: 引用案例条数上限
        analog_candidates: 跨区域相似案例候选池（**不计入本区统计**，只做相似性排序）
        local_context: 本区可比条件（触发因素 / DEM 地形），供相似度比对
        analog_pool: 候选池元信息（来源、条数、截断规则、不可用项）
    """
    triggers = list(triggers or [])
    # 焦点影响"比多少"：要对比历史案例时多取几条，否则少取。
    limit = max_reference_cases
    if focus == "case_comparison":
        limit = max(limit, 10)

    total = 0
    years: list[int] = []
    trigger_counter: Counter[str] = Counter()
    size_counter: Counter[str] = Counter()
    severity_max = 0
    fatality_values: list[float] = []
    matched_trigger_events = 0
    missing_fatality = 0
    missing_trigger = 0
    # (事件, 规范化触发, 是否命中研究意图的触发)
    candidates: list[tuple[dict, str, bool]] = []

    for event in events:
        if not isinstance(event, dict):
            continue
        total += 1
        year = _year(event)
        if year is not None:
            years.append(year)

        raw_trigger = str(event.get("trigger") or "").strip().lower()
        norm = ""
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

        candidates.append((event, norm, bool(triggers) and norm in triggers))

    # 引用案例排序：先看是否命中研究意图的触发（"类似案例"优先），再按严重度/年份。
    # 这是"研究问题影响比对对象"的落点：问降雨触发的泥石流，会先列出降雨触发的先例。
    def _rank(row: tuple[dict, str, bool]) -> tuple:
        item, _norm, matched = row
        size = _SIZE_ORDINAL.get(str(item.get("size") or "").strip().lower(), 0)
        fatalities = _num(item.get("fatality_count")) or 0.0
        year = _year(item) or 0
        return (1 if matched else 0, size, fatalities, year)

    ordered = sorted(candidates, key=_rank, reverse=True)[:limit]
    reference_cases = [
        {
            "event_id": str(item.get("event_id") or ""),
            "time": str(item.get("time") or ""),
            "region": str(item.get("region") or ""),
            "trigger": str(item.get("trigger") or ""),
            "trigger_matched": matched,
            "size": str(item.get("size") or ""),
            "fatality_count": _num(item.get("fatality_count")),
            "source_name": str(item.get("source_name") or ""),
            "source_link": str(item.get("source_link") or ""),
        }
        for item, _norm, matched in ordered
    ]
    analog_ids = [c["event_id"] for c in reference_cases if c["trigger_matched"] and c["event_id"]]

    notes: list[str] = []
    if total == 0:
        notes.append("该区域/灾种在历史目录中没有命中案例：定性研判缺少本地历史经验。")
    if missing_fatality:
        notes.append(f"死亡人数字段缺失 {missing_fatality}/{total} 条（目录未记录，不补 0）。")
    if missing_trigger:
        notes.append(f"触发字段缺失/未知 {missing_trigger}/{total} 条。")
    if triggers and total:
        notes.append(
            f"研究意图中的触发因素 {triggers} 在历史案例中被提及 {matched_trigger_events}/{total} 条"
            f"（'历史印证该触发'的证据强度）。"
        )
    if time_window_days:
        notes.append(
            f"研究意图的时间窗（约 {time_window_days} 天）未用于过滤历史目录："
            f"历史目录是长期事件记录、不是实时数据，按天筛选会恒为空；该时间窗只用于当前环境探测。"
        )

    # ---------- 跨区域相似案例（阶段 2）----------
    # 红线：**不计入** case_count / reference_cases / analog_case_ids（本区口径），
    # 只作为"本区零命中时去哪找机理参考"的补充，逐条标 is_local=false。
    # 相似度只用于排序，不是概率、不参与风险定级。
    from aegis.agents.hazards.data_agent.tools.case_similarity import SIMILARITY_NOTE, rank_cases

    analog_top_n = 10 if focus == "case_comparison" else 5

    # 【阶段 18】候选池必须真的"跨区域"：现状审计发现池子与本区同源（同一份全球 GLC），
    # 本区事件可能被输出成 is_local=false 的跨区案例。这里做两道排除：
    #   ① 与本区事件同 id 的候选（同一件事）；
    #   ② 坐标落在本次研究区内的候选。
    local_ids = {str(event.get("event_id") or "") for event in (events or []) if event.get("event_id")}
    area = None
    if isinstance(study_area, dict):
        from aegis.agents.hazards.data_agent.tools.request_area import StudyArea

        area = StudyArea(
            region_input=str(study_area.get("region_input") or ""),
            resolved=bool(study_area.get("resolved")),
            center_latitude=study_area.get("center_latitude"),
            center_longitude=study_area.get("center_longitude"),
            radius_km=float(study_area.get("radius_km") or 0.0),
        )

    excluded_local_id = 0
    excluded_in_area = 0
    filtered_candidates: list = []
    for candidate in analog_candidates or []:
        if str(candidate.get("case_id") or "") and str(candidate.get("case_id")) in local_ids:
            excluded_local_id += 1
            continue
        latitude, longitude = candidate.get("latitude"), candidate.get("longitude")
        if area is not None and area.spatial_filter_active and latitude is not None and longitude is not None:
            if area.contains(latitude, longitude):
                excluded_in_area += 1
                continue
        filtered_candidates.append(candidate)

    ranked = rank_cases(filtered_candidates, local_context or {}, top_n=analog_top_n)
    cross_region_analogs = [
        {
            "case_id": item.get("case_id", ""),
            "time": item.get("time"),
            "region": item.get("region", ""),
            "country": item.get("country", ""),
            "trigger": item.get("trigger", ""),
            "trigger_raw": item.get("trigger_raw", ""),
            "magnitude": item.get("magnitude", ""),
            "similarity_score": item.get("similarity_score"),
            "similarity_basis": item.get("similarity_basis", []),
            "features_used": item.get("features_used", []),
            "features_missing": item.get("features_missing", []),
            "source_name": item.get("source_name", ""),
            "source_link": item.get("source_link", ""),
            "source_dataset": item.get("source_dataset", ""),
            "source_file": item.get("source_file", ""),
            "is_local": False,
            "note": SIMILARITY_NOTE,
        }
        for item in ranked
    ]

    analog_notes: list[str] = []
    if excluded_local_id or excluded_in_area:
        analog_notes.append(
            f"候选池中有 {excluded_local_id} 条与本区事件同编号、{excluded_in_area} 条落在研究区内，"
            "已从跨区域参考中剔除（它们不是跨区域案例）。"
        )
    if cross_region_analogs:
        analog_notes.append(
            f"本区历史目录命中 {total} 条；另提供 {len(cross_region_analogs)} 条跨区域相似案例"
            "（is_local=false），仅供机理参考：不代表本区风险、不计入本区案例数、不参与风险定级。"
        )
    elif analog_candidates:
        local_triggers = list((local_context or {}).get("triggers") or [])
        terrain_ok = bool(((local_context or {}).get("terrain") or {}).get("available"))
        if not local_triggers and not terrain_ok:
            analog_notes.append(
                "本区缺少可比条件（研究意图未给出触发因素、地形不可用），"
                "无法对跨区域候选做相似度排序，未提供跨区域参考。"
            )
        else:
            analog_notes.append("跨区域候选池中没有可与本区条件比对的案例（案例缺可比字段），未提供跨区域参考。")

    pool_stats: dict = {}
    if isinstance(analog_pool, dict):
        pool_stats = {
            "pool_size": analog_pool.get("pool_size", 0),
            "kept": analog_pool.get("kept", 0),
            "dropped_without_features": analog_pool.get("dropped_without_features", 0),
            "limit": analog_pool.get("limit", 0),
            "cap_rule": analog_pool.get("cap_rule", ""),
            "sources": analog_pool.get("sources", []),
            "unavailable": analog_pool.get("unavailable", []),
        }
        for item in pool_stats["unavailable"]:
            analog_notes.append(f"跨区域案例来源不可用：{item.get('name')}（{item.get('reason')}）")

    return {
        "case_count": total,
        # 区域口径：这些案例到底是不是"本区"的（阶段 18）。
        # spatial=空间过滤后的本区案例；text=文本匹配（多为省级标签，不等于本区）；
        # none=未指定区域（全国目录）；unresolved=区域无法定位。
        "region_scope": dict(region_scope) if isinstance(region_scope, dict) else {"mode": "unspecified"},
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
        "focus": focus,
        "matched_triggers": triggers,
        "matched_trigger_events": matched_trigger_events,
        "trigger_matched_reference_cases": sum(1 for c in reference_cases if c["trigger_matched"]),
        "analog_case_ids": analog_ids,
        "intent_time_window_days": time_window_days,
        "reference_case_limit": limit,
        "reference_cases": reference_cases,
        "evidence_notes": notes,
        # ---- 跨区域相似案例（与本区统计严格分开）----
        "cross_region_analogs": cross_region_analogs,
        "cross_region_analog_ids": [item["case_id"] for item in cross_region_analogs if item.get("case_id")],
        "analog_top_n": analog_top_n,
        "analog_notes": analog_notes,
        "analog_pool_stats": pool_stats,
    }


__all__ = ["build_historical_evidence"]
