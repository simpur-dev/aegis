"""研究意图解析（Research Intent Analyzer）。

把用户的自然语言研究请求解析成**结构化意图**，让"用户问的问题"真正影响
后续的取数范围、案例检索方向与分析路径：

    {question_summary, focus, region, time_window_days, triggers,
     keywords, data_needs, used_llm, notes}

【红线】
1. 只解析"用户说了什么"，不推断用户没说过的事实：区域/灾种不猜——
   除非请求原文里明确出现（区域按已知地名表命中，灾种仍由显式入参决定）。
2. 本模块只产出"往哪查、查什么"的方向，**不产出任何风险结论**。
3. LLM 为可选增强；确定性关键词提取是兜底，保证无 LLM 时也能跑且可复现。
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger("aegis.agents.hazards.research_intent")

#: 触发因素关键词 → 规范键。与因子体系同口径（rainfall 即 rainfall_mm_h 的家族）。
_TRIGGER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "rainfall": ("降雨", "暴雨", "强降雨", "雨量", "持续降雨", "降水", "大雨", "rainfall", "rain"),
    "snowmelt": ("融雪", "升温", "气温回升", "冰雪融水", "snowmelt"),
    "ice_collapse": ("冰崩", "雪崩", "冰岩", "冰川崩", "ice", "avalanche"),
    "outburst": ("溃决", "冰湖", "堰塞", "管涌", "漫顶", "outburst", "glof"),
    "earthquake": ("地震", "震动", "earthquake", "seismic"),
    "human": ("开挖", "采矿", "修路", "工程扰动", "人类活动"),
    "freeze_thaw": ("冻融", "冻胀", "freeze"),
}

#: 问题焦点关键词 → 规范键（决定分析侧重，不改变执行的 Agent 序列）。
_FOCUS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "risk_level": ("风险", "会不会", "是否", "危险", "等级", "可能性", "预警"),
    "cause_analysis": ("原因", "成因", "为什么", "机制", "诱发", "怎么形成"),
    "case_comparison": ("案例", "历史", "类似", "对比", "以往", "曾经", "先例"),
    "prevention": ("防范", "措施", "建议", "治理", "应对", "疏散", "处置"),
}

#: 时间窗口：从请求文本中抽取"近 N 天/周/月"，抽不到为 None（= 不限）。
_TIME_PATTERNS = (
    (re.compile(r"(?:最近|近|过去|未来)\s*(\d+)\s*(?:个)?\s*(天|日)"), 1, 1),
    (re.compile(r"(?:最近|近|过去)\s*(\d+)\s*(?:个)?\s*(周|星期)"), 7, 1),
    (re.compile(r"(?:最近|近|过去)\s*(\d+)\s*(?:个)?\s*(月)"), 30, 1),
)


def _extract_triggers(text: str) -> list[str]:
    """命中哪些触发因素（按关键词表，保持稳定顺序）。"""
    lowered = text.lower()
    return [key for key, words in _TRIGGER_KEYWORDS.items() if any(word in lowered for word in words)]


def _extract_focus(text: str) -> str:
    """问题焦点：命中最多关键词的一类；都没命中按 risk_level（默认问风险）。"""
    lowered = text.lower()
    best, best_hits = "risk_level", 0
    for focus, words in _FOCUS_KEYWORDS.items():
        hits = sum(1 for word in words if word in lowered)
        if hits > best_hits:
            best, best_hits = focus, hits
    return best


def _extract_time_window(text: str) -> int | None:
    for pattern, unit_days, _ in _TIME_PATTERNS:
        match = pattern.search(text)
        if match:
            return max(1, int(match.group(1)) * unit_days)
    return None


def _extract_region(text: str, region_aliases: dict[str, tuple[str, ...]]) -> str:
    """从请求原文里抽取区域：命中已知地名表中**最长**的中文地名。

    只认已知地名（数据源过滤也认同一张表），不凭"像是地名"去猜。
    """
    for cn in sorted(region_aliases, key=len, reverse=True):
        if cn in text:
            return cn
    return ""


def analyze_research_intent(
    user_request: str,
    *,
    region: str = "",
    hazard_type: str = "",
    analysis_time: str = "",
) -> dict:
    """解析研究意图（确定性；不调用 LLM）。

    参数：
        user_request: 用户原始研究请求文本
        region: 调用方显式给的区域（优先于从文本抽取）
        hazard_type: 灾种标准键（只作为上下文写入意图，不改判）
        analysis_time: 分析时间（上下文）
    """
    from aegis.agents.hazards.data_agent.tools.real_data_source import _REGION_ALIASES

    text = (user_request or "").strip()
    resolved_region = (region or "").strip() or _extract_region(text, _REGION_ALIASES)
    triggers = _extract_triggers(text)
    focus = _extract_focus(text)
    days = _extract_time_window(text)

    # 关键词：去掉停用词后的中文/英文词块（供案例描述匹配，不做语义扩展）
    keywords = [token for token in re.split(r"[\s,，。、；;：:！!？?]+", text) if len(token) >= 2][:12]

    data_needs: list[str] = []
    if "rainfall" in triggers or focus in ("risk_level", "case_comparison"):
        data_needs.append("rainfall_mm_h")
    if "snowmelt" in triggers:
        data_needs.extend(["air_temp_c", "snow_depth_cm"])
    if "outburst" in triggers:
        data_needs.extend(["water_level_ratio", "lake_volume_m3"])
    if hazard_type in ("landslide", "rockfall", "debris_flow") and focus == "case_comparison":
        data_needs.extend(["catchment_area_km2", "channel_gradient"])

    summary = text or "（未提供研究请求）"
    if resolved_region:
        summary = f"{summary}｜区域：{resolved_region}"
    if days:
        summary = f"{summary}｜时间窗口：近 {days} 天"

    return {
        "analyzed": bool(text or region),
        "question_summary": summary,
        "focus": focus,
        "region": resolved_region,
        "time_window_days": days,
        "triggers": triggers,
        "keywords": keywords,
        "data_needs": sorted(set(data_needs)),
        "hazard_type": hazard_type,
        "analysis_time": analysis_time,
        "used_llm": False,
        "notes": ["确定性关键词解析；未使用 LLM，结果可复现。"],
    }


__all__ = ["analyze_research_intent"]
