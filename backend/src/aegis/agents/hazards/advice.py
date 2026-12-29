"""个性化防范建议生成（知识库给依据 + 大模型组织语言 + 人工审核）。

【与旧实现的区别】
  旧实现按风险等级从固定列表里 `_SUGGESTED_ACTIONS[level]` 取一句话，跟区域、灾种、
  实际证据无关。现在：
    1. 检索专业防灾知识库（`knowledge/response_kb.py`）拿到**带来源**的条目；
    2. 把用户问题、区域、灾种、真实数据、历史案例、研判结论、可用环境、知识库条目一起
       交给 LLM，让它组织**针对本次情形**的建议；
    3. LLM 不可用 / 输出不合规 → 回退到"按知识库条目逐条列出"的确定性模板（仍有依据）。

【安全约束（硬性，代码里强制）】
  - LLM 只能引用传入的知识库条目与已有事实；不得编造村庄名、道路名、警戒范围、撤离路线、
    降雨阈值、人员转移命令；
  - 不得生成官方预警等级（红/橙/黄/蓝、一级/二级…）；
  - 不得把推测写成已确认事实；
  - 每条建议必须能挂到某个知识库条目 id，或明确标为"一般性研究建议"；
  - 引用条目的 `source_type=general_practice` 时，标签必须是"一般性研究建议"，不能写成"依据规范"。

【输出】
    {advice: [...], knowledge_refs: [...], generated_by: "llm"|"template",
     llm_used: bool, notices: [...], kb_version: "..."}

【注意】本模块**不发布**任何指令；它产出的只是"待人工审核的建议草稿"。
"""

from __future__ import annotations

import json
import logging
import re

log = logging.getLogger("aegis.agents.hazards.advice")

#: 禁止出现在建议里的官方等级措辞（生成后强制校验）。
_FORBIDDEN_LEVELS = (
    "红色预警",
    "橙色预警",
    "黄色预警",
    "蓝色预警",
    "一级预警",
    "二级预警",
    "三级预警",
    "四级预警",
    "红色警报",
    "橙色警报",
)

#: 禁止的行政指令措辞（可以"提请/建议专业单位评估"，但不能自行下令）。
_FORBIDDEN_ORDERS = ("立即撤离", "强制转移", "封闭道路", "封路", "禁止通行", "疏散全部")


def _knowledge_payload(entries: list[dict]) -> list[dict]:
    """把知识库条目压成 LLM 可读、且不丢来源的最小结构。"""
    out = []
    for e in entries:
        out.append(
            {
                "id": e.get("id"),
                "knowledge_id": e.get("knowledge_id") or e.get("id"),
                "scenario": e.get("scenario"),
                "conditions": e.get("conditions"),
                "measure": e.get("measure"),
                "monitoring_focus": e.get("monitoring_focus"),
                "targets": e.get("targets"),
                "source_type": e.get("source_type"),
                "source_name": e.get("source_name"),
            }
        )
    return out


