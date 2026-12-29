"""研究性风险提示与防范建议（正式等级未定时使用）。

输入：真实历史/降雨/DEM/重点区域/Risk 专业评价/Simulation 情景。
知识：`response_kb.search_knowledge`（带来源、适用条件、核验状态）。

红线：
1. 不生成正式预警等级；`official_warning_level=None`；
2. 不把候选沟道/陡坡说成已确认危险区；
3. 不编造居民点/道路名称、撤离路线、降雨阈值、行政指令；
4. 每条建议必须带知识库 id 与来源；没有依据就不生成。
"""

from __future__ import annotations

from datetime import UTC, datetime

from aegis.agents.hazards.response_kb import as_reference, kb_version, search_knowledge
from aegis.agents.hazards.warning_agent.state import WarningAgentState

_FORBIDDEN = (
    "红色预警",
    "橙色预警",
    "黄色预警",
    "蓝色预警",
    "一级预警",
    "二级预警",
    "三级预警",
    "四级预警",
    "立即撤离",
    "紧急撤离",
    "强制转移",
    "封闭道路",
    "封路",
    "禁止通行",
    "疏散命令",
)


def _evidence_pack(data_result: dict, risk_result: dict, simulation_result: dict) -> dict:
    historical = data_result.get("historical_evidence") or {}
    environment = data_result.get("environment") or {}
    precip = environment.get("precipitation") or {}
    zones = data_result.get("danger_zones") or {}
    terrain = data_result.get("terrain") or {}
    professional = risk_result.get("professional_assessment") or {}
    sim_scenarios = simulation_result.get("scenario_definitions") or []
    return {
        "historical": {
            "case_count": historical.get("case_count", 0),
            "trigger_profile": historical.get("trigger_profile") or {},
            "reference_case_ids": [c.get("event_id") for c in (historical.get("reference_cases") or []) if c.get("event_id")][:8],
            "matched_trigger_events": historical.get("matched_trigger_events", 0),
        },
        "environment": {
            "available": bool(precip),
            "sum_24h_mm": precip.get("sum_24h_mm"),
            "sum_window_mm": precip.get("sum_window_mm"),
            "window_hours": precip.get("window_hours"),
            "complete": precip.get("complete"),
            "data_kind": precip.get("data_kind"),
            "is_observation": precip.get("is_observation"),
            "source_url": precip.get("source_url"),
        },
        "spatial": {
            "available": bool(zones.get("available")),
            "counts": zones.get("zone_counts") or {},
            "top_zones": [
                {
                    "area_id": z.get("area_id"),
                    "category": z.get("category"),
                    "method": z.get("identification_method"),
                    "center": z.get("center_coordinates"),
                }
                for z in (zones.get("zones") or [])[:5]
            ],
        },
        "terrain": {
            "available": bool(terrain.get("available")),
            "elevation": (terrain.get("elevation_statistics") or {}).get("elevation_m") or {},
            "slope_mean": ((terrain.get("terrain_features") or {}).get("slope") or {}).get("mean_deg"),
        },
        "simulation": {
            "mode": simulation_result.get("simulation_mode", ""),
            "status": simulation_result.get("simulation_status", ""),
            "scenarios": [{"id": s.get("scenario_id"), "title": s.get("title"), "premise": s.get("premise")} for s in sim_scenarios],
            "numeric_outputs": (simulation_result.get("simulation_outputs") or {}).get("numeric_outputs"),
        },
        "professional": {
            "risk_level": professional.get("risk_level", "undetermined"),
            "missing_data": list(professional.get("missing_data") or []),
            "indicator_coverage": professional.get("indicator_coverage") or {},
        },
    }


def _advice_text(entry: dict, evidence: dict) -> tuple[str, list[str]]:
    facts: list[str] = []
    text = str(entry.get("measure") or "").strip()
    zones = evidence["spatial"]
    if zones["top_zones"]:
        ids = "、".join(str(z["area_id"]) for z in zones["top_zones"][:3])
        facts.append(f"重点区域候选：{ids}（地形筛选，未现场确认）")
    rain = evidence["environment"]
    if rain["available"]:
        facts.append(
            f"当前降雨窗口 {rain['window_hours']}h 累计 {rain['sum_window_mm']} mm"
            f"（覆盖{'完整' if rain['complete'] else '不完整'}，模型回算）"
        )
    sim = evidence["simulation"]
    if sim["scenarios"]:
        facts.append("情景推演：" + "、".join(str(s["title"]) for s in sim["scenarios"][:3]) + "（定性，不是数值模拟）")
    hist = evidence["historical"]
    if hist["case_count"]:
        facts.append(f"本区历史案例 {hist['case_count']} 条")
    if facts:
        text = text + " 结合本区域证据：" + "；".join(facts) + "。"
    return text, facts


