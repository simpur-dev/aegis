"""
finalize_node：汇总已有结果，输出最终任务报告（全确定性；报告润色 LLM 为可选增强）

【task_status 判定（第十二节受控词表）】
  已在前置节点定终态（need_clarification / unsupported_hazard / insufficient_data）
  → 原样保留；
  计划全部完成且无失败无跳过 → completed；
  有完成也有失败/跳过 → partially_completed；
  无任何完成 → failed；
  人工复核标记 → needs_human_review（覆盖前两类"完成"态，问题仍如实呈现）。

【诚实要求】Mock 标识原样透传并显式声明；region/analysis_time 未按参数过滤
  的能力限制必须写入报告；报告只汇总，不新增任何专业结论。
"""

import logging
from datetime import UTC, datetime

from aegis.agents.hazards.manager_agent.report_types import FinalReport
from aegis.agents.hazards.manager_agent.state import (
    AGENT_CN_NAME,
    AGENT_ORDER,
    AGENT_RESULT_KEY,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_INSUFFICIENT_DATA,
    TASK_NEED_CLARIFICATION,
    TASK_NEEDS_HUMAN_REVIEW,
    TASK_PARTIALLY_COMPLETED,
    TASK_UNSUPPORTED_HAZARD,
    ManagerState,
)

log = logging.getLogger("aegis.agents.hazards.manager_agent.nodes.finalize_node")

_TERMINAL_SET = {TASK_NEED_CLARIFICATION, TASK_UNSUPPORTED_HAZARD, TASK_INSUFFICIENT_DATA}


