"""Research Agent：专业研究与证据检索（阶段 18 / 产品化 P0-5）。

【职责】
  根据用户的研究内容，把"能拿到的研究依据"整理成**四类分开**的证据包：
    1. 本地证据：研究区内的历史案例（必须带区域口径，文本匹配/全国口径不算本地）；
    2. 跨区参考：跨区域相似案例（逐条 is_local=false，不得当本地结论）；
    3. 学术/标准：知识库中**已核验**的条目 + 文献判据（带条款、适用限制、核验日期）；
    4. 未核实：待核验条目、无线上核验的一般做法——只作线索，不作依据。

【红线】
  1. 不做文献检索（本项目没有文献库）——没有就如实写进 gaps，不编造引用；
  2. 跨区参考不得表述为本地结论；
  3. 判据只"支持、不否定"，且必须带来源与适用限制；
  4. 不调用大模型编造依据；本腿是确定性检索。
"""

from __future__ import annotations

import logging

from aegis.agents.hazards.hazard_registry import SUPPORTED_HAZARDS, UnsupportedHazardError, normalize_hazard_type

log = logging.getLogger("aegis.agents.hazards.research_agent")

#: 判据 → 适用灾种（与 risk_agent/hazard_criteria 的实际使用处保持一致）
_CRITERIA_APPLICABILITY = {
    "CAINE_1980": ("landslide", "debris_flow"),
    "NHESS_2023_NEW_SNOW": ("avalanche",),
    "HUGGEL_2004": ("lake_outburst",),
    "POLLOCK_2019": ("landslide", "rockfall"),
    "DU_2021": ("debris_flow",),
}


def _criteria_for_hazard(hazard_key: str) -> list[dict]:
    """把文献判据常量转成可核验的数据条目（只读，不改判据本身）。"""
    from aegis.agents.hazards.risk_agent import hazard_criteria as hc

    entries: list[dict] = []
    for const_name, hazards in _CRITERIA_APPLICABILITY.items():
        if hazard_key not in hazards:
            continue
        raw = getattr(hc, const_name, None)
        if not isinstance(raw, dict):
            continue
        # 适用限制：部分判据写成 limitations 列表，部分写成 limits 一句话——两种都收，
        # 一条判据没有适用限制就不能用（不得当作普适阈值）。
        limitations = list(raw.get("limitations") or [])
        if raw.get("limits"):
            limitations.append(str(raw["limits"]))
        entry = {
            "id": const_name,
            # 常量没有 name 时用常量名占位（是标识符，不是编出来的标题）
            "name": raw.get("name") or const_name,
            "citation": raw.get("citation", ""),
            "doi": raw.get("doi", ""),
            "url": raw.get("url", ""),
            "expression": raw.get("expression", ""),
            "limitations": limitations,
            "applies_to": list(hazards),
            "support_only": True,
            "note": "只支持、不否定：达到阈值只说明条件被支持，低于阈值一律 unknown。",
        }
        for extra in (
            "range_cm",
            "median_cm",
            "valid_duration_h",
            "indicators",
            "threshold_deg",
            "gradient_deg",
            "landslide_lower_deg",
            "rockfall_lower_deg",
            "critical_slope_deg",
        ):
            if extra in raw:
                entry[extra] = raw[extra]
        entries.append(entry)
    return entries


def _kb_entries(hazard_key: str) -> list[dict]:
    from aegis.agents.hazards import response_kb

    # limit 取大值：这条腿要的是"该灾种有哪些依据"，不是"最相关的 4 条"
    return [response_kb.as_reference(item) for item in response_kb.search_knowledge(hazard_key, "", limit=99)]


