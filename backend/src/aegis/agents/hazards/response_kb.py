"""专业防灾知识库（灾种模块内置条目的检索，供建议生成与人工审核引用）。

【职责】
  从 `data/response_kb.json` 读取分灾种的防灾措施条目，按 **灾种 + 关键词** 做确定性检索，
  返回带来源的条目。检索不调用 LLM；LLM 只在生成建议时"组织语言"，依据必须来自这里。

【红线】
  1. 条目 `source_type` 区分：
       - `standard`       ：有规范/文献条文依据（可写"依据：<名称>"）；
       - `general_practice`：行业通行做法、无单一条款（**只能**按"一般性研究建议"呈现）。
     检索结果原样带出 `source_type`/`source_name`/`version`，调用方不得改写或省略。
  2. 检索不到就返回空列表——调用方必须如实说明"未检索到知识库依据"，不许自行补全。
  3. 本模块不产出建议正文，只提供"可引用的依据条目"。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_KB_PATH = Path(__file__).resolve().parent / "response_kb.json"

#: 检索时用于加分的关键词表（中文词 → 权重）。命中越多排序越靠前。
_KEYWORD_HINTS = (
    "降雨",
    "暴雨",
    "裂缝",
    "位移",
    "水位",
    "冰川",
    "冰崩",
    "雪",
    "气温",
    "沟道",
    "物源",
    "公路",
    "道路",
    "居民点",
    "下游",
    "巡查",
    "监测",
    "冻融",
)


@lru_cache(maxsize=1)
def _load_kb() -> dict:
    try:
        with _KB_PATH.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"version": "", "entries": [], "note": "知识库文件不可读"}


def kb_version() -> str:
    return str(_load_kb().get("version") or "")


def _score(entry: dict, query: str) -> int:
    text = " ".join(
        [
            str(entry.get("scenario") or ""),
            str(entry.get("applicable_scenario") or ""),
            str(entry.get("measure") or ""),
            " ".join(map(str, entry.get("conditions") or [])),
            " ".join(map(str, entry.get("applicable_conditions") or [])),
            " ".join(map(str, entry.get("monitoring_focus") or [])),
            " ".join(map(str, entry.get("monitoring_indicators") or [])),
            " ".join(map(str, entry.get("targets") or [])),
            " ".join(map(str, entry.get("hazard_types") or [])),
        ]
    ).lower()
    score = 0
    for hint in _KEYWORD_HINTS:
        if hint in query and hint in text:
            score += 2
    # 触发词命中再加分
    for word in query.split():
        if len(word) >= 2 and word.lower() in text:
            score += 1
    return score


def search_knowledge(hazard_type: str, query: str = "", *, limit: int = 4) -> list[dict]:
    """按灾种 + 查询词检索知识库条目，返回带来源的条目（可能为空）。"""
    kb = _load_kb()
    entries = [e for e in (kb.get("entries") or []) if hazard_type in (e.get("hazard_types") or [])]
    if not entries:
        return []
    q = (query or "").lower()
    scored = sorted(entries, key=lambda e: _score(e, q), reverse=True)
    # 没有关键词命中时，仍返回该灾种的通用条目（按原顺序），但调用方需知道"未按情景筛选"
    return [dict(e) for e in scored[:limit]]


def search_all(query: str = "", *, limit: int = 8) -> list[dict]:
    """跨灾种检索（人工审核页的全局检索用）。"""
    kb = _load_kb()
    entries = list(kb.get("entries") or [])
    q = (query or "").lower()
    return [dict(e) for e in sorted(entries, key=lambda e: _score(e, q), reverse=True)[:limit]]


def as_reference(entry: dict) -> dict[str, Any]:
    """转成报告/审核用的引用块（只保留可核验字段）。"""
    return {
        "id": str(entry.get("id") or ""),
        "knowledge_id": str(entry.get("knowledge_id") or entry.get("id") or ""),
        "hazard_type": str(entry.get("hazard_type") or (entry.get("hazard_types") or [""])[0]),
        "hazard_types": list(entry.get("hazard_types") or []),
        "disaster_stage": str(entry.get("disaster_stage") or ""),
        "scenario": str(entry.get("scenario") or ""),
        "applicable_scenario": str(entry.get("applicable_scenario") or entry.get("scenario") or ""),
        "applicable_conditions": list(entry.get("applicable_conditions") or entry.get("conditions") or []),
        "measure": str(entry.get("measure") or ""),
        "prevention_measures": list(entry.get("prevention_measures") or ([entry["measure"]] if entry.get("measure") else [])),
        "monitoring_focus": list(entry.get("monitoring_focus") or entry.get("monitoring_indicators") or []),
        "monitoring_indicators": list(entry.get("monitoring_indicators") or entry.get("monitoring_focus") or []),
        "targets": list(entry.get("targets") or []),
        "applicable_region": str(entry.get("applicable_region") or ""),
        "source_type": str(entry.get("source_type") or ""),
        "source_name": str(entry.get("source_name") or ""),
        "source_document": str(entry.get("source_document") or entry.get("source_name") or ""),
        "source_url": str(entry.get("source_url") or ""),
        "publication_date": str(entry.get("publication_date") or ""),
        "version": str(entry.get("version") or ""),
        "limitations": str(entry.get("limitations") or entry.get("note") or ""),
        "verification_status": str(entry.get("verification_status") or ""),
        "note": str(entry.get("note") or ""),
        # 阶段 4 新增：条文/表号定位、证据类型、适用限制、核验日期（原样透传，不改写）
        "clause": str(entry.get("clause") or ""),
        "evidence_type": str(entry.get("evidence_type") or ""),
        "applicable_limits": str(entry.get("applicable_limits") or ""),
        "last_verified": str(entry.get("last_verified") or ""),
    }


__all__ = ["as_reference", "kb_version", "search_all", "search_knowledge"]