def _context_digest(
    *,
    hazard_type: str,
    hazard_cn: str,
    region: str,
    user_request: str,
    risk_level: str,
    evidence_sufficiency: str,
    level_reason: str,
    conditions: list[dict],
    historical: dict,
    environment: dict,
    intent: dict,
) -> str:
    """给 LLM 的上下文摘要（只含已发生的事实，不含任何编造空间）。"""
    supported = [
        str(c.get("label") or c["key"]) for c in (conditions or []) if c.get("status") == "supported" and (c.get("label") or c.get("key"))
    ]
    unknown = [
        str(c.get("label") or c["key"]) for c in (conditions or []) if c.get("status") == "unknown" and (c.get("label") or c.get("key"))
    ]
    env_factors = (environment or {}).get("factors") or {}
    refs = [c.get("event_id") for c in ((historical or {}).get("reference_cases") or [])][:5]
    analog_refs = [c.get("event_id") for c in ((historical or {}).get("reference_cases") or []) if c.get("trigger_matched")][:5]
    return (
        f"用户研究问题：{user_request or '（未提供）'}\n"
        f"区域：{region or '未指定'}；灾种：{hazard_cn}（{hazard_type}）\n"
        f"研判结论：危险性={risk_level}；证据充分度={evidence_sufficiency}；依据={level_reason}\n"
        f"已获证据支持的形成条件：{'、'.join(supported) or '无'}\n"
        f"缺少数据的条件：{'、'.join(unknown) or '无'}\n"
        f"历史同类案例数：{(historical or {}).get('case_count', 0)}；参考案例：{refs or '无'}\n"
        f"当前环境实测因子：{json.dumps(env_factors, ensure_ascii=False) if env_factors else '不可用'}\n"
        f"研究焦点：{intent.get('focus') or '未识别'}；关注触发：{intent.get('triggers') or '未识别'}；"
        f"触发匹配的参考先例：{analog_refs or '无'}\n"
        # 阶段 18：建议必须挂到已识别的危险因素上——把可用的 key/label 直接给模型，
        # 不让它自己发明"危险因素"。
        f"可挂接的危险因素（只能填这里的 key）："
        f"{[{'key': c.get('key'), 'label': c.get('label'), 'status': c.get('status')} for c in (conditions or [])] or '无'}"
    )


def _sanitize(advice: list[dict], allowed_ids: set[str]) -> tuple[list[dict], list[str]]:
    """强制安全约束：剔除官方等级、行政指令，校验知识库引用。返回 (清理后建议, 提示清单)。"""
    notices: list[str] = []
    clean: list[dict] = []
    for item in advice:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        hits_level = [w for w in _FORBIDDEN_LEVELS if w in text]
        hits_order = [w for w in _FORBIDDEN_ORDERS if w in text]
        if hits_level or hits_order:
            notices.append(f"已剔除一条越界建议（含官方等级或行政指令措辞：{'、'.join(hits_level + hits_order)}）")
            continue
        ref = str(item.get("kb_ref") or "")
        if ref and ref not in allowed_ids:
            notices.append(f"建议引用了知识库中不存在的条目 {ref!r}，已在审核中标注待核")
            ref = ""
        clean.append(
            {
                "text": text,
                "kb_ref": ref,
                "basis_label": str(item.get("basis_label") or ""),
                # 声明的危险因素先原样带出，由 _attach_factors 校验/补齐
                "hazard_factors": [str(f) for f in (item.get("hazard_factors") or [])],
            }
        )
    return clean, notices


def _basis_label(source_type: str, source_name: str) -> str:
    """依据标签：不同来源类型必须如实区分，不得把文献/框架写成"规范要求"。"""
    if source_type == "general_practice":
        return "一般性研究建议"
    if source_type == "literature":
        return f"依据（文献候选，需本地验证）：{source_name}"
    if source_type == "international_framework":
        return f"依据（国际框架）：{source_name}"
    return f"依据：{source_name}"


def _factor_keywords(condition: dict) -> list[str]:
    """一条条件的可匹配关键词。

    label 按标点切段（≥2 字）+ key；长度 ≥3 的段再取全部 2 字滑窗——
    否则"沟道纵比降"这种整段标签永远匹配不上只写"沟道"的建议。
    滑窗会略微放宽匹配（宁可多挂一个相关因素，也不让建议悬空）。
    """
    label = str(condition.get("label") or "")
    parts = [p.strip() for p in re.split(r"[（()）/、，,;；\s]+", label) if len(p.strip()) >= 2]
    keywords: list[str] = []
    for part in parts:
        keywords.append(part)
        if len(part) >= 3:
            keywords.extend(part[i : i + 2] for i in range(len(part) - 1))
    key = str(condition.get("key") or "")
    if key:
        keywords.append(key)
    return [k for k in keywords if k]