def _split_kb(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """按核验状态分成『学术/标准（已核验）』与『未核实』。"""
    academic: list[dict] = []
    unverified: list[dict] = []
    for entry in entries:
        status = str(entry.get("verification_status") or "")
        source_type = str(entry.get("source_type") or "")
        verified = "verified" in status and "pending" not in status
        if source_type in ("literature", "standard", "international_framework") and verified:
            academic.append(entry)
        else:
            unverified.append(entry)
    return academic, unverified


def _mechanisms(hazard_key: str) -> list[dict]:
    from aegis.agents.hazards.data_agent.tools.hazard_data_registry import HAZARD_DATA_REQUIREMENTS

    requirement = HAZARD_DATA_REQUIREMENTS.get(hazard_key) or {}
    text = str(requirement.get("mechanism_desc") or "")
    return [{"source": "hazard_data_registry", "text": text, "note": "转引自规范/综述，非本项目实测"}] if text else []


#: 灾种 → 英文检索词（文献库以英文为主，中文任务原文直接搜会带回无关的中文论文）
_HAZARD_EN = {
    "landslide": "landslide",
    "rockfall": "rockfall",
    "debris_flow": "debris flow",
    "avalanche": "snow avalanche",
    "lake_outburst": "glacial lake outburst flood",
}
#: 触发因素 → 英文检索词（只映射认得的；认不出的不硬翻）
_TRIGGER_EN = {
    "降雨": "rainfall",
    "暴雨": "heavy rainfall",
    "地震": "earthquake",
    "融雪": "snowmelt",
    "冰川": "glacier",
    "冰崩": "ice avalanche",
    "冻融": "freeze thaw",
    "人类工程": "human activity",
    "开挖": "excavation",
    "库水位": "reservoir water level",
    "台风": "typhoon",
}
#: 地名 → 英文（只覆盖项目常用区域与常见跨区域参考地；认不出就不加，不猜）
_REGION_EN = (
    ("青藏高原", "Tibetan Plateau"),
    ("喜马拉雅", "Himalaya"),
    ("达沃斯", "Davos"),
    ("阿尔卑斯", "Alps"),
    ("瑞士", "Switzerland"),
    ("西藏", "Tibet"),
    ("林芝", "Nyingchi"),
    ("波密", "Bomi"),
    ("昌都", "Chamdo"),
    ("日喀则", "Shigatse"),
    ("那曲", "Nagqu"),
    ("拉萨", "Lhasa"),
    ("山南", "Shannan"),
    ("阿里", "Ngari"),
    ("四川", "Sichuan"),
    ("云南", "Yunnan"),
)


#: 调度描述里的噪声词（`[Manager调度|evt_xxx]` 这类前缀）——不能进检索式
_NOISE_WORDS = {"manager", "evt", "run", "api", "http", "https", "the", "and", "for", "with", "data"}


def build_literature_query(
    task: str,
    hazard_key: str,
    region: str,
    intent: dict,
    user_request: str = "",
) -> str:
    """把"这次要研究什么"变成一组**英文检索词**（可复核，不做语义扩写）。

    · 灾种：固定映射；
    · 触发因素：只映射认得的词，认不出就不加（不猜、不硬翻）；
    · 区域：只映射上表里的地名，认不出就不加；
    · 用户原文里的英文词（如 Davos、SLF）：保留，用于跨区域参考检索。
      **优先用用户原话**——调度器拼的任务描述里带 `[Manager调度|evt_…]` 这类前缀，
      直接用会把噪声词带进检索式（实测把结果带偏）。
    """
    import re

    source_text = user_request or task
    terms = [_HAZARD_EN.get(hazard_key, hazard_key)]
    for trigger in (intent or {}).get("triggers") or []:
        mapped = _TRIGGER_EN.get(str(trigger).strip())
        if mapped and mapped not in terms:
            terms.append(mapped)
    # 地名同时扫描"研究区"与"任务文本"（跨区域参考常写在任务里，如"参考达沃斯案例"）
    place_text = f"{region or ''} {source_text or ''}"
    for zh, en in _REGION_EN:
        if zh in place_text and en not in terms:
            terms.append(en)
        if len(terms) >= 4:  # 检索词别太长，否则精确过滤会把结果压到 0
            break
    known = {term.lower() for term in terms}
    for word in re.findall(r"[A-Za-z][A-Za-z\-]{2,}", str(source_text or ""))[:4]:
        if word.lower() in _NOISE_WORDS or word.lower() in known:
            continue
        terms.append(word)
        known.add(word.lower())
    return " ".join(term for term in terms if term).strip()


def _search_literature(task: str, hazard_key: str, region: str, intent: dict, user_request: str = "") -> dict:
    """按研究内容/灾种/区域拼检索词并检索外部文献；失败如实返回，不编造。"""
    try:
        from aegis.agents.hazards.research_agent.literature import search_literature

        query = build_literature_query(task, hazard_key, region, intent, user_request)
        return dict(search_literature(query, limit=6, verify_limit=2))
    except Exception as exc:  # 检索腿异常不得让研究腿崩掉，但要如实记不可用
        return {
            "enabled": True,
            "available": False,
            "records": [],
            "sources": [],
            "notes": [f"文献检索异常：{type(exc).__name__}: {exc}"],
            "scope": "reference_only",
        }


def run_research_agent(
    task: str = "",
    hazard_type: str = "",
    region: str = "",
    data_result: dict | None = None,
    research_intent: dict | None = None,
    user_request: str = "",
) -> dict:
    """执行一次专业研究检索，返回四类分开的证据包。"""
    key = normalize_hazard_type(hazard_type)
    if not key or key not in SUPPORTED_HAZARDS:
        raise UnsupportedHazardError(f"灾种『{hazard_type}』不在项目注册表的五类之内")

    data_result = data_result or {}
    historical = data_result.get("historical_evidence") or {}
    intent = dict(research_intent or {})
    # 用户原话优先用于文献检索词（调度描述带噪声前缀，不适合直接检索）
    if user_request:
        intent["user_request"] = user_request
    gaps: list[str] = []
    notes: list[str] = []

    # ---------- 1) 本地证据 ----------
    region_scope = historical.get("region_scope") or {}
    scope_mode = str(region_scope.get("mode") or "unspecified")
    case_count = int(historical.get("case_count") or 0)
    reference_cases = list(historical.get("reference_cases") or [])[:8]
    if scope_mode != "spatial":
        gaps.append(f"历史案例的区域口径是『{scope_mode}』，不是空间过滤后的研究区口径，因此不能当作本地史实")
    if case_count <= 0:
        gaps.append("研究区内没有检索到同类历史案例（不等于该区域不会发生）")
    local_evidence = {
        "available": case_count > 0 and scope_mode == "spatial",
        "case_count": case_count,
        "region_scope": region_scope,
        "time_span": historical.get("time_span") or {},
        "cases": reference_cases,
        "note": "本地证据 = 研究区内的历史案例；区域口径不是 spatial 时不得当本地史实。",
    }

    # ---------- 2) 跨区参考 ----------
    analogs: list[dict] = []
    relabelled = 0
    for item in list(historical.get("cross_region_analogs") or [])[:10]:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        # 跨区参考逐条打标：上游若把某条标成本地（或没标），这里一律按跨区处理。
        # "跨区当本地"是产品明令禁止的一类错误，宁可标严，不可放水。
        if entry.get("is_local") is not False:
            relabelled += 1
        entry["is_local"] = False
        analogs.append(entry)
    if relabelled:
        notes.append(f"有 {relabelled} 条跨区候选的上游标记不是 is_local=false，已按跨区参考重新标注")
    cross_region = {
        "available": bool(analogs),
        "cases": analogs,
        "note": "跨区参考：仅供机理对照，不计入本区案例数、不参与风险定级、不得作为本地结论。",
    }
    if not analogs:
        notes.append("没有可用的跨区域相似案例（本区条件不足或候选池为空）")

    # ---------- 3)/4) 学术依据与未核实 ----------
    try:
        entries = _kb_entries(key)
    except Exception as exc:  # 知识库读取失败如实记录，不编造
        entries = []
        gaps.append(f"知识库读取失败：{type(exc).__name__}: {exc}")
    academic, unverified = _split_kb(entries)
    if not academic:
        gaps.append("知识库中没有该灾种已核验的学术/标准条目")
    if unverified:
        notes.append(f"知识库中有 {len(unverified)} 条未核验条目，只作线索、不作依据")

    criteria = _criteria_for_hazard(key)
    if not criteria:
        gaps.append("该灾种没有登记可用的文献判据")

    # ---------- 外部文献检索（阶段 19 / P5） ----------
    # 与研究区证据**分开**：文献一律 scope=reference_only，跨区域研究只能作参考。
    study = None
    if intent.get("study_kind"):
        from aegis.agents.hazards.research_agent.studies import analyze

        study = analyze(intent["study_kind"], key, region, data_result)
        literature = {"enabled": False, "available": False, "records": [], "notes": ["离线专题未调用外部文献服务。"]}
    else:
        literature = _search_literature(task, key, region, intent, str((intent or {}).get("user_request") or ""))
    if not study and literature.get("enabled") is False:
        gaps.append("当前运行环境没有文献检索能力，未启用外部检索。")
    elif not study and not literature.get("available"):
        gaps.append(f"外部文献检索未取得结果：{'；'.join(literature.get('notes') or []) or '不可用'}")

    status = "success" if (local_evidence["available"] or academic or criteria) else "partial"
    return {
        **({"study": study} if study else {}),
        "status": status,
        "hazard_type": key,
        "region": region,
        "research_intent": intent,
        "evidence_classes": {
            "local": local_evidence,
            "cross_region": cross_region,
            "academic": {"entries": academic, "count": len(academic)},
            "unverified": {"entries": unverified, "count": len(unverified)},
            # 外部文献（OpenAlex 主检索 + Crossref 按 DOI 校验）；scope=reference_only
            "literature": literature,
            **(
                {
                    "local_literature": {
                        "scope": "reference_only",
                        "status": study.get("citation_status", "unavailable"),
                        "records": study.get("citations", []),
                        "note": study.get("citation_note", ""),
                    }
                }
                if study
                else {}
            ),
        },
        "criteria": criteria,
        "mechanisms": _mechanisms(key),
        "gaps": gaps,
        "notes": notes,
        "is_mock": False,
        "method": "deterministic_retrieval",
        "note": "本腿为确定性检索，未调用大模型；四类证据分开呈现，跨区参考不得当本地结论。",
    }


__all__ = ["run_research_agent"]