def _unresolved_issues(state: ManagerState) -> list:
    """聚合最终未解决问题清单（Phase 7 可解释性）：仅最终失败环节与最终数据缺口。"""
    issues: list = []
    failed = set(state.get("failed_agents") or [])
    # 仅取每个失败 Agent 的最后一条错误记录（避免瞬时已恢复错误）
    last_by_agent = {}
    for e in state.get("error_history") or []:
        if isinstance(e, dict) and e.get("agent") in failed:
            last_by_agent[e.get("agent")] = e
    for agent, e in last_by_agent.items():
        issues.append({"agent": agent, "type": e.get("error_type", "AGENT_FAILED"), "message": str(e.get("message", ""))[:200]})
    risk = state.get("risk_result") or {}
    qual = risk.get("qualitative") or {}
    for m in risk.get("missing_info") or qual.get("decisive_missing") or []:
        issues.append({"agent": "risk_agent", "type": "MISSING_DATA", "message": str(m)})
    data = state.get("data_result") or {}
    for m in data.get("missing_data") or []:
        issues.append({"agent": "data_agent", "type": "MISSING_DATA", "message": str(m)})
    # 返工没跑出结果、但返工前有一版成功交付物：必须指明成果在哪，
    # 否则报告里既没有当前结果、也没有"曾经成功过"的任何记录。
    for agent, previous in (state.get("superseded_results") or {}).items():
        if not isinstance(previous, dict) or not previous:
            continue
        current = state.get(AGENT_RESULT_KEY.get(agent, ""), {}) or {}
        if current:
            continue  # 返工已产出新结果，旧版只作审计存档
        issues.append(
            {
                "agent": agent,
                "type": "REWORK_RESULT_SUPERSEDED",
                "message": (
                    f"返工未产出新结果（上一版 status={previous.get('status', '')}）；"
                    "返工前的交付物已存档于 final_report.superseded_results，仅供审计，不作为本轮结论"
                ),
            }
        )
    seen = set()
    out = []
    for it in issues:
        key = (it.get("agent", ""), it.get("message", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _superseded_results(state: ManagerState) -> dict:
    """被返工替换下来的上一版交付物（仅供审计与人工复核，不作为本轮结论）。"""
    out: dict = {}
    for agent, previous in (state.get("superseded_results") or {}).items():
        if isinstance(previous, dict) and previous:
            out[agent] = {
                "status": str(previous.get("status") or ""),
                "superseded_by": "feedback_rework",
                "result": previous,
            }
    return out


def _max_feedback_loops() -> int:
    from aegis.agents.hazards.config import MANAGER_MAX_FEEDBACK_LOOPS

    return int(MANAGER_MAX_FEEDBACK_LOOPS)


def _decide_task_status(state: ManagerState) -> str:
    prev = state.get("task_status", "")
    if prev in _TERMINAL_SET:  # 前置节点的终态优先保留
        return prev
    plan = state.get("execution_plan") or []
    completed = state.get("completed_agents") or []
    failed = state.get("failed_agents") or []
    skipped = state.get("skipped_agents") or []
    if plan and all(a in completed for a in plan):
        status = TASK_COMPLETED if not (failed or skipped) else TASK_PARTIALLY_COMPLETED
    elif completed:
        status = TASK_PARTIALLY_COMPLETED
    else:
        status = TASK_FAILED
    if status in (TASK_COMPLETED, TASK_PARTIALLY_COMPLETED) and state.get("human_review_required"):
        status = TASK_NEEDS_HUMAN_REVIEW
    return status


def _mock_disclosure(state: ManagerState) -> dict:
    """Mock / Real 标识透传核验结果（原样引用各交付物自报字段，不加戏）。"""
    data = state.get("data_result") or {}
    proc = data.get("processed_data") or {}
    risk = state.get("risk_result") or {}
    sim = state.get("simulation_result") or {}
    warn = state.get("warning_result") or {}
    return {
        "data_is_mock": proc.get("is_mock"),
        "data_source": proc.get("data_source"),
        "risk_is_mock": (risk.get("model_info") or {}).get("is_mock"),
        "risk_rule_version": (risk.get("model_info") or {}).get("rule_version"),
        "simulation_is_real_prediction": (sim.get("model_info") or {}).get("is_real_prediction"),
        "warning_mock_only": (warn.get("alert") or {}).get("mock_only"),
        "note": "以上标识均透传自各专业 Agent 交付物原值；Mock 结果不是真实地质灾害预测，禁止伪装为真实。",
    }


def _vector_evidence(vectors: dict) -> dict:
    """河网/冰川矢量的证据视图：只保留来源、许可、覆盖范围与读取质量。

    完整探测状态（含逐文件头信息）留在 `data/vectors/status.json`，不在报告里整包透传。
    【红线】矢量只提供空间证据：不据此判断泥石流/冰湖溃决风险，也不把 DEM 低洼区当冰湖。
    """
    if not vectors:
        return {}
    sources = {}
    for key, item in (vectors.get("sources") or {}).items():
        if not isinstance(item, dict):
            continue
        sources[key] = {
            "name": item.get("name", ""),
            "url": item.get("url", ""),
            "version": item.get("version", ""),
            "license": item.get("license", ""),
            "citation": item.get("citation", ""),
            "crs": item.get("crs", ""),
            "geometry": item.get("geometry", ""),
            "available": bool(item.get("available")),
            "reason": item.get("reason", ""),
            "feature_count_total": item.get("feature_count_total"),
            "feature_count_in_window": item.get("feature_count_in_window"),
            "read_status": item.get("read_status", ""),
            "coverage": {
                "radius_km": (item.get("coverage") or {}).get("radius_km"),
                "query_bbox": (item.get("coverage") or {}).get("query_bbox"),
            },
            "validation": item.get("validation") or {},
        }
    query = vectors.get("query") or {}
    point = query.get("point") or {}
    return {
        "available": bool(vectors.get("available")),
        "reason": vectors.get("reason", ""),
        "checked_at": vectors.get("checked_at", ""),
        "query": {
            "region": query.get("region", ""),
            "radius_km": query.get("radius_km"),
            "point": {
                "matched_name": point.get("matched_name", ""),
                "latitude": point.get("latitude"),
                "longitude": point.get("longitude"),
                "point_kind": point.get("point_kind", ""),
                "representativeness": point.get("representativeness", ""),
                "source_name": point.get("source_name", ""),
            },
        },
        "sources": sources,
        "semantics_note": vectors.get("semantics_note", ""),
    }


def _evidence_summary(state: ManagerState) -> dict:
    """证据摘要：历史案例 + 环境可用性 + 研判路径（给前端"人话视图"直接读）。"""
    data = state.get("data_result") or {}
    historical = data.get("historical_evidence") or {}
    environment = data.get("environment") or {}
    terrain = data.get("terrain") or {}
    elevation = (terrain.get("elevation_statistics") or {}).get("elevation_m") or {}
    hydrology = terrain.get("hydrological_features") or {}
    zones = data.get("danger_zones") or {}
    risk = state.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    professional = risk.get("professional_assessment") or {}
    return {
        "historical_case_count": historical.get("case_count", 0),
        "historical_time_span": historical.get("time_span", {}),
        "historical_max_size": (historical.get("severity_profile") or {}).get("max_size_label", ""),
        "historical_reference_cases": (historical.get("reference_cases") or [])[: int(historical.get("reference_case_limit") or 5)],
        "historical_trigger_matched_cases": historical.get("trigger_matched_reference_cases", 0),
        "historical_analog_case_ids": historical.get("analog_case_ids") or [],
        # 跨区域相似案例（阶段 2）：与本区统计严格分开，逐条 is_local=false；
        # 相似度仅用于排序，不是概率、不参与定级。
        "cross_region_analog_count": len(historical.get("cross_region_analogs") or []),
        "cross_region_analogs": [
            {
                "case_id": item.get("case_id", ""),
                "time": item.get("time"),
                "region": item.get("region", ""),
                "country": item.get("country", ""),
                "trigger_raw": item.get("trigger_raw", ""),
                "magnitude": item.get("magnitude", ""),
                "similarity_score": item.get("similarity_score"),
                "features_used": item.get("features_used", []),
                "features_missing": item.get("features_missing", []),
                "source_dataset": item.get("source_dataset", ""),
                "source_file": item.get("source_file", ""),
                "source_name": item.get("source_name", ""),
                "source_link": item.get("source_link", ""),
                "is_local": False,
            }
            for item in (historical.get("cross_region_analogs") or [])[:10]
        ],
        "analog_notes": historical.get("analog_notes") or [],
        "analog_pool_stats": historical.get("analog_pool_stats") or {},
        "research_focus": historical.get("focus", ""),
        "trigger_matched_events": historical.get("matched_trigger_events", 0),
        "environment_available": bool(environment.get("available")),
        "environment_factors": environment.get("factors") or {},
        "environment_precipitation": environment.get("precipitation") or {},
        # 在线气象指标块（阶段 3）：气温/新雪/雪深/风/零度层；模型回算，不是实测。
        # 前端 `EvidenceSummaryDto.weather` 读这个键——漏了它，报告里的气象数据就丢了。
        "weather": environment.get("weather") or {},
        # Sentinel-2 光学遥感指标块（阶段 8）：卫星反演，不是地面实测。
        "remote_sensing": environment.get("remote_sensing") or {},
        # ESA WorldCover 2021 土地覆盖（卫星产品，只给类别占比，不做风险判断）。
        "land_cover": environment.get("land_cover") or {},
        # 河网/冰川矢量可用性与覆盖范围（阶段 10）：只提供空间证据，不构成灾害结论。
        "vectors": _vector_evidence(environment.get("vectors") or {}),
        "environment_unavailable": [u.get("name") for u in (environment.get("unavailable") or [])],
        "environment_background": environment.get("background") or {},
        "terrain_available": bool(terrain.get("available")),
        "terrain_reason": terrain.get("reason", ""),
        "terrain_source": terrain.get("source_name", ""),
        "terrain_resolution": terrain.get("spatial_resolution") or {},
        "terrain_coverage": terrain.get("coverage") or {},
        "terrain_elevation": elevation,
        "terrain_feature_keys": sorted((terrain.get("terrain_features") or {}).keys()),
        "terrain_hydrology": {
            "basin_area_km2": (hydrology.get("basin") or {}).get("area_km2"),
            "channel_length_km": (hydrology.get("channel") or {}).get("main_length_km"),
            "channel_gradient": (hydrology.get("channel") or {}).get("gradient"),
            "outlet": (hydrology.get("basin") or {}).get("outlet"),
        }
        if hydrology
        else {},
        "terrain_unavailable": [u.get("feature") for u in (terrain.get("unavailable") or [])],
        "terrain_quality": terrain.get("data_quality") or {},
        "danger_zones_available": bool(zones.get("available")),
        "danger_zone_counts": zones.get("zone_counts") or {},
        "danger_zones": [
            {
                "area_id": z.get("area_id", ""),
                "area_label": z.get("area_label", ""),
                "category": z.get("category", ""),
                "identification_method": z.get("identification_method", ""),
                "center_coordinates": z.get("center_coordinates") or {},
                "geometry_type": (z.get("geometry") or {}).get("type", ""),
                "historical_event_ids": z.get("historical_event_ids") or [],
                "evidence_completeness": z.get("evidence_completeness", ""),
                "evidence_sources": [s.get("name", "") for s in (z.get("evidence_sources") or [])],
                "limitations": z.get("limitations") or [],
            }
            for z in (zones.get("zones") or [])[:8]
        ],
        "danger_zone_unavailable": [u.get("feature", "") for u in (zones.get("unavailable") or [])],
        "danger_zone_capabilities": zones.get("data_capabilities") or {},
        "assessment_path": risk.get("assessment_path", ""),
        "assessment_mode": risk.get("assessment_mode") or professional.get("assessment_mode", ""),
        "assessment_status": risk.get("assessment_status") or professional.get("assessment_status", ""),
        "formal_risk_level": risk.get("formal_risk_level") or professional.get("risk_level", "undetermined"),
        "risk_level_semantics": risk.get("risk_level_semantics", ""),
        "attention": risk.get("attention") or professional.get("attention") or {},
        "quantitative_status": risk.get("quantitative_status") or (professional.get("quantitative") or {}).get("status", ""),
        "professional_sources": [s.get("code") or s.get("name") for s in (professional.get("standard_or_model_source") or [])],
        "professional_missing_data": professional.get("missing_data") or [],
        "indicator_coverage": professional.get("indicator_coverage") or {},
        "professional_limitations": professional.get("limitations") or [],
        "qualitative_basis": (qualitative.get("basis") or []),
        "qualitative_confidence": qualitative.get("confidence"),
        # 证据充分度（分级，替代虚假置信度百分比）
        "evidence_sufficiency": risk.get("evidence_sufficiency") or qualitative.get("evidence_sufficiency"),
        "evidence_sufficiency_label": risk.get("evidence_sufficiency_label") or qualitative.get("evidence_sufficiency_label"),
        "level_reason": risk.get("level_reason") or qualitative.get("level_reason", ""),
        "scope": risk.get("scope") or qualitative.get("scope", ""),
        "scope_note": qualitative.get("scope_note", ""),
        "conditions": qualitative.get("conditions") or [],
        "missing_key_data": risk.get("missing_info") or qualitative.get("missing_key_data") or [],
        "decisive_missing": qualitative.get("decisive_missing") or [],
        "cross_check": risk.get("cross_check") or None,
    }


def _build_response_advice(state: ManagerState) -> dict:
    """生成个性化防范建议草稿（知识库依据 + LLM 组织）并登记人工审核单。

    失败/无依据都不伪装：返回的 `generated_by`/`notices` 会如实说明；
    任何情况下都**不**把 AI 草稿当成正式建议——正式建议只在审核通过后由审核接口产出。
    """
    risk = state.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    data = state.get("data_result") or {}
    historical = data.get("historical_evidence") or {}
    environment = data.get("environment") or {}
    intent = state.get("research_intent") or {}
    hazard_type = str(state.get("hazard_type") or "")

    try:
        from aegis.agents.hazards.advice import generate_advice
        from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME
        from aegis.agents.hazards.response_kb import search_knowledge

        entries = search_knowledge(
            hazard_type,
            " ".join([str(state.get("user_request") or ""), str(state.get("region") or ""), *list(intent.get("triggers") or [])]),
        )
        advice = generate_advice(
            hazard_type=hazard_type,
            hazard_cn=HAZARD_CN_NAME.get(hazard_type, hazard_type),
            region=str(state.get("region") or ""),
            user_request=str(state.get("user_request") or ""),
            risk_level=str(risk.get("risk_level") or "undetermined"),
            evidence_sufficiency=str(risk.get("evidence_sufficiency") or ""),
            level_reason=str(risk.get("level_reason") or ""),
            conditions=list(qualitative.get("conditions") or []),
            historical=historical,
            environment=environment,
            intent=intent,
            knowledge_entries=entries,
        )
    except Exception as exc:  # 建议生成是增强项：失败不阻断闭环收尾
        log.warning("[Manager/Finalize] 建议生成失败: %s", exc)
        advice = {
            "advice": [],
            "knowledge_refs": [],
            "generated_by": "none",
            "llm_used": False,
            "notices": [f"建议生成失败：{type(exc).__name__}"],
            "kb_version": "",
        }

    # 审核单登记不在这里做：灾种模块是"总线上的一条独立服务"，只能依赖契约面，
    # 不 import `aegis.services`（L4）。这里只产出 AI 草稿与它的研判快照，
    # 由 API 层（L4）在返回前登记审核单并回填 review_id。
    return {
        **advice,
        "review_id": "",  # 由 API 层登记后回填
        "review_status": "ai_draft",
        "is_formal": False,  # AI 草稿永远不是正式建议
        # 供 API 层建审核单用的研判快照（只读事实，不含新结论）
        "review_analysis": {
            "risk_level": risk.get("risk_level"),
            "evidence_sufficiency": risk.get("evidence_sufficiency"),
            "level_reason": risk.get("level_reason"),
            "conditions": qualitative.get("conditions") or [],
            "scope": risk.get("scope"),
        },
        "note": "以上为 AI 生成的待审建议草稿；经人工审核通过后才形成正式建议。",
    }


def _build_image_evidence(state: ManagerState) -> dict:
    """用户上传图片证据（辅助证据）。无图片时返回空块（count=0）。"""
    image_ids = list(state.get("image_ids") or [])
    if not image_ids:
        return {"count": 0, "kind": "user_uploaded_image", "role": "auxiliary_evidence", "images": []}
    try:
        from aegis.agents.hazards.user_image import build_image_evidence

        return build_image_evidence(image_ids)
    except Exception as exc:
        log.warning("[Manager/Finalize] 图片证据汇总失败: %s", exc)
        return {
            "count": 0,
            "kind": "user_uploaded_image",
            "role": "auxiliary_evidence",
            "images": [],
            "note": f"图片证据汇总失败：{type(exc).__name__}",
        }


def _assessment_outcome(state: ManagerState) -> dict:
    """结论状态：把"未定级"落到明确的状态上，绝不显示成低风险/无风险。"""
    from aegis.agents.hazards.assessment_outcome import derive_outcome

    return derive_outcome(state.get("risk_result") or {}, state.get("data_result") or {})


def _research_evidence(state: ManagerState) -> dict:
    """研究腿交付物 → 报告里的"依据从哪来"。

    四类证据**分开**呈现（本地／跨区参考／学术依据／未核实），条目数截断但计数如实；
    只复述研究腿的分类结果，不在这里下任何新结论。
    """
    research = state.get("research_result") or {}
    if not isinstance(research, dict) or not research:
        return {
            "available": False,
            "reason": "本次任务没有研究腿的交付物（计划中不含 research_agent，或该腿未跑成）",
        }
    classes = research.get("evidence_classes") or {}
    local = classes.get("local") or {}
    cross = classes.get("cross_region") or {}
    academic = classes.get("academic") or {}
    unverified = classes.get("unverified") or {}

    def _entries(bucket: dict) -> dict:
        items = list(bucket.get("entries") or bucket.get("cases") or [])
        return {"count": int(bucket.get("count", len(items)) or 0), "entries": items[:12], "truncated": len(items) > 12}

    return {
        "available": True,
        "status": str(research.get("status") or ""),
        "method": str(research.get("method") or ""),
        "is_mock": bool(research.get("is_mock", False)),
        "local": {
            "available": bool(local.get("available")),
            "case_count": int(local.get("case_count") or 0),
            "region_scope": local.get("region_scope") or {},
            "note": str(local.get("note") or ""),
        },
        "cross_region": {
            "available": bool(cross.get("available")),
            "note": str(cross.get("note") or ""),
            **_entries(cross),
        },
        "academic": _entries(academic),
        "unverified": _entries(unverified),
        "literature": {
            "available": bool((classes.get("literature") or {}).get("available")),
            "records": list((classes.get("literature") or {}).get("records") or [])[:12],
            "sources": list((classes.get("literature") or {}).get("sources") or [])[:6],
            "notes": list((classes.get("literature") or {}).get("notes") or [])[:8],
            "scope": "reference_only",
            "query": (classes.get("literature") or {}).get("query", ""),
            "queries_tried": list((classes.get("literature") or {}).get("queries_tried") or [])[:4],
            "note": "文献结论与研究区证据分开；跨区域研究只能作为参考。",
        },
        "criteria": list(research.get("criteria") or [])[:12],
        "mechanisms": list(research.get("mechanisms") or [])[:6],
        "gaps": list(research.get("gaps") or [])[:16],
        "notes": list(research.get("notes") or [])[:16],
    }


def _build_evidence_index(state: ManagerState, evidence: dict, advice: dict) -> list[dict]:
    """结论 → 证据 → 来源 的索引（阶段 6）。

    只登记**真实存在**的来源：历史案例的 source_link、跨区域案例的数据集与仓库内文件、
    知识库条目、已核验判据的 DOI/URL、数据源 URL。缺失就留空，不编造链接。
    """
    index: list[dict] = []

    def add(ref: str, kind: str, label: str, url: str = "", note: str = "") -> None:
        if not ref:
            return
        index.append({"ref": ref, "kind": kind, "label": label, "url": str(url or ""), "note": str(note or "")})

    for case in (evidence or {}).get("historical_reference_cases") or []:
        add(
            f"case:{case.get('event_id')}",
            "historical_case",
            f"历史案例 {case.get('event_id')}（{case.get('region', '')}）",
            case.get("source_link", ""),
            case.get("source_name", ""),
        )
    for item in (evidence or {}).get("cross_region_analogs") or []:
        add(
            f"analog:{item.get('case_id')}",
            "cross_region_case",
            f"跨区域相似案例（{item.get('source_dataset', '')}）",
            item.get("source_link", ""),
            f"仓库内文件：{item.get('source_file', '')}；非本区案例",
        )
    for ref in (advice or {}).get("knowledge_refs") or []:
        add(
            f"kb:{ref.get('id')}",
            "knowledge",
            f"知识库条目 {ref.get('id')}（{ref.get('source_name', '')}）",
            "",
            f"source_type={ref.get('source_type', '')}",
        )

    # 判据来源：每条形成条件登记一条 `criteria:<key>`（叙述里的引用要能解析到这里），
    # 依据里引用了已核验来源时带上可点击链接，否则只给依据原文（不编造链接）。
    try:
        from aegis.agents.hazards.risk_agent import hazard_criteria as hc

        conditions = ((state.get("risk_result") or {}).get("qualitative") or {}).get("conditions") or []
        basis_text = " ".join(str(c.get("criterion_basis") or "") for c in conditions)
        known = [
            (
                "criteria:caine1980",
                hc.CAINE_1980["name"],
                f"https://doi.org/{hc.CAINE_1980['doi']}",
                "全球下限包络，非本地阈值",
                hc.CAINE_1980["doi"],
            ),
            (
                "criteria:nhess2023",
                hc.NHESS_2023_NEW_SNOW["name"],
                hc.NHESS_2023_NEW_SNOW["url"],
                "统计最优阈值，非官方定级规则",
                hc.NHESS_2023_NEW_SNOW["url"],
            ),
            (
                "criteria:huggel2004",
                hc.HUGGEL_2004["name"],
                f"https://doi.org/{hc.HUGGEL_2004['doi']}",
                "定性指标，无数值阈值",
                hc.HUGGEL_2004["doi"],
            ),
        ]
        for ref, label, url, note, marker in known:
            if marker and marker in basis_text:
                add(ref, "criterion", label, url, note)
        for condition in conditions:
            key = str(condition.get("key") or "")
            if not key:
                continue
            basis = str(condition.get("criterion_basis") or "")
            matched_url = next((url for _ref, _label, url, _note, marker in known if marker and marker in basis), "")
            add(
                f"criteria:{key}",
                "criterion",
                f"判据：{condition.get('label', key)}",
                matched_url,
                basis[:200],
            )
    except Exception:  # 索引是增强项：失败不影响报告主体
        pass

    precip = (evidence or {}).get("environment_precipitation") or {}
    if precip.get("source_url"):
        add("data:precipitation", "data_source", "降雨数据源", precip.get("source_url", ""), precip.get("source_name", ""))
    if (evidence or {}).get("terrain_source"):
        add("data:terrain", "data_source", f"地形数据源：{evidence.get('terrain_source')}", "", "SRTM DEM")
    return index


def _build_narrative(state: ManagerState, evidence: dict, advice: dict) -> list[dict]:
    """面向普通用户的叙述性报告（阶段 6）。

    【红线】只复述已有结构化事实，不新增任何结论、不做换算推断；
    每节带 `evidence_refs`，指向 `_build_evidence_index` 里的来源。
    """
    risk = state.get("risk_result") or {}
    sim = state.get("simulation_result") or {}
    qual = risk.get("qualitative") or {}
    sections: list[dict] = []

    # ---- 结论 ----
    level = risk.get("formal_risk_level") or (risk.get("professional_assessment") or {}).get("risk_level") or "undetermined"
    paragraphs = [f"正式风险等级：{level}（没有经核实的定量方法与本地阈值时保持未定，不以低风险代替未知）。"]
    level_reason = risk.get("level_reason") or qual.get("level_reason") or ""
    if level_reason:
        paragraphs.append(level_reason)
    attention = risk.get("attention") or {}
    if attention.get("summary"):
        paragraphs.append(f"关注程度：{attention['summary']}")
    gate = risk.get("quantitative_gate") or {}
    if gate.get("blocked"):
        paragraphs.append("定量引擎未运行：" + "；".join(gate.get("reasons") or []))
    sections.append({"id": "conclusion", "title": "结论", "paragraphs": paragraphs, "evidence_refs": []})

    # ---- 数据与证据 ----
    data_paragraphs: list[str] = []
    refs: list[str] = []
    case_count = (evidence or {}).get("historical_case_count", 0)
    span = (evidence or {}).get("historical_time_span") or {}
    if case_count:
        data_paragraphs.append(f"本区历史目录命中 {case_count} 条同类案例（{span.get('earliest_year')}–{span.get('latest_year')}）。")
        refs += [f"case:{c.get('event_id')}" for c in (evidence or {}).get("historical_reference_cases") or [] if c.get("event_id")]
    else:
        data_paragraphs.append("本区历史目录没有命中同类案例，缺少本地经验对照。")
    analogs = (evidence or {}).get("cross_region_analogs") or []
    if analogs:
        data_paragraphs.append(f"另有 {len(analogs)} 条跨区域相似案例可供机理参考（非本区案例，不代表本区风险，不计入本区案例数）。")
        refs += [f"analog:{item.get('case_id')}" for item in analogs if item.get("case_id")]
    precip = (evidence or {}).get("environment_precipitation") or {}
    if precip:
        data_paragraphs.append(
            f"近期降雨窗口 {precip.get('window_hours')}h 累计 {precip.get('sum_window_mm')} mm"
            f"（覆盖{'完整' if precip.get('complete') else '不完整'}；模型回算，非雨量计实测）。"
        )
        refs.append("data:precipitation")
    if (evidence or {}).get("terrain_available"):
        data_paragraphs.append("已接入 SRTM DEM 地形指标（公开 DEM，非现场测绘）。")
        refs.append("data:terrain")
    sections.append({"id": "data", "title": "数据与证据", "paragraphs": data_paragraphs, "evidence_refs": refs})

    # ---- 形成条件核对 ----
    conditions = qual.get("conditions") or []
    if conditions:
        condition_paragraphs = [
            f"［{'决定性' if c.get('role') == 'decisive' else '支持性'}·{c.get('status')}］"
            f"{c.get('label')}：{c.get('evidence')}（依据：{c.get('criterion_basis')}）"
            for c in conditions
        ]
        sections.append(
            {
                "id": "conditions",
                "title": "形成条件核对",
                "paragraphs": condition_paragraphs,
                "evidence_refs": [f"criteria:{c.get('key')}" for c in conditions if c.get("key")],
            }
        )

    # ---- 情景推演 ----
    findings = sim.get("key_findings") or []
    if findings:
        sections.append(
            {
                "id": "simulation",
                "title": "情景推演",
                "paragraphs": [str(item) for item in findings[:5]],
                "evidence_refs": [],
            }
        )

    # ---- 缺口与限制 ----
    gaps: list[str] = []
    for item in (evidence or {}).get("missing_key_data") or []:
        gaps.append(f"缺关键数据：{item}")
    for item in (evidence or {}).get("terrain_unavailable") or []:
        gaps.append(f"地形不可用项：{item}")
    for item in (evidence or {}).get("professional_limitations") or []:
        gaps.append(str(item))
    if gaps:
        sections.append({"id": "gaps", "title": "数据缺口与限制", "paragraphs": gaps, "evidence_refs": []})

    # ---- 建议（AI 草稿，未审核）----
    items = (advice or {}).get("advice") or []
    if items:
        sections.append(
            {
                "id": "advice",
                "title": "防范建议（AI 草稿，未经人工审核，不得作为正式建议发布）",
                "paragraphs": [f"{item.get('text')}（{item.get('basis_label')}）" for item in items],
                "evidence_refs": [f"kb:{item.get('kb_ref')}" for item in items if item.get("kb_ref")],
            }
        )
    return sections


def _build_user_report(state: ManagerState, advice: dict | None = None) -> dict:
    """面向普通用户的结构化研判报告（复用现有 Agent 产出，不编造）。

    `advice` 由 finalize_node 传入**同一份**建议草稿。旧实现在本函数里再调一次
    `generate_advice`（还先读了此刻尚不存在的 `final_report`），于是同一次请求会
    产生两次 LLM 调用、两份可能不一致的建议——`response_advice` 与
    `user_report.monitoring_and_prevention` 对不上时，人工审核看到的是其中一份。
    """
    hazard = state.get("hazard_type", "")
    region = state.get("region", "")
    risk = state.get("risk_result") or {}
    sim = state.get("simulation_result") or {}
    warn = state.get("warning_result") or {}
    if advice is None:
        advice = {"advice": [], "knowledge_refs": [], "notices": ["建议草稿未生成"], "generated_by": "none"}

    evidence = None
    try:
        evidence = _evidence_summary(state)
    except Exception:
        evidence = {}

    formal_level = risk.get("formal_risk_level") or (risk.get("professional_assessment") or {}).get("risk_level") or "undetermined"
    suff_label = risk.get("evidence_sufficiency_label") or (risk.get("qualitative") or {}).get("evidence_sufficiency_label") or ""
    mi = sim.get("model_info") or {}
    sim_mode = sim.get("simulation_mode") or ("qualitative_scenario" if not mi.get("is_real_prediction") else "quantitative")

    return {
        "title": f"{hazard} 灾害研判报告",
        "region": region,
        "overall_conclusion": (
            risk.get("level_reason") or (risk.get("qualitative") or {}).get("level_reason") or "证据不足，暂无法给出确定结论"
        ),
        "risk_level": formal_level,
        "evidence_sufficiency": suff_label,
        "research_object": {"hazard_type": hazard, "region": region, "user_request": state.get("user_request", "")},
        # 依据分四类（本地/跨区/学术/未核实），不混成一个"参考文献"列表
        "research_evidence": _research_evidence(state),
        "historical_cases": {
            "count": (evidence or {}).get("historical_case_count", 0),
            "time_span": (evidence or {}).get("historical_time_span", {}),
            "max_size": (evidence or {}).get("historical_max_size", ""),
            "reference_cases": (evidence or {}).get("historical_reference_cases", []),
        },
        "environment_evidence": {
            "available": (evidence or {}).get("environment_available", False),
            "precipitation": (evidence or {}).get("environment_precipitation", {}),
            "terrain_available": (evidence or {}).get("terrain_available", False),
            "terrain_reason": (evidence or {}).get("terrain_reason", ""),
            "danger_zones_available": (evidence or {}).get("danger_zones_available", False),
        },
        "risk_assessment": {
            "assessment_path": risk.get("assessment_path", ""),
            "formal_risk_level": formal_level,
            "level_reason": risk.get("level_reason") or (risk.get("qualitative") or {}).get("level_reason", ""),
            "missing_key_data": risk.get("missing_info") or (risk.get("qualitative") or {}).get("missing_key_data") or [],
            "scope": risk.get("scope", ""),
        },
        "scenario_simulation": {
            "mode": sim_mode,
            "is_real_prediction": bool(mi.get("is_real_prediction")),
            "model_version": mi.get("model_version") or mi.get("rule_version") or "MOCK-v0.1",
            "scenarios": sim.get("scenario_definitions") or sim.get("simulation_results") or [],
            "note": "模拟结果为定性/实验性推演，非正式预测" if not mi.get("is_real_prediction") else "模拟结果",
        },
        "monitoring_and_prevention": {
            "warning_type": (warn.get("warning_type") or warn.get("status") or ""),
            "advice": (advice or {}).get("advice", []),
            "knowledge_refs": (advice or {}).get("knowledge_refs", []),
            "notices": (advice or {}).get("notices", []),
        },
        "data_gaps": (evidence or {}).get("terrain_unavailable", []) + (risk.get("missing_info") or []),
        "limitations": [
            *(risk.get("professional_assessment") or {}).get("limitations", []),
            "历史案例为经验证据，非当前实时风险；结论需结合当前环境数据判读。",
            "定量因子引擎权重为 MOCK-v0.1（默认链路走证据化定性研判，不调用该引擎），未经专业验证。",
        ],
        # 阶段 6：叙述性报告 + 结论→证据→来源索引（只复述既有事实，不新增结论）
        "narrative": _build_narrative(state, evidence or {}, advice or {}),
        "evidence_index": _build_evidence_index(state, evidence or {}, advice or {}),
    }


def finalize_node(state: ManagerState) -> dict:
    task_status = _decide_task_status(state)
    from aegis.agents.hazards.study_kind import STUDIES

    kind = state.get("study_kind", "")
    study = None
    if kind in STUDIES:
        from aegis.agents.hazards.literature import CITATION_CHECK
        from aegis.agents.hazards.research_agent.studies import LABELS, empty_study

        raw = (state.get("research_result") or {}).get("study")
        study = (
            dict(raw) if raw else empty_study(kind, state.get("hazard_type", ""), state.get("region", ""), state.get("error_message", ""))
        )
        audit = state.get("feedback_result") or {}
        study["audit"] = audit.get("checks", [])
        if study.get("citations") and not any(c.get("label") == CITATION_CHECK and c.get("passed") for c in study["audit"]):
            study.update(citations=[], citation_status="invalid", citation_note="引用未通过独立复核，已隐藏摘录。")
        if raw and study["status"] != "unavailable" and (audit.get("status") != "no_issues" or not study["audit"]):
            study.update(status="review", label=LABELS["review"], summary="证据复核尚未通过，以下为待核查的研究输出。")
        if task_status in (TASK_COMPLETED, TASK_NEEDS_HUMAN_REVIEW) and study["status"] not in ("ready", "empty"):
            task_status = TASK_PARTIALLY_COMPLETED
    retry_counts = state.get("retry_counts") or {}
    # 建议草稿在 Risk 完成后就已生成（Feedback 审的就是这一份）；这里只复用，不再重生成，
    # 免得"审过的建议"和"报告里的建议"不是同一份。
    _response_advice = {} if study else state.get("advice_result") or _build_response_advice(state)
    _image_evidence = _build_image_evidence(state)

    agent_status = {}
    for a in AGENT_ORDER:
        agent_status[a] = (state.get("agent_status") or {}).get(a, "not_run")

    report: FinalReport = {
        "event_id": state.get("event_id", ""),
        "hazard_type": state.get("hazard_type", ""),
        "task_type": state.get("task_type", ""),
        "region": state.get("region", ""),
        "analysis_time": state.get("analysis_time", ""),
        "task_status": task_status,
        "finished_at": datetime.now(UTC).isoformat(),
        "agent_status": agent_status,
        # "结果可用"按是否成功完成判定（失败/跳过的原始交付物仍在顶层键中，
        # 但状态为 failed —— 不把失败或跳过的环节呈现为已获得结果）
        "results_present": {a: a in (state.get("completed_agents") or []) for a in AGENT_ORDER},
        "execution_summary": {
            "execution_plan": state.get("execution_plan", []),
            "plan_rationale": state.get("plan_rationale", ""),
            "dynamic_adjustments": state.get("dynamic_adjustments", []),
            "completed_agents": state.get("completed_agents", []),
            "failed_agents": state.get("failed_agents", []),
            "skipped_agents": state.get("skipped_agents", []),
            "retry_counts": retry_counts,
            "total_retries": sum(retry_counts.values()),
            "feedback_loop_count": state.get("feedback_loop_count", 0),
            "agent_call_log": state.get("agent_call_log", []),
        },
        "error_history": state.get("error_history", []),
        "unresolved_issues": _unresolved_issues(state),
        # 返工替换下来的上一版交付物：返工失败时这是唯一还能拿回成果的地方
        "superseded_results": _superseded_results(state),
        "human_review_required": bool(state.get("human_review_required")),
        # Feedback 返工闭环呈现（第十节）：每轮决策可追溯，含未执行的待人工建议
        "feedback_review": {
            "feedback_loop_count": state.get("feedback_loop_count", 0),
            "max_feedback_loops": _max_feedback_loops(),
            "rerun_plan": state.get("rerun_plan", []),
            "decisions": state.get("feedback_decisions", []),
            "note": "阈值/权重/参数类建议不会被自动执行，仅作为待人工审核记录呈现；返工=重新完整调用相应 Agent，不修改任何历史结论。",
        },
        "mock_disclosure": _mock_disclosure(state),
        # 返工意见与各腿的回执（阶段 18）：返工到底改了什么、哪些改不了
        "revision_review": {
            "requests": state.get("revision_requests") or [],
            "risk_response": (state.get("risk_result") or {}).get("revision_response") or {},
            "note": "返工意见随调度下发到具体环节；回执里 applied=已收紧，unresolved=改不了（如实保留）。",
        },
        "research_intent": state.get("research_intent") or {},
        # 阶段 19 / P4：结论状态（证据不足/数据不可用/研判失败/尚未研判/已判为无明显风险证据）
        "assessment_outcome": _assessment_outcome(state),
        # 研究腿的四类依据（本地/跨区/学术/未核实）——报告里"依据从哪来"的唯一出处
        "research_evidence": _research_evidence(state),
        "evidence_summary": _evidence_summary(state),
        # 个性化防范建议草稿（知识库依据 + LLM；未经审核，非正式建议）
        "response_advice": _response_advice,
        # 用户可读研判报告（Phase 7：复用现有 Agent 产出，不编造）
        # 传入同一份建议草稿，保证 response_advice 与 user_report 只可能一致。
        "user_report": {} if study else _build_user_report(state, advice=_response_advice),
        # 用户上传图片（辅助证据；视觉识别能力如实标注）
        "image_evidence": _image_evidence,
        "capability_limits": [
            "历史案例是经验证据，不是当前实时风险，也不是模型训练标签；结论必须结合当前环境数据判读。",
            "当前环境数据仅在平台真实接上的源（如外部降水腿/站点画像）可用时参与分析；不可用时已如实标注。",
            "定量因子引擎权重为 MOCK-v0.1、R 为原型候选公式；默认链路走证据化定性研判"
            "（条件清单 + 真实历史/降雨/地形证据），两条路径均未经专业验证。",
        ],
        "summary_text": _summary_text(state, task_status, agent_status),
    }

    if study:
        report["study"] = study
        report["summary_text"] = study["summary"]
        report["capability_limits"] = ["研究结果仅用于历史与环境分析。未开展现场实时研判，未发布预警。"]
        report["assessment_outcome"] = {
            "outcome": "not_assessed",
            "has_level": False,
            "is_low_risk": False,
            "label": study["title"] + " · " + study["label"],
            "reason": study["summary"],
        }
        report["unresolved_issues"] = study["limitations"]
    # 八段式报告文档（阶段 18）：把上面这些既有事实整理成有顺序的文档，前端按文档渲染
    try:
        from aegis.agents.hazards.manager_agent.report_document import build_report_document

        report["report_document"] = build_report_document(
            dict(state),
            dict(report),
            evidence=report.get("evidence_summary") or {},
            advice=_response_advice,
        )
    except Exception as exc:  # 文档整理失败不能影响结论本身，但必须如实留痕
        log.warning("[Manager/Finalize] 报告文档生成失败: %s", exc)
        report["report_document"] = {
            "schema": "aegis.report_document.v1",
            "sections": [],
            "error": f"报告文档生成失败：{type(exc).__name__}: {exc}",
        }

    # 可选 LLM 润色（llm_polish=True 时启用；失败自动走确定性兜底，
    # 只生成叙述文字，不改变任何结构化事实）
    if state.get("llm_polish") and not study:
        report["llm_summary"], report["llm_summary_used_llm"] = _llm_polish(dict(report))

    log.info(
        f"[Manager/Finalize] task_status={task_status} | "
        f"完成={report['execution_summary']['completed_agents']} | "
        f"失败={report['execution_summary']['failed_agents']} | "
        f"跳过={report['execution_summary']['skipped_agents']}"
    )
    return {"task_status": task_status, "final_report": report}


#: 最终报告里要复述给使用者看的结构化事实（其余字段不进提示词）。
_REPORT_OVERVIEW_KEYS = (
    "event_id",
    "hazard_type",
    "task_type",
    "task_status",
    "agent_status",
    "execution_summary",
    "mock_disclosure",
    "capability_limits",
    "human_review_required",
)


def _llm_polish(report: dict) -> tuple:
    """LLM 报告润色（可选增强）：失败/不可用时返回确定性摘要兜底。"""
    fallback = (report.get("summary_text", ""), False)
    try:
        from aegis.agents.core.meta import llm_call_meta
        from aegis.agents.core.prompts import build_prompt
        from aegis.agents.hazards.manager_agent.llm_setup import get_manager_llm

        llm = get_manager_llm()
        # 提示词正文与版本号来自唯一注册表；这一腿是**纯文本**润色（非结构化输出），
        # 因此 meta 不标 structured。
        messages, prompt_version = build_prompt(
            "hazard.manager_report",
            overview=str({k: report.get(k) for k in _REPORT_OVERVIEW_KEYS}),
        )
        with llm_call_meta(task="hazard.manager_report", prompt_version=prompt_version):
            resp = llm.invoke(messages)
        text = (getattr(resp, "content", "") or "").strip()
        return (text or fallback[0], bool(text))
    except Exception as e:
        log.info(f"[Manager/Finalize] LLM 润色不可用（{type(e).__name__}），使用确定性摘要")
        return fallback


def _summary_text(state: ManagerState, task_status: str, agent_status: dict) -> str:
    """确定性摘要文本（不引入任何新结论，只复述结构化事实）。"""
    cn = {a: AGENT_CN_NAME[a] for a in AGENT_ORDER}
    lines = [f"任务 {state.get('event_id', '')}（灾种 {state.get('hazard_type', '')}）最终状态：{task_status}。"]
    for a in AGENT_ORDER:
        if a in (state.get("execution_plan") or []):
            lines.append(f"  - {cn[a]}（{a}）：{agent_status[a]}")
    if state.get("failed_agents"):
        lines.append(f"  失败环节：{'、'.join(state['failed_agents'])}")
    if state.get("skipped_agents"):
        lines.append(f"  跳过环节：{'、'.join(state['skipped_agents'])}（最终结果未获得该环节输出）")
    loops = state.get("feedback_loop_count", 0)
    if loops:
        lines.append(f"  Feedback 复核触发最小返工 {loops} 轮（返工计划：{'、'.join(state.get('rerun_plan') or []) or '（末轮已收尾）'}）")
    if state.get("human_review_required"):
        lines.append("  需要人工复核。")
    return "\n".join(lines)