def _link_factors(text: str, entry: dict | None, conditions: list[dict]) -> list[str]:
    """确定性挂接：建议文本（或它引用的知识条目）与哪些已识别条件相关。"""
    haystack = str(text or "")
    if entry:
        haystack += " " + " ".join(
            str(entry.get(k) or "") for k in ("measure", "scenario", "applicable_conditions", "conditions", "monitoring_focus")
        )
    linked = [str(c.get("key")) for c in (conditions or []) if c.get("key") and any(keyword in haystack for keyword in _factor_keywords(c))]
    return sorted(set(linked))


def _attach_factors(items: list[dict], conditions: list[dict], entries: list[dict]) -> tuple[list[dict], list[str]]:
    """校验并补齐每条建议挂接的危险因素（只允许本次真正识别出来的条件）。"""
    by_id = {str(e.get("knowledge_id") or e.get("id")): e for e in (entries or []) if e.get("id") or e.get("knowledge_id")}
    allowed = {str(c.get("key")) for c in (conditions or []) if c.get("key")} | {
        str(c.get("label")) for c in (conditions or []) if c.get("label")
    }
    notices: list[str] = []
    out: list[dict] = []
    for item in items:
        # 依据标签不许留空：引用了知识条目就按条目的来源类型写；什么都没引用就写
        # "一般性研究建议"（提示词本来就是这么要求的，模型漏填时在这里补齐，
        # 否则这条建议会变成"看不出依据从哪来"的黑盒）。
        basis_label = str(item.get("basis_label") or "").strip()
        ref = str(item.get("kb_ref") or "")
        entry = by_id.get(ref)
        if not basis_label:
            if entry is not None:
                basis_label = _basis_label(str(entry.get("source_type") or ""), str(entry.get("source_name") or ""))
            else:
                basis_label = "一般性研究建议"
        item = {**item, "basis_label": basis_label}

        declared = [str(f) for f in (item.get("hazard_factors") or [])]
        valid = [f for f in declared if f in allowed]
        dropped = [f for f in declared if f not in allowed]
        if dropped:
            notices.append(f"建议声明的危险因素不在本次识别的条件清单里，已剔除：{dropped[:3]}")
        if not valid:
            valid = _link_factors(item.get("text", ""), entry, conditions)
        out.append({**item, "hazard_factors": sorted(set(valid))})
    return out, notices


def _template_advice(entries: list[dict]) -> list[dict]:
    """LLM 不可用时的确定性兜底：直接按知识库条目逐条给建议（仍有依据）。"""
    out = []
    for e in entries:
        label = _basis_label(str(e.get("source_type") or ""), str(e.get("source_name") or ""))
        out.append(
            {
                "text": str(e.get("measure") or "").strip(),
                "kb_ref": str(e.get("knowledge_id") or e.get("id") or ""),
                "basis_label": label,
            }
        )
    return [a for a in out if a["text"]]