def collect_enrichment(state: WarningAgentState) -> dict:
    """汇总真实证据与知识库匹配，供正式路径与研究性路径共用。"""
    hazard = str(state.get("hazard_type") or "")
    data_result = state.get("data_result") or {}
    risk_result = state.get("risk_result") or {}
    simulation_result = state.get("simulation_result") or {}
    intent = data_result.get("research_intent") or {}
    region = str(data_result.get("region") or risk_result.get("region") or "")
    evidence = _evidence_pack(data_result, risk_result, simulation_result)

    query_parts = [
        str(region),
        str(intent.get("focus") or ""),
        " ".join(map(str, intent.get("triggers") or [])),
        " ".join(str(z["method"]) for z in evidence["spatial"]["top_zones"]),
        " ".join(str(s["title"]) for s in evidence["simulation"]["scenarios"]),
        str(state.get("task") or ""),
    ]
    query = " ".join(part for part in query_parts if part)
    entries = search_knowledge(hazard, query, limit=6)
    matched = [as_reference(e) for e in entries]

    missing = list(evidence["professional"]["missing_data"])
    for item in simulation_result.get("missing_data") or []:
        if item not in missing:
            missing.append(item)
    if not evidence["environment"]["available"]:
        missing.append("current_rainfall")
    missing.append("exposure: 居民点/道路/桥梁未接入")
    if not entries:
        missing.append("knowledge_base: 未检索到适用条目")

    uncertainty = [
        "以上证据不足以判定正式预警等级；不得将其作为正式结论。",
        "重点区域是地形候选，未现场确认；不能据此认定具体村庄/道路处于危险范围。",
        "降雨为模型近期回算，非雨量计实测。",
    ]
    evidence_summary = [
        f"正式风险等级：{evidence['professional']['risk_level']}",
        (
            f"降雨：{evidence['environment']['window_hours']}h 累计 {evidence['environment']['sum_window_mm']} mm，"
            f"覆盖{'完整' if evidence['environment']['complete'] else '不完整'}，来源 Open-Meteo（模型回算）"
            if evidence["environment"]["available"]
            else "降雨：不可用"
        ),
        f"历史案例：{evidence['historical']['case_count']} 条，触发分布 {evidence['historical']['trigger_profile']}",
        f"重点区域：{evidence['spatial']['counts']}（候选，未现场确认）",
        (
            f"模拟：{evidence['simulation']['mode']}，情景 " + "、".join(str(s["title"]) for s in evidence["simulation"]["scenarios"][:3])
            if evidence["simulation"]["scenarios"]
            else "模拟：无可用情景"
        ),
    ]
    return {
        "hazard_type": hazard,
        "region": region,
        "research_focus": str(intent.get("focus") or ""),
        "evidence_summary": evidence_summary,
        "historical_evidence": evidence["historical"],
        "environmental_evidence": evidence["environment"],
        "spatial_evidence": evidence["spatial"],
        "simulation_evidence": evidence["simulation"],
        "matched_knowledge": matched,
        "missing_data": missing,
        "uncertainty": uncertainty,
        "knowledge_query": query,
    }


def build_research_advisory(state: WarningAgentState) -> dict:
    """生成研究性风险提示 + 防范建议（不含正式等级）。"""
    enrichment = collect_enrichment(state)
    matched = enrichment["matched_knowledge"]

    advice: list[dict] = []
    unsupported: list[dict] = []
    evidence = {
        "spatial": enrichment["spatial_evidence"],
        "environment": enrichment["environmental_evidence"],
        "simulation": enrichment["simulation_evidence"],
        "historical": enrichment["historical_evidence"],
    }
    for entry in matched:
        raw_text, facts = _advice_text(entry, evidence)
        hits = [word for word in _FORBIDDEN if word in raw_text]
        if hits:
            unsupported.append({"text": raw_text, "reason": f"含未授权等级/行政指令措辞：{'、'.join(hits)}"})
            continue
        source_type = str(entry.get("source_type") or "")
        if source_type == "general_practice":
            prefix = "一般性研究建议："
        elif source_type == "literature":
            prefix = "依据（文献候选，需本地验证）："
        elif source_type == "international_framework":
            prefix = "依据（国际框架）："
        else:
            prefix = "依据（框架性）："
        advice.append(
            {
                "text": prefix + raw_text,
                "kb_ref": str(entry.get("knowledge_id") or entry.get("id") or ""),
                "source_name": str(entry.get("source_name") or ""),
                "source_type": str(entry.get("source_type") or ""),
                "verification_status": str(entry.get("verification_status") or ""),
                "applicable_conditions": list(entry.get("applicable_conditions") or []),
                "monitoring_indicators": list(entry.get("monitoring_indicators") or []),
                "evidence_basis": facts,
                "limitations": str(entry.get("limitations") or entry.get("note") or ""),
            }
        )

    sources: list[dict] = []
    for entry in matched:
        item = {
            "name": str(entry.get("source_name") or ""),
            "document": str(entry.get("source_document") or entry.get("source_name") or ""),
            "url": str(entry.get("source_url") or ""),
            "type": str(entry.get("source_type") or ""),
            "verification_status": str(entry.get("verification_status") or ""),
        }
        if item not in sources:
            sources.append(item)

    advisory = {
        "warning_type": "research_advisory",
        "official_warning_level": None,
        "warning_status": "draft",
        **enrichment,
        "prevention_advice": advice,
        "advice_sources": sources,
        "unsupported_claims": unsupported,
        "review_status": "draft",
        "review_history": [],
        "is_mock": False,
        "kb_version": kb_version(),
        "knowledge_query": enrichment["knowledge_query"],
        "generated_at": datetime.now(UTC).isoformat(),
        "note": "研究性风险提示（research_advisory）：未经人工审核，不得作为正式预警或行政指令发布。",
        "alert": {
            "alert_status": "research_advisory",
            "is_official": False,
            "warning_level": "none",  # 枚举合法值，表示"无正式预警等级"
            "target_region": enrichment["region"],
            "summary": "正式风险等级未定；以下为基于真实证据与知识库的研究性提示，待人工审核。",
        },
    }
    return advisory


__all__ = ["build_research_advisory", "collect_enrichment"]
