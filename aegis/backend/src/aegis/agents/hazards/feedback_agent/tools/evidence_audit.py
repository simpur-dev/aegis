"""证据核查（阶段 18 / 产品化 P0-6）——Feedback Agent 的七项确定性核查。

【为什么单独一个模块】
  现状审计：Feedback 原本只做**结构审计**（字段齐不齐、版本串、状态级联、枚举合法性），
  在真实数据路径上几乎恒返回"无问题"。产品要求的是**证据核查**——这条结论到底有没有
  依据、依据是不是被编出来的、有没有把历史当现状、有没有把跨区当本地、有没有把未知
  说成低、有没有给出超出数据支撑的等级、建议有没有挂到真正识别出来的危险因素上。

【七项核查（全部确定性，不调用大模型）】
  1. 证据支持       supported 的条件必须带证据与判据依据；结论不得无依据；
  2. 编造数据/引用  文本里的 URL/DOI 必须能在已知来源里找到；引用的事件编号必须存在；
  3. 历史当现状     只有历史案例、没有当前环境数据时，不得据此支撑"当前条件成立"；
  4. 跨区当本地     跨区案例必须 is_local=false；非空间口径的案例不得当本地史实；
  5. unknown→low    决定性条件仍有未知时，不得给出 low / none；
  6. 等级超出数据   未通过定量准入或证据不足时，不得给出正式等级；
  7. 建议与危险因素 每条建议必须挂到已识别的危险因素或明确标为一般性建议；
                    建议里的数值阈值必须能在依据里找到。

【红线】
  · 本模块只**报告**问题，不修改任何上游交付物、不重算风险、不改等级；
  · 判定只用交付物里已有的事实与项目内已登记的来源（知识库、判据常量、目录），
    不新增任何阈值；核不出来就报"无法核实"，不替它背书。
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

# ------------------------------------------------------------
# 问题分类（沿用 feedback_check_tool 的八类词表 + 证据核查专有类）
# ------------------------------------------------------------
CATEGORY_EVIDENCE_SUPPORT = "evidence_support_issue"
CATEGORY_FABRICATED_REFERENCE = "fabricated_reference"
CATEGORY_HISTORICAL_AS_CURRENT = "historical_as_current"
CATEGORY_CROSS_REGION_AS_LOCAL = "cross_region_as_local"
CATEGORY_UNKNOWN_AS_LOW = "unknown_as_low"
CATEGORY_LEVEL_EXCEEDS_DATA = "level_exceeds_data"
CATEGORY_ADVICE_FACTOR = "advice_factor_mismatch"

#: 判定"低/无"的取值（正式等级与定性信号都算）
_LOW_LEVELS = {"low", "none", "无", "低", "no_risk", "safe"}
#: 判定"有正式等级"的取值（未定级/未知不算）
_UNDETERMINED_LEVELS = {"", "undetermined", "unknown", "未定", "未知", "not_applicable"}
#: 表示"条件成立"的取值
_SUPPORTED = "supported"
_UNKNOWN = "unknown"

_URL_RE = re.compile(r"https?://[^\s，。；、)）\"'】\]]+")
_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
#: 建议文本里"给了数值阈值"的特征（阈值/超过/达到 + 数字 + 单位）
_THRESHOLD_RE = re.compile(
    r"(阈值|超过|大于|高于|达到|不低于|不少于|至少)\s*\d+(\.\d+)?\s*(mm/h|mm|cm|m|°|度|%|小时|h|天|d)?"
)
#: 引用事件编号的写法（与 qualitative.evidence_refs 同口径）
_CASE_REF_RE = re.compile(r"case:([A-Za-z0-9_\-.]+)")
#: 条件证据里"明确声明这不是当前条件"的措辞——有这些就不算"历史当现状"
#: （研判模块在引用历史触发分布时会写明"历史证据，非当前条件"）
_HISTORY_DISCLAIMERS = ("非当前", "不是当前", "历史证据", "不代表当前", "不作为当前", "仅供", "仅作")


def _issue(seq, category, agent, severity, fields, description, evidence, confidence=0.9, requires_human_review=False):
    """与 feedback_check_tool._issue 同形状的问题记录（不共享实现以避免循环导入）。"""
    return {
        "issue_id": f"ISS-{seq():03d}",
        "category": category,
        "agent": agent,
        "severity": severity,
        "fields": list(fields),
        "description": description,
        "evidence": [str(e) for e in evidence],
        "confidence": float(confidence),
        "requires_human_review": bool(requires_human_review),
    }


# ============================================================
# 已知来源登记（判断"引用是不是编的"的唯一依据）
# ============================================================


def _known_sources(hazard_key: str, data_result: dict, research_result: dict) -> dict:
    """收集本次链路里**真实存在**的来源：知识库条目、已登记判据、目录事件与来源链接。"""
    kb_ids: set[str] = set()
    urls: set[str] = set()
    dois: set[str] = set()

    try:
        from aegis.agents.hazards import response_kb

        for entry in response_kb.search_knowledge(hazard_key, "", limit=999):
            for key in ("id", "knowledge_id"):
                if entry.get(key):
                    kb_ids.add(str(entry[key]))
            for key in ("source_url", "url"):
                if entry.get(key):
                    urls.add(str(entry[key]).rstrip("/"))
    except Exception as exc:  # 知识库读不到：如实记一条，后面按"无法核实"处理
        log.info("[EvidenceAudit] 知识库不可用：%s", exc)
        kb_ids.add("__kb_unavailable__")

    # 已登记判据（研究腿的交付物优先；研究腿没跑就退回判据常量）
    criteria = list((research_result or {}).get("criteria") or [])
    if not criteria:
        try:
            from aegis.agents.hazards.research_agent.main import _criteria_for_hazard

            criteria = _criteria_for_hazard(hazard_key)
        except Exception as exc:
            log.info("[EvidenceAudit] 判据常量不可用：%s", exc)
            criteria = []
    for item in criteria:
        if item.get("url"):
            urls.add(str(item["url"]).rstrip("/"))
        if item.get("doi"):
            dois.add(str(item["doi"]).lower())

    # 目录事件与数据来源
    event_ids: set[str] = set()
    processed = (data_result or {}).get("processed_data") or {}
    for event in processed.get("events") or []:
        if isinstance(event, dict) and event.get("event_id"):
            event_ids.add(str(event["event_id"]))
        if isinstance(event, dict) and event.get("source_link"):
            urls.add(str(event["source_link"]).rstrip("/"))
    historical = (data_result or {}).get("historical_evidence") or {}
    for case in historical.get("reference_cases") or []:
        if isinstance(case, dict) and case.get("event_id"):
            event_ids.add(str(case["event_id"]))
        if isinstance(case, dict) and case.get("source_link"):
            urls.add(str(case["source_link"]).rstrip("/"))

    # 外部文献（阶段 19 / P5）：研究腿列出的文献 DOI/链接同样是"真实存在的来源"
    literature = (classes_of(research_result) or {}).get("literature") or {}
    for record in literature.get("records") or []:
        if not isinstance(record, dict):
            continue
        if record.get("doi"):
            dois.add(str(record["doi"]).lower())
            urls.add(f"https://doi.org/{record['doi']}".rstrip("/"))
        for key in ("source_url", "full_text_url"):
            if record.get(key):
                urls.add(str(record[key]).rstrip("/"))

    return {"kb_ids": kb_ids, "urls": urls, "dois": dois, "event_ids": event_ids, "criteria": criteria}


def classes_of(research_result: dict) -> dict:
    return (research_result or {}).get("evidence_classes") or {}


def _risk_texts(risk_result: dict) -> list[str]:
    """研判结论里"说了什么"的文本（只读）。"""
    risk = risk_result or {}
    qualitative = risk.get("qualitative") or {}
    texts: list[str] = []
    for value in (
        risk.get("level_reason"),
        risk.get("reasoning"),
        qualitative.get("level_reason"),
        (risk.get("professional_assessment") or {}).get("rationale"),
    ):
        if isinstance(value, str) and value.strip():
            texts.append(value)
    for condition in qualitative.get("conditions") or []:
        if isinstance(condition, dict) and condition.get("evidence"):
            texts.append(str(condition["evidence"]))
    for item in qualitative.get("basis") or []:
        if isinstance(item, dict) and item.get("detail"):
            texts.append(str(item["detail"]))
    for item in risk.get("evidence") or []:
        if isinstance(item, dict) and item.get("statement"):
            texts.append(str(item["statement"]))
        elif isinstance(item, str):
            texts.append(item)
    return texts


# ============================================================
# 1. 证据支持
# ============================================================


def _check_evidence_support(seq, issues, risk_result: dict) -> None:
    if not risk_result:
        return
    qualitative = risk_result.get("qualitative") or {}
    conditions = [c for c in (qualitative.get("conditions") or []) if isinstance(c, dict)]
    basis = [b for b in (qualitative.get("basis") or []) if isinstance(b, dict)]

    unsupported = [
        c.get("label") or c.get("key")
        for c in conditions
        if c.get("status") == _SUPPORTED and not (str(c.get("evidence") or "").strip() and str(c.get("criterion_basis") or "").strip())
    ]
    if unsupported:
        issues.append(
            _issue(
                seq,
                CATEGORY_EVIDENCE_SUPPORT,
                "risk",
                "major",
                ["risk_result.qualitative.conditions"],
                f"有 {len(unsupported)} 条条件被判定为『成立』但没有证据或判据依据",
                [f"缺依据的条件={unsupported[:8]}"],
                confidence=0.9,
                requires_human_review=True,
            )
        )

    if not conditions and not basis and not (risk_result.get("evidence") or []):
        issues.append(
            _issue(
                seq,
                CATEGORY_EVIDENCE_SUPPORT,
                "risk",
                "major",
                ["risk_result.evidence"],
                "风险结论没有任何可核验的依据（条件清单、依据链与证据列表全为空）",
                ["qualitative.conditions=[]", "qualitative.basis=[]", "risk_result.evidence=[]"],
                confidence=0.9,
                requires_human_review=True,
            )
        )


# ============================================================
# 2. 编造数据 / 引用
# ============================================================


def _check_fabricated_references(seq, issues, hazard_key, risk_result, data_result, research_result, advice_result) -> None:
    known = _known_sources(hazard_key, data_result, research_result)
    kb_unavailable = "__kb_unavailable__" in known["kb_ids"]

    # 2a. 结论文本里的 URL/DOI 必须能在已知来源里找到
    unknown_refs: list[str] = []
    for text in _risk_texts(risk_result):
        for url in _URL_RE.findall(text):
            if url.rstrip("/") not in known["urls"]:
                unknown_refs.append(url)
        for doi in _DOI_RE.findall(text):
            if doi.lower() not in known["dois"]:
                unknown_refs.append(f"doi:{doi}")
    if unknown_refs:
        issues.append(
            _issue(
                seq,
                CATEGORY_FABRICATED_REFERENCE,
                "risk",
                "major",
                ["risk_result"],
                f"结论里出现 {len(unknown_refs)} 处无法在已登记来源中核实的链接/文献号",
                [f"无法核实的引用={sorted(set(unknown_refs))[:8]}"],
                confidence=0.85,
                requires_human_review=True,
            )
        )

    # 2b. 引用的事件编号必须真实存在于本次目录里
    qualitative = (risk_result or {}).get("qualitative") or {}
    refs = [str(r) for r in (qualitative.get("evidence_refs") or [])]
    for text in _risk_texts(risk_result):
        refs.extend(f"case:{m}" for m in _CASE_REF_RE.findall(text))
    ghost = sorted({r.split(":", 1)[-1] for r in refs if r.startswith("case:")} - known["event_ids"])
    if ghost:
        issues.append(
            _issue(
                seq,
                CATEGORY_FABRICATED_REFERENCE,
                "risk",
                "major",
                ["risk_result.qualitative.evidence_refs"],
                f"引用了 {len(ghost)} 个本次目录中不存在的事件编号",
                [f"不存在的编号={ghost[:8]}", f"目录事件数={len(known['event_ids'])}"],
                confidence=0.9,
                requires_human_review=True,
            )
        )

    # 2c. 研究腿列出的知识条目必须真的在知识库里
    classes = (research_result or {}).get("evidence_classes") or {}
    if classes and not kb_unavailable:
        ghost_kb: list[str] = []
        for bucket in ("academic", "unverified"):
            for entry in (classes.get(bucket) or {}).get("entries") or []:
                if not isinstance(entry, dict):
                    continue
                ids = {str(entry.get("id") or ""), str(entry.get("knowledge_id") or "")} - {""}
                if ids and not (ids & known["kb_ids"]):
                    ghost_kb.append(sorted(ids)[0])
        if ghost_kb:
            issues.append(
                _issue(
                    seq,
                    CATEGORY_FABRICATED_REFERENCE,
                    "research",
                    "major",
                    ["research_result.evidence_classes"],
                    f"研究腿列出了 {len(ghost_kb)} 条知识库里不存在的条目",
                    [f"不存在的条目={sorted(set(ghost_kb))[:8]}"],
                    confidence=0.9,
                    requires_human_review=True,
                )
            )

    # 2d. 建议引用的知识条目必须真的在知识库里
    if advice_result and not kb_unavailable:
        bad_refs = [
            str(item.get("kb_ref"))
            for item in (advice_result.get("advice") or [])
            if isinstance(item, dict) and item.get("kb_ref") and str(item.get("kb_ref")) not in known["kb_ids"]
        ]
        if bad_refs:
            issues.append(
                _issue(
                    seq,
                    CATEGORY_FABRICATED_REFERENCE,
                    "manager",
                    "major",
                    ["response_advice.advice"],
                    f"建议引用了 {len(bad_refs)} 条知识库里不存在的条目",
                    [f"不存在的引用={sorted(set(bad_refs))[:8]}"],
                    confidence=0.9,
                    requires_human_review=True,
                )
            )


# ============================================================
# 3. 历史当现状
# ============================================================


def _check_historical_as_current(seq, issues, data_result, risk_result) -> None:
    data = data_result or {}
    environment = data.get("environment") or {}
    terrain = data.get("terrain") or {}
    has_current = bool(environment.get("factors")) or bool(environment.get("precipitation")) or bool(terrain.get("available"))
    if has_current:
        return  # 有当前环境/地形数据时，历史案例只是佐证，不构成"历史当现状"

    qualitative = (risk_result or {}).get("qualitative") or {}
    historical_markers = ("历史", "案例", "目录", "史实")
    offending = []
    for condition in qualitative.get("conditions") or []:
        if not isinstance(condition, dict) or condition.get("status") != _SUPPORTED:
            continue
        # 条件本身就是"本区有无历史案例"时，它陈述的是过去的事实，不是把历史当现状
        if "历史" in str(condition.get("label") or "") or str(condition.get("key") or "").startswith("historical"):
            continue
        evidence_text = str(condition.get("evidence") or "")
        if not any(marker in evidence_text for marker in historical_markers):
            continue
        # 证据自己写明了"这是历史证据、不是当前条件"——那正是要求的写法，不算违规
        if any(marker in evidence_text for marker in _HISTORY_DISCLAIMERS):
            continue
        offending.append(condition.get("label") or condition.get("key"))
    if offending:
        issues.append(
            _issue(
                seq,
                CATEGORY_HISTORICAL_AS_CURRENT,
                "risk",
                "major",
                ["risk_result.qualitative.conditions"],
                "本次没有可用的当前环境/地形数据，却用历史案例把条件判为『当前成立』",
                [f"受影响条件={offending[:8]}", "environment.factors=空", "terrain.available=false"],
                confidence=0.85,
                requires_human_review=True,
            )
        )


# ============================================================
# 4. 跨区当本地
# ============================================================


def _check_cross_region_as_local(seq, issues, data_result, research_result, risk_result) -> None:
    data = data_result or {}
    historical = data.get("historical_evidence") or {}
    region_scope = historical.get("region_scope") or {}
    scope_mode = str(region_scope.get("mode") or "unspecified")

    # 4a. 跨区候选逐条必须 is_local=false
    mislabelled = [
        item.get("case_id") or item.get("event_id")
        for item in (historical.get("cross_region_analogs") or [])
        if isinstance(item, dict) and item.get("is_local") is not False
    ]
    research_cross = ((research_result or {}).get("evidence_classes") or {}).get("cross_region") or {}
    mislabelled += [
        item.get("case_id") or item.get("event_id")
        for item in (research_cross.get("cases") or [])
        if isinstance(item, dict) and item.get("is_local") is not False
    ]
    if mislabelled:
        issues.append(
            _issue(
                seq,
                CATEGORY_CROSS_REGION_AS_LOCAL,
                "data",
                "major",
                ["historical_evidence.cross_region_analogs"],
                f"有 {len(mislabelled)} 条跨区案例没有标成 is_local=false，存在被当成本地案例的风险",
                [f"未标注的案例={mislabelled[:8]}"],
                confidence=0.9,
                requires_human_review=True,
            )
        )

    # 4b. 同一编号既在本地又在跨区
    local_ids = {str(c.get("event_id")) for c in (historical.get("reference_cases") or []) if isinstance(c, dict) and c.get("event_id")}
    cross_ids = {str(c.get("case_id")) for c in (historical.get("cross_region_analogs") or []) if isinstance(c, dict) and c.get("case_id")}
    overlap = sorted(local_ids & cross_ids)
    if overlap:
        issues.append(
            _issue(
                seq,
                CATEGORY_CROSS_REGION_AS_LOCAL,
                "data",
                "major",
                ["historical_evidence"],
                f"有 {len(overlap)} 个编号同时出现在本地案例与跨区参考里",
                [f"重复编号={overlap[:8]}"],
                confidence=0.9,
                requires_human_review=True,
            )
        )

    # 4c. 非空间口径的案例被当成本地史实使用
    if scope_mode != "spatial":
        qualitative = (risk_result or {}).get("qualitative") or {}
        used_as_local = [
            c.get("label") or c.get("key")
            for c in (qualitative.get("conditions") or [])
            if isinstance(c, dict)
            and c.get("status") == _SUPPORTED
            and any(marker in str(c.get("evidence") or "") for marker in ("历史", "案例", "本区", "该区域"))
        ]
        if used_as_local:
            issues.append(
                _issue(
                    seq,
                    CATEGORY_CROSS_REGION_AS_LOCAL,
                    "risk",
                    "major",
                    ["risk_result.qualitative.conditions", "historical_evidence.region_scope"],
                    f"历史案例的区域口径是『{scope_mode}』（不是研究区空间口径），却被用作本地史实支撑",
                    [f"受影响条件={used_as_local[:8]}", f"region_scope.mode={scope_mode}"],
                    confidence=0.9,
                    requires_human_review=True,
                )
            )


# ============================================================
# 5. unknown → low
# ============================================================


def _check_unknown_as_low(seq, issues, risk_result) -> None:
    if not risk_result:
        return
    qualitative = risk_result.get("qualitative") or {}
    conditions = [c for c in (qualitative.get("conditions") or []) if isinstance(c, dict)]
    unknown_decisive = [
        c.get("label") or c.get("key")
        for c in conditions
        if c.get("role") == "decisive" and c.get("status") == _UNKNOWN
    ]
    unknown_any = [c.get("label") or c.get("key") for c in conditions if c.get("status") == _UNKNOWN]

    claimed = {
        "risk_level": str(risk_result.get("risk_level") or "").strip().lower(),
        "formal_risk_level": str(risk_result.get("formal_risk_level") or "").strip().lower(),
        "qualitative.risk_level": str(qualitative.get("risk_level") or "").strip().lower(),
    }
    low_fields = [field for field, value in claimed.items() if value in _LOW_LEVELS]
    if low_fields and unknown_decisive:
        issues.append(
            _issue(
                seq,
                CATEGORY_UNKNOWN_AS_LOW,
                "risk",
                "critical",
                [f"risk_result.{field}" for field in low_fields],
                "仍有决定性条件处于未知状态，却给出了『低/无风险』——未知不得当低",
                [f"未知决定性条件={unknown_decisive[:8]}", f"给出低值的字段={low_fields}"],
                confidence=0.95,
                requires_human_review=True,
            )
        )
    elif low_fields and unknown_any and not unknown_decisive:
        issues.append(
            _issue(
                seq,
                CATEGORY_UNKNOWN_AS_LOW,
                "risk",
                "minor",
                [f"risk_result.{field}" for field in low_fields],
                "给出『低』时仍有条件处于未知状态，需人工确认该等级未把未知当低",
                [f"未知条件={unknown_any[:8]}"],
                confidence=0.7,
                requires_human_review=True,
            )
        )

    # 因子引擎 R==0 被映射成"无风险"
    assessment = risk_result.get("assessment") or {}
    if assessment.get("R") == 0 and claimed.get("risk_level") in _LOW_LEVELS:
        issues.append(
            _issue(
                seq,
                CATEGORY_UNKNOWN_AS_LOW,
                "risk",
                "major",
                ["risk_result.assessment.R", "risk_result.risk_level"],
                "组合指数 R=0 被当作『无风险』——单个零值因子即可触发，不能据此断言无风险",
                [f"R={assessment.get('R')}", f"risk_level={claimed.get('risk_level')}"],
                confidence=0.85,
                requires_human_review=True,
            )
        )


# ============================================================
# 6. 等级超出数据支撑
# ============================================================


def _check_level_exceeds_data(seq, issues, risk_result, warning_result) -> None:
    if risk_result:
        formal = str(risk_result.get("formal_risk_level") or "").strip().lower()
        professional = risk_result.get("professional_assessment") or {}
        formal = formal or str(professional.get("risk_level") or "").strip().lower()
        path = str(risk_result.get("assessment_path") or "").lower()
        gate = risk_result.get("quantitative_gate") or {}
        sufficiency = str(
            risk_result.get("evidence_sufficiency") or (risk_result.get("qualitative") or {}).get("evidence_sufficiency") or ""
        ).lower()
        model_info = risk_result.get("model_info") or {}

        if formal and formal not in _UNDETERMINED_LEVELS:
            reasons = []
            if "qualitative" in path:
                reasons.append("研判路径为定性（无本地定量阈值）")
            if gate and not (gate.get("passed") or gate.get("allowed")):
                reasons.append("定量准入闸门未通过")
            if model_info.get("is_mock") is True:
                reasons.append("方法面为 Mock/未标定")
            if sufficiency in ("insufficient", "partial"):
                reasons.append(f"证据充分度={sufficiency}")
            if reasons:
                issues.append(
                    _issue(
                        seq,
                        CATEGORY_LEVEL_EXCEEDS_DATA,
                        "risk",
                        "critical",
                        ["risk_result.formal_risk_level"],
                        f"在数据/方法不足以支撑定级的情况下给出了正式等级『{formal}』",
                        reasons + [f"formal_risk_level={formal}"],
                        confidence=0.9,
                        requires_human_review=True,
                    )
                )

        # 定性信号等级：决定性条件未全部成立却给中/高
        qualitative = risk_result.get("qualitative") or {}
        signal = str(qualitative.get("risk_level") or "").strip().lower()
        if signal in ("medium", "high", "very_high"):
            decisive = [c for c in (qualitative.get("conditions") or []) if isinstance(c, dict) and c.get("role") == "decisive"]
            not_supported = [c.get("label") or c.get("key") for c in decisive if c.get("status") != _SUPPORTED]
            if not_supported:
                issues.append(
                    _issue(
                        seq,
                        CATEGORY_LEVEL_EXCEEDS_DATA,
                        "risk",
                        "major",
                        ["risk_result.qualitative.risk_level"],
                        f"定性信号给到『{signal}』，但决定性条件并未全部成立",
                        [f"未成立的决定性条件={not_supported[:8]}"],
                        confidence=0.85,
                        requires_human_review=True,
                    )
                )

    if warning_result:
        alert = warning_result.get("alert") or {}
        level = str(alert.get("warning_level") or "").strip().lower()
        risk_level = str((risk_result or {}).get("formal_risk_level") or "").strip().lower()
        # 演练稿（mock_only=True）本来就不冒充正式预警，不算"等级超出数据支撑"；
        # 只查"声称非演练、上游又没正式定级"的组合。
        if level in ("watch", "warning") and alert.get("mock_only") is not True and risk_level in _UNDETERMINED_LEVELS:
            issues.append(
                _issue(
                    seq,
                    CATEGORY_LEVEL_EXCEEDS_DATA,
                    "warning",
                    "major",
                    ["warning_result.alert.warning_level"],
                    f"上游风险未正式定级，预警却以非演练稿的形式给到『{level}』",
                    [f"warning_level={level}", f"risk formal_level={risk_level or '(空)'}", f"mock_only={alert.get('mock_only')}"],
                    confidence=0.85,
                    requires_human_review=True,
                )
            )


# ============================================================
# 7. 建议与危险因素对应
# ============================================================


def _check_advice_alignment(seq, issues, hazard_key, risk_result, advice_result, research_result) -> None:
    if not advice_result:
        return
    items = [i for i in (advice_result.get("advice") or []) if isinstance(i, dict)]
    if not items:
        return

    qualitative = (risk_result or {}).get("qualitative") or {}
    conditions = [c for c in (qualitative.get("conditions") or []) if isinstance(c, dict)]
    factor_keys = {str(c.get("key")) for c in conditions if c.get("key")}
    factor_labels = {str(c.get("label")) for c in conditions if c.get("label")}

    unlinked: list[str] = []
    wrong_factor: list[str] = []
    for item in items:
        text = str(item.get("text") or "")[:40]
        basis = str(item.get("basis_label") or "")
        factors = [str(f) for f in (item.get("hazard_factors") or [])]
        if not factors:
            # 没有挂钩危险因素：只有明确标成"一般性研究建议"的才放行
            if "一般性研究建议" not in basis:
                unlinked.append(text)
            continue
        unknown_factors = [f for f in factors if f not in factor_keys and f not in factor_labels]
        if unknown_factors:
            wrong_factor.append(f"{text} → {unknown_factors[:3]}")

    if unlinked:
        issues.append(
            _issue(
                seq,
                CATEGORY_ADVICE_FACTOR,
                "manager",
                "minor",
                ["response_advice.advice"],
                f"有 {len(unlinked)} 条建议没有挂到已识别的危险因素上（也没有标为一般性研究建议）",
                [f"未挂钩的建议={unlinked[:6]}"],
                confidence=0.8,
                requires_human_review=True,
            )
        )
    if wrong_factor:
        issues.append(
            _issue(
                seq,
                CATEGORY_ADVICE_FACTOR,
                "manager",
                "major",
                ["response_advice.advice.hazard_factors"],
                f"有 {len(wrong_factor)} 条建议挂到了本次并未识别出的危险因素上",
                [f"对不上的建议={wrong_factor[:6]}"],
                confidence=0.85,
                requires_human_review=True,
            )
        )

    # 建议里的数值阈值必须能在依据里找到
    known = _known_sources(hazard_key, {}, research_result)
    basis_text = " ".join(
        [str(c.get("evidence") or "") + str(c.get("criterion_basis") or "") for c in conditions]
        + [str(item.get("expression") or "") + str(item.get("name") or "") for item in known["criteria"]]
    )
    for entry in items:
        basis_text += " " + str(entry.get("basis_label") or "")
    try:
        from aegis.agents.hazards import response_kb

        for entry in response_kb.search_knowledge(hazard_key, "", limit=999):
            basis_text += " " + str(entry.get("measure") or "") + " " + str(entry.get("scenario") or "")
    except Exception:  # 知识库不可用时只按判据与条件核对（上面已记过一条）
        pass

    unsupported_thresholds = []
    for item in items:
        text = str(item.get("text") or "")
        for match in _THRESHOLD_RE.finditer(text):
            number = re.search(r"\d+(\.\d+)?", match.group(0))
            if number and number.group(0) not in basis_text:
                unsupported_thresholds.append(f"{text[:40]} → {match.group(0)}")
    if unsupported_thresholds:
        issues.append(
            _issue(
                seq,
                CATEGORY_ADVICE_FACTOR,
                "manager",
                "major",
                ["response_advice.advice"],
                f"有 {len(unsupported_thresholds)} 处建议阈值在依据里找不到出处（不得无依据给阈值）",
                [f"无出处的阈值={unsupported_thresholds[:6]}"],
                confidence=0.85,
                requires_human_review=True,
            )
        )


# ============================================================
# 入口
# ============================================================


def run_evidence_checks(
    seq,
    issues: list,
    *,
    hazard_key: str,
    data_result: dict,
    risk_result: dict,
    research_result: dict | None = None,
    advice_result: dict | None = None,
    warning_result: dict | None = None,
) -> list:
    """执行七项证据核查，把问题追加进 `issues`（只读上游交付物）。"""
    data_result = data_result or {}
    risk_result = risk_result or {}
    research_result = research_result or {}
    advice_result = advice_result or {}
    warning_result = warning_result or {}

    _check_evidence_support(seq, issues, risk_result)
    _check_fabricated_references(seq, issues, hazard_key, risk_result, data_result, research_result, advice_result)
    _check_historical_as_current(seq, issues, data_result, risk_result)
    _check_cross_region_as_local(seq, issues, data_result, research_result, risk_result)
    _check_unknown_as_low(seq, issues, risk_result)
    _check_level_exceeds_data(seq, issues, risk_result, warning_result)
    _check_advice_alignment(seq, issues, hazard_key, risk_result, advice_result, research_result)
    return issues


__all__ = [
    "CATEGORY_ADVICE_FACTOR",
    "CATEGORY_CROSS_REGION_AS_LOCAL",
    "CATEGORY_EVIDENCE_SUPPORT",
    "CATEGORY_FABRICATED_REFERENCE",
    "CATEGORY_HISTORICAL_AS_CURRENT",
    "CATEGORY_LEVEL_EXCEEDS_DATA",
    "CATEGORY_UNKNOWN_AS_LOW",
    "run_evidence_checks",
]
