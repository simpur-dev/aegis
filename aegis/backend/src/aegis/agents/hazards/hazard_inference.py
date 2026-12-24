"""从研究内容推断灾种（阶段 18 / 产品化 P0-2）。

【为什么需要】
  现状审计：灾种不会从用户文字里推断，不选就 422——"输入地区 + 输入研究内容"这条主路径
  走不通。用户要的是"说清楚研究什么"，由系统自己认出灾种。

【规则】
  1. 只能落在**项目注册表的五类灾种**上（滑坡/崩塌危岩/泥石流/冰岩雪崩/冰湖溃决）；
     出现范围外的灾种（如地震、洪水）如实列出"不在项目范围"，不扩范围。
  2. 关键词命中是**确定性**的；否定语境（"不考虑泥石流"）不计入。
  3. 识别不出来就如实返回空列表——由调用方提示用户指定，**不猜**。

【不做的事】
  不调用大模型编造灾种；不在五类之外"就近归类"。
"""

from __future__ import annotations

from aegis.agents.hazards.hazard_registry import SUPPORTED_HAZARDS, normalize_hazard_type

#: 灾种 → 触发词（中文与英文写法）。词表只做"认出用户说了哪个灾种"，不做语义推断。
HAZARD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "landslide": ("滑坡", "山体滑坡", "边坡失稳", "滑坡灾害", "landslide"),
    "rockfall": ("崩塌", "危岩", "落石", "滚石", "危岩体", "崩塌危岩", "rockfall"),
    "debris_flow": ("泥石流", "山洪泥石流", "泥石流灾害", "debris flow", "debrisflow"),
    "avalanche": ("雪崩", "冰崩", "冰岩雪崩", "雪崩灾害", "avalanche"),
    "lake_outburst": ("冰湖溃决", "冰湖溃决洪水", "溃决洪水", "冰湖", "glof"),
}

#: 出现即说明"不在项目范围"的灾种词（用于如实提示，不扩范围）
OUT_OF_SCOPE_TERMS: tuple[str, ...] = (
    "地震", "洪水", "洪涝", "干旱", "台风", "沙尘暴", "地面沉降", "地裂缝", "火山",
)

#: 否定语境前缀：这些词紧挨在灾种词前面时，视为"明确排除"
_NEGATION_PREFIXES: tuple[str, ...] = ("不考虑", "不需要", "不研究", "排除", "无需", "不要", "不涉及", "除")


def _is_negated(text: str, index: int) -> bool:
    window = text[max(0, index - 6) : index]
    return any(prefix in window for prefix in _NEGATION_PREFIXES)


def infer_hazards(text: str) -> dict:
    """从研究内容里认出灾种（只认五类；识别不到就返回空）。"""
    content = (text or "").strip()
    matched: dict[str, list[str]] = {}
    negated: dict[str, list[str]] = {}
    if content:
        lowered = content.lower()
        for hazard, keywords in HAZARD_KEYWORDS.items():
            hits: list[str] = []
            skipped: list[str] = []
            for keyword in keywords:
                position = lowered.find(keyword.lower())
                while position != -1:
                    if _is_negated(lowered, position):
                        if keyword not in skipped:
                            skipped.append(keyword)
                    elif keyword not in hits:
                        hits.append(keyword)
                    position = lowered.find(keyword.lower(), position + 1)
            if hits:
                matched[hazard] = hits
            if skipped:
                negated[hazard] = skipped

    out_of_scope = [term for term in OUT_OF_SCOPE_TERMS if term in content]
    hazards = [hazard for hazard in SUPPORTED_HAZARDS if hazard in matched]
    return {
        "hazards": hazards,
        "method": "keyword",
        "matched_terms": matched,
        "negated_terms": negated,
        "out_of_scope_terms": out_of_scope,
        "note": (
            "灾种由研究内容中的关键词确定性识别，只限项目注册表的五类；"
            "识别不到时不猜，由调用方提示用户指定。"
        ),
    }


def resolve_request_hazards(explicit: list[str] | None, user_request: str) -> dict:
    """确定本次请求要研判哪些灾种。

    显式指定优先（逐个校验，必须是五类之一）；没指定就从研究内容里识别。
    """
    from aegis.agents.hazards.hazard_registry import UnsupportedHazardError  # noqa: F401

    if explicit:
        resolved: list[str] = []
        invalid: list[str] = []
        for item in explicit:
            key = normalize_hazard_type(str(item or ""))
            if not key:
                invalid.append(str(item))
                continue
            if key not in resolved:
                resolved.append(key)
        return {
            "hazards": resolved,
            "method": "explicit",
            "invalid": invalid,
            "inferred": infer_hazards(user_request),
            "note": "显式指定的灾种优先；未识别的灾种名如实列出，不做就近归类。",
        }

    inferred = infer_hazards(user_request)
    return {
        "hazards": inferred["hazards"],
        "method": "inferred",
        "invalid": [],
        "inferred": inferred,
        "note": (
            "未显式指定灾种，按研究内容识别。"
            if inferred["hazards"]
            else "研究内容里没有识别到五类灾种中的任何一类，需要用户指定。"
        ),
    }


__all__ = [
    "HAZARD_KEYWORDS",
    "OUT_OF_SCOPE_TERMS",
    "infer_hazards",
    "resolve_request_hazards",
]
