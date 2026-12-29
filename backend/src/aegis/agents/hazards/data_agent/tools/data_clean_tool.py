"""
数据清洗工具（灾种无关，字段由注册表驱动）

【本文件角色】
  - 按 event_id 去重
  - 标记缺失值（不删除，留给校验判断）
  必填字段清单由调用方（data_clean_node，按灾种注册表）传入，
  本工具不含任何灾种专属字段。

【对外契约】
  data_clean_tool(raw_data, required_fields) ->
      {"events": [...], "cleaning_report": {...}, "data_source": ...}
  提供给：data_clean_node.py
"""

from typing import TypedDict


class MissingFields(TypedDict):
    event_id: str | None
    missing_fields: list[str]


class CleaningReport(TypedDict):
    total_input: int
    duplicates_removed: int
    null_fields_found: list[MissingFields]
    total_output: int


def data_clean_tool(raw_data: dict, required_fields: list) -> dict:
    """清洗原始观测数据（灾种无关）。

    参数:
        raw_data: 灾种数据源工具返回的原始数据（含 events 列表）
        required_fields: 参与缺失标记的字段清单
                         （= 公共必需字段 + 灾种必需观测字段，来自 hazard_data_registry）

    返回:
        {"events": [...], "cleaning_report": {...}, "data_source": ...}
    """
    events = raw_data.get("events", [])
    cleaned_events = []
    cleaning_report: CleaningReport = {
        "total_input": len(events),
        "duplicates_removed": 0,
        "null_fields_found": [],
        "total_output": 0,
    }

    # 1. 去重（基于 event_id，与灾种无关）
    seen_ids = set()
    unique_events = []
    for event in events:
        eid = event.get("event_id")
        if not eid:
            # 无 event_id 无法判定重复：保留，不参与去重，缺失交由校验阶段标记
            unique_events.append(event)
        elif eid not in seen_ids:
            seen_ids.add(eid)
            unique_events.append(event)
        else:
            cleaning_report["duplicates_removed"] += 1

    # 2. 检查并标记缺失值（不直接删除，留给后续判断）
    for event in unique_events:
        missing_fields = []
        for field in required_fields:
            if event.get(field) is None:
                missing_fields.append(field)

        if missing_fields:
            cleaning_report["null_fields_found"].append(
                {
                    "event_id": event.get("event_id", "unknown"),
                    "missing_fields": missing_fields,
                }
            )

        event["_has_missing"] = len(missing_fields) > 0
        cleaned_events.append(event)

    cleaning_report["total_output"] = len(cleaned_events)

    return {
        "events": cleaned_events,
        "cleaning_report": cleaning_report,
        "data_source": raw_data.get("data_source", "unknown"),
        # 取数时刻随数据一起往下游走：它是"这批数据什么时候取的"，与事件自身的 time
        # （历史事件发生时刻）是两件事。丢失后 Manager 的时效检查只能回退到 events[0].time，
        # 历史目录必然被判过期（STALE_DATA）。
        "fetch_timestamp": raw_data.get("fetch_timestamp"),
        # 区域过滤的事实（命中几条、关键词是什么）：下游报告与前端要能说清
        # "这次是按你填的区域筛过的"，而不是只剩一个事件列表让人以为没筛。
        "region_filter": raw_data.get("region_filter", {}),
        "observation_note": raw_data.get("observation_note", ""),
    }