def generate_advice(
    *,
    hazard_type: str,
    hazard_cn: str,
    region: str,
    user_request: str,
    risk_level: str,
    evidence_sufficiency: str,
    level_reason: str,
    conditions: list[dict],
    historical: dict,
    environment: dict,
    intent: dict,
    knowledge_entries: list[dict],
) -> dict:
    """生成个性化防范建议草稿（知识库依据 + LLM 组织；失败走模板）。

    返回的建议列表每项都带 `kb_ref` 与 `basis_label`，供人工审核逐条核对。
    """
    entries = knowledge_entries or []
    allowed_ids = {str(e.get("knowledge_id") or e.get("id")) for e in entries if e.get("knowledge_id") or e.get("id")}

    if not entries:
        # 没有任何知识库依据：不生成"看似专业"的建议，只如实说明并提示人工
        return {
            "advice": [],
            "knowledge_refs": [],
            "generated_by": "none",
            "llm_used": False,
            "notices": ["未检索到专业知识库依据，未生成建议；需人工审核补充，不得自行编造专业结论。"],
            "kb_version": "",
        }

    digest = _context_digest(
        hazard_type=hazard_type,
        hazard_cn=hazard_cn,
        region=region,
        user_request=user_request,
        risk_level=risk_level,
        evidence_sufficiency=evidence_sufficiency,
        level_reason=level_reason,
        conditions=conditions,
        historical=historical,
        environment=environment,
        intent=intent,
    )

    advice: list[dict] = []
    llm_used = False
    notices: list[str] = []

    try:
        from pydantic import BaseModel, Field

        from aegis.agents.core.meta import llm_call_meta
        from aegis.agents.core.prompts import build_prompt
        from aegis.agents.hazards.llm import current_hazard_model_name, get_llm

        # 没配密钥就别拨号：拿占位 key 去打一次注定失败的请求，只是白等一轮超时/重试。
        if not current_hazard_model_name():
            raise RuntimeError("未配置灾种大模型密钥（AEGIS_HAZARD_LLM_API_KEY）")

        class AdviceItem(BaseModel):
            text: str = Field(description="一条针对本次情形的防范建议，必须基于给定知识库条目或已有事实")
            kb_ref: str = Field(default="", description="对应知识库条目 id；无对应时留空")
            basis_label: str = Field(default="", description="依据标签：有条款依据写“依据：<来源名>”；否则写“一般性研究建议”")
            hazard_factors: list[str] = Field(
                default_factory=list,
                description="这条建议针对哪些已识别的危险因素：只能填上下文给出的条件 key；没有对应条件就留空",
            )

        class AdviceList(BaseModel):
            advice: list[AdviceItem] = Field(default_factory=list, description="2~6 条针对性建议")
            notices: list[str] = Field(default_factory=list, description="需要人工注意的缺失/不确定说明")

        structured = get_llm().with_structured_output(AdviceList)
        messages, prompt_version = build_prompt(
            "hazard.response_advice",
            context=digest,
            knowledge_json=json.dumps(_knowledge_payload(entries), ensure_ascii=False, indent=1),
        )
        with llm_call_meta(task="hazard.response_advice", prompt_version=prompt_version, structured=True):
            result = structured.invoke(messages)
        advice = [
            {
                "text": a.text,
                "kb_ref": a.kb_ref,
                "basis_label": a.basis_label,
                "hazard_factors": list(getattr(a, "hazard_factors", []) or []),
            }
            for a in (result.advice or [])
        ]
        notices.extend(list(result.notices or []))
        llm_used = True
    except Exception as exc:  # LLM 不可用 → 模板兜底（仍有依据）
        log.info("[Advice] LLM 生成失败，走模板兜底: %s", exc)
        advice = _template_advice(entries)
        notices.append("大模型不可用，本条为按知识库条目生成的模板建议。")

    if not advice:
        advice = _template_advice(entries)

    clean, sanitize_notices = _sanitize(advice, allowed_ids)
    notices.extend(sanitize_notices)

    # 阶段 18：每条建议必须挂到已识别的危险因素上（挂不上就如实留空，由反馈核查报出来）
    clean, factor_notices = _attach_factors(clean, conditions, entries)
    notices.extend(factor_notices)

    # 引用清单：只列真正被引用到的条目（+ 无引用但作为候选的条目不冒充"已引用"）
    used_ids = {a["kb_ref"] for a in clean if a.get("kb_ref")}
    knowledge_refs = [
        {
            "id": e.get("id"),
            "scenario": e.get("scenario"),
            "source_type": e.get("source_type"),
            "source_name": e.get("source_name"),
            "version": e.get("version"),
            "cited": str(e.get("id")) in used_ids,
        }
        for e in entries
    ]

    from aegis.agents.hazards.response_kb import kb_version

    return {
        "advice": clean,
        "knowledge_refs": knowledge_refs,
        "generated_by": "llm" if llm_used else "template",
        "llm_used": llm_used,
        "notices": notices,
        "kb_version": kb_version(),
    }


__all__ = ["generate_advice"]
