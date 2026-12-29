"""八段式研判报告文档（阶段 18 / 产品化 P1-8）。

【为什么】
  现状审计：报告是"十几张卡片 + 整份原始 JSON"，不是文档；后端其实已经带了
  任务概览、推理、不确定性、交叉核对等字段，前端读进变量后没有渲染。
  本模块把这些既有事实**整理成一份有顺序的文档**（八段），前端按文档渲染。

【顺序（阶段 20 起：结论先行）】
  0 结论            一句话结论 + 结论状态 + 缺什么（**先看这个**）
  1 任务概览        研究目标回显、任务状态
  2 需要补充的数据  逐条给出"要补什么、为什么"，缺数据时也能据此行动
  3 防灾减灾建议    监测/工程/巡查/预警应急/后续数据调查五类，每条挂危险因素
  4 研究区基本情况  区域解析口径、定位精度、地图、地形/环境
  5 风险研判        逐条件的三态研判；证据不足时**不给等级**
  6 风险推理过程    依据链、交叉核对、定量闸门、返工回执
  7 证据与数据来源  本地 / 跨区参考 / 学术依据 / 未核实 / 外部文献，分开并逐条标 is_local
  8 智能体执行记录  五种状态 + 一句话摘要（不堆日志；前端默认折叠）
  9 导出            JSON / Markdown / HTML（可另存 PDF）

【红线】
  · 只重排已有事实，**不新增任何结论**；等级、阈值、案例数一律来自上游交付物；
  · 证据不足时不给等级，也不为了"文档完整"补一个；
  · 跨区参考逐条 is_local=false；未核实条目单列，不与已核验依据混排；
  · 建议是 AI 草稿（is_formal=False），需人工审核后才成为正式建议。
"""

from __future__ import annotations

import logging

from aegis.agents.hazards.assessment_outcome import derive_outcome
from aegis.agents.hazards.manager_agent.state import (
    AGENT_CN_NAME,
    AGENT_DATA,
    AGENT_FEEDBACK,
    AGENT_ORDER,
    AGENT_RESEARCH,
    AGENT_RISK,
    AGENT_SIMULATION,
    AGENT_WARNING,
)

log = logging.getLogger("aegis.agents.hazards.manager_agent.report_document")

SCHEMA = "aegis.report_document.v1"

#: 建议五类（产品要求的分类）；关键词只用于**归类**，不用于生成内容
ADVICE_KINDS = ("监测", "工程", "巡查", "预警应急", "后续数据调查")
_ADVICE_KEYWORDS = {
    "监测": ("监测", "观测", "传感器", "雨量计", "位移计", "裂缝计", "水位计", "测站", "仪器"),
    "工程": ("工程", "治理", "拦挡", "排导", "护坡", "锚固", "清淤", "疏浚", "加固", "坝"),
    "巡查": ("巡查", "巡检", "排查", "现场核查", "值守", "看护"),
    "预警应急": ("预警", "应急", "撤离", "疏散", "避险", "响应", "预案", "演练", "转移"),
    "后续数据调查": ("调查", "勘察", "补充数据", "进一步研究", "取样", "试验", "测绘", "收集"),
}


def _classify_advice(text: str) -> str:
    """按关键词给一条建议归类；归不上就如实标"未分类"（不硬塞进某一类）。"""
    for kind in ADVICE_KINDS:
        if any(keyword in text for keyword in _ADVICE_KEYWORDS[kind]):
            return kind
    return "未分类"


def _result_kind(risk: dict) -> dict:
    """本次结论属于哪一类结果（不把定性研判说成定量危险性）。"""
    from aegis.agents.hazards.model_routes import RESULT_KINDS

    path = str(risk.get("assessment_path") or "").lower()
    model_info = risk.get("model_info") or {}
    gate = risk.get("quantitative_gate") or {}
    if "qualitative" in path or str(model_info.get("implementation_status") or "") == "qualitative":
        return {
            "kind": "qualitative_evidence",
            "label": "定性研判（条件清单 + 真实证据）",
            "note": "不是定量危险性、不是概率；正式等级保留 undetermined，不得用于正式预警发布。",
        }
    if gate and (gate.get("passed") or gate.get("allowed")):
        return {
            "kind": "relative_susceptibility",
            "label": "相对易发性/情景结果",
            "note": RESULT_KINDS["relative_susceptibility"],
        }
    return {
        "kind": "unverified_quantitative",
        "label": "未通过准入的定量结果",
        "note": "定量方法未标定未验证，产物不得当作场地级危险性结论。",
    }


def _amap_static_map(latitude, longitude, radius_km: float) -> str:
    try:
        from aegis.agents.hazards.data_agent.tools.amap_geocode import static_map_url

        if latitude is None or longitude is None:
            return ""
        return static_map_url(float(latitude), float(longitude), radius_km=radius_km)
    except Exception:  # 出图失败不影响报告
        return ""


def _study_area_section(state: dict, evidence: dict) -> dict:
    data = state.get("data_result") or {}
    processed = data.get("processed_data") or {}
    region_filter = processed.get("region_filter") or {}
    study_area = region_filter.get("study_area") or {}
    terrain = data.get("terrain") or {}
    environment = data.get("environment") or {}
    zones = data.get("danger_zones") or {}

    map_block = {"available": False, "reason": "研究区未能解析出中心点与半径", "static_image_url": ""}
    if study_area.get("resolved") and study_area.get("center_latitude") is not None:
        map_block = {
            "available": True,
            "center": {"latitude": study_area.get("center_latitude"), "longitude": study_area.get("center_longitude")},
            "radius_km": study_area.get("radius_km"),
            "level": study_area.get("level"),
            "representativeness": study_area.get("representativeness", ""),
            "warnings": list(study_area.get("warnings") or []),
            # 高德静态图（阶段 20）：配置了 AEGIS_AMAP_KEY 才有；没配就留空，由前端用内置示意图
            "static_image_url": _amap_static_map(
                study_area.get("center_latitude"),
                study_area.get("center_longitude"),
                float(study_area.get("radius_km") or 0.0),
            ),
            "static_image_note": "高德静态地图（GCJ-02 口径）；未配置 AEGIS_AMAP_KEY 时不出图，改用内置示意图。",
            "zones": [
                {
                    "area_id": zone.get("area_id", ""),
                    "area_label": zone.get("area_label", ""),
                    "category": zone.get("category", ""),
                    "center": zone.get("center_coordinates") or {},
                }
                for zone in (zones.get("zones") or [])[:12]
            ],
        }

    return {
        "id": "study_area",
        "title": "研究区与任务概况",
        "region_text": state.get("region", ""),
        "study_area": study_area,
        # 定位精度与来源（阶段 19）：精确/近似、坐标语义、许可、坐标冲突
        "location": {
            "precision": study_area.get("precision", "unresolved"),
            "match_method": study_area.get("match_method", ""),
            "coordinate_semantics": study_area.get("coordinate_semantics", ""),
            "admin_path": study_area.get("admin_path") or [],
            "licence": study_area.get("licence", ""),
            "licence_url": study_area.get("licence_url", ""),
            "source_name": study_area.get("source_name", ""),
            "source_url": study_area.get("source_url", ""),
            "coordinate_conflict_km": study_area.get("coordinate_conflict_km"),
            "extent_km": study_area.get("extent_km"),
            "warnings": list(study_area.get("warnings") or []),
            "note": "精确=行政中心点表；近似=GeoNames 行政点/居民点或退到更粗一级。",
        },
        "region_filter": {
            "mode": region_filter.get("mode", "unspecified"),
            "matched": region_filter.get("matched"),
            "text_matched": region_filter.get("text_matched"),
            "text_matched_outside_area": region_filter.get("text_matched_outside_area"),
            "no_coords_candidates": region_filter.get("no_coords_candidates"),
            "unresolved_reason": region_filter.get("unresolved_reason", ""),
            "note": "空间口径（mode=spatial）才算研究区内；文本命中但落在区外的事件已剔除并计数。",
        },
        "terrain": {
            "available": bool(terrain.get("available")),
            "reason": terrain.get("reason", ""),
            "source": terrain.get("source_name", ""),
            "elevation": evidence.get("terrain_elevation") or {},
            "feature_keys": evidence.get("terrain_feature_keys") or [],
            "hydrology": evidence.get("terrain_hydrology") or {},
        },
        "environment": {
            "available": bool(environment.get("available")),
            "factors": environment.get("factors") or {},
            "precipitation": environment.get("precipitation") or {},
            "unavailable": [u.get("name") for u in (environment.get("unavailable") or [])],
            "note": "再分析/模型回算数据不是站点实测；不可用的源已如实列出。",
        },
        "danger_zones": {
            "available": bool(zones.get("available")),
            "counts": zones.get("zone_counts") or {},
            "zones": evidence.get("danger_zones") or [],
            "all_zones_insufficient": bool(zones.get("all_zones_insufficient")),
            "note": "重点区域是候选片区，不是已确认的高风险区。",
        },
        "map": map_block,
    }


def _hazard_section(state: dict, evidence: dict) -> dict:
    from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME

    risk = state.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    hazard = str(state.get("hazard_type") or "")
    formal = str(risk.get("formal_risk_level") or (risk.get("professional_assessment") or {}).get("risk_level") or "undetermined")

    readiness = {}
    try:
        from aegis.agents.hazards.study_area import study_area_readiness

        readiness = study_area_readiness()
    except Exception as exc:  # 记录文件不在时如实留空，不编造结论
        log.info("[ReportDocument] 研究区数据条件结论不可用：%s", exc)

    return {
        "id": "hazard_assessment",
        "title": "风险研判",
        "hazard_type": hazard,
        "hazard_cn": HAZARD_CN_NAME.get(hazard, hazard),
        "formal_level": formal,
        # 定性条件信号（不是正式等级）：决定性条件有真实数据时它会给出 medium/low 等信号
        "condition_signal": {
            "level": str(qualitative.get("risk_level") or risk.get("risk_level") or ""),
            "semantics": str(qualitative.get("risk_level_semantics") or risk.get("risk_level_semantics") or ""),
            "reason": str(qualitative.get("level_reason") or ""),
            "note": "条件信号是定性研判的结论，不是正式风险等级，也不是概率。",
        },
        # 阶段 19 / P4：结论状态（未定级绝不被读成低风险）
        "assessment_outcome": (risk.get("assessment_outcome") or {}) or derive_outcome(risk, state.get("data_result")),
        "formal_level_note": "正式等级为 undetermined 表示证据不足以定级——本报告不会为了完整而给一个等级。",
        "level_reason": evidence.get("level_reason", ""),
        "result_kind": _result_kind(risk),
        "evidence_sufficiency": evidence.get("evidence_sufficiency"),
        "evidence_sufficiency_label": evidence.get("evidence_sufficiency_label", ""),
        "scope": evidence.get("scope", ""),
        "scope_note": evidence.get("scope_note", ""),
        "conditions": evidence.get("conditions") or [],
        "attention": evidence.get("attention") or {},
        "attention_note": "关注程度是排查排序提示，不是风险等级、不是概率。",
        "uncertainties": risk.get("uncertainties") or qualitative.get("uncertainties") or [],
        "missing_key_data": evidence.get("missing_key_data") or [],
        "decisive_missing": evidence.get("decisive_missing") or [],
        "study_area_readiness": {
            "conclusion": readiness.get("conclusion", ""),
            "rule": readiness.get("rule", ""),
            "quantitative_data_conditions_met": readiness.get("quantitative_data_conditions_met"),
            "cross_region_reference_allowed": readiness.get("cross_region_reference_allowed"),
            "cross_region_policy": readiness.get("cross_region_policy", ""),
        },
    }


def _reasoning_section(state: dict, evidence: dict) -> dict:
    risk = state.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    steps = []
    for item in qualitative.get("basis") or []:
        if not isinstance(item, dict):
            continue
        steps.append(
            {
                "rule": item.get("rule", ""),
                "signal": item.get("signal", ""),
                "detail": item.get("detail", ""),
                "role": item.get("role", ""),
            }
        )
    return {
        "id": "reasoning",
        "title": "推理过程",
        "steps": steps,
        "level_reason": evidence.get("level_reason", ""),
        "cross_check": evidence.get("cross_check"),
        "quantitative_gate": risk.get("quantitative_gate"),
        "revision_response": risk.get("revision_response") or {},
        "professional_sources": evidence.get("professional_sources") or [],
        "note": "每一步都对应一条可核验的条件或判据；没有依据的推断不写进推理链。",
    }


def _advice_section(state: dict, advice: dict, evidence: dict) -> dict:
    # 条件 key → 中文名（建议挂的是 key，界面上要给中文）
    factor_labels: dict[str, str] = {}
    for condition in (evidence or {}).get("conditions") or []:
        if isinstance(condition, dict) and condition.get("key"):
            factor_labels[str(condition["key"])] = str(condition.get("label") or condition["key"])

    items = []
    for item in (advice or {}).get("advice") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        kind = _classify_advice(text)
        items.append(
            {
                "kind": "其他" if kind == "未分类" else kind,
                "kind_source": "keyword",
                "text": text,
                "kb_ref": item.get("kb_ref", ""),
                "basis_label": item.get("basis_label", ""),
                "hazard_factors": [factor_labels.get(str(f), str(f)) for f in (item.get("hazard_factors") or [])],
                "is_formal": False,
                "review_status": (advice or {}).get("review_status", "ai_draft"),
            }
        )

    # 第五类"后续数据调查"：直接由研判列出的缺口生成（不是编出来的建议）
    gaps: list[str] = []
    for label in list(evidence.get("decisive_missing") or []) + list(evidence.get("missing_key_data") or []):
        if label and f"补充「{label}」的观测或数据" not in gaps:
            gaps.append(f"补充「{label}」的观测或数据")
    for name in evidence.get("environment_unavailable") or []:
        text = f"接通或替代不可用的数据源：{name}"
        if text not in gaps:
            gaps.append(text)
    if evidence.get("terrain_available") is False and evidence.get("terrain_reason"):
        gaps.append(f"地形数据不可用（{evidence.get('terrain_reason')}），需补充 DEM 或替代地形源")
    for text in gaps[:12]:
        items.append(
            {
                "kind": "后续数据调查",
                "kind_source": "derived_from_gaps",
                "text": text,
                "kb_ref": "",
                "basis_label": "依据：本次研判列出的数据缺口",
                "hazard_factors": [],
                "is_formal": False,
                "review_status": "ai_draft",
            }
        )

    return {
        "id": "advice",
        "title": "防灾减灾建议",
        "kinds": list(ADVICE_KINDS),
        "items": items,
        "notices": list((advice or {}).get("notices") or []),
        "generated_by": (advice or {}).get("generated_by", ""),
        "note": "全部为待人工审核的 AI 草稿；阈值只在依据里找得到出处时才出现。",
    }


def _evidence_section(state: dict, evidence: dict, research: dict) -> dict:
    data = state.get("data_result") or {}
    historical = data.get("historical_evidence") or {}
    scope = historical.get("region_scope") or {}
    scope_mode = str(scope.get("mode") or "unspecified")
    is_local = scope_mode == "spatial"

    local_cases = [
        {
            "event_id": case.get("event_id", ""),
            "time": case.get("time", ""),
            "region": case.get("region", ""),
            "source_name": case.get("source_name", ""),
            "source_link": case.get("source_link", ""),
            "is_local": is_local,
        }
        for case in (historical.get("reference_cases") or [])[:12]
        if isinstance(case, dict)
    ]
    cross_cases = [{**case, "is_local": False} for case in (evidence.get("cross_region_analogs") or []) if isinstance(case, dict)]

    sources = [
        {"name": "历史事件目录", "kind": "catalog", "available": True, "scope": scope_mode},
        {
            "name": "地形（SRTM DEM）",
            "kind": "terrain",
            "available": bool(evidence.get("terrain_available")),
            "note": evidence.get("terrain_reason", ""),
        },
        {
            "name": "当前环境（降水/气象）",
            "kind": "environment",
            "available": bool(evidence.get("environment_available")),
            "note": "模型回算/再分析，非站点实测",
        },
        {
            "name": "遥感/土地覆盖",
            "kind": "remote_sensing",
            "available": bool(evidence.get("remote_sensing") or evidence.get("land_cover")),
        },
    ]

    classes = (research or {}).get("evidence_classes") or {}
    return {
        "id": "evidence",
        "title": "证据与数据来源",
        "local": {
            "available": bool(local_cases) and is_local,
            "case_count": int(historical.get("case_count") or 0),
            "region_scope": scope,
            "cases": local_cases,
            "note": "只有空间口径（研究区内）才标 is_local=true；其它口径的案例不当作本地证据。",
        },
        "cross_region": {
            "available": bool(cross_cases),
            "cases": cross_cases,
            "note": "跨区参考：仅供机理对照，不计入本区案例数、不参与定级、不得作为本地结论。",
        },
        "academic": (research or {}).get("academic") or (classes.get("academic") or {}),
        "unverified": (research or {}).get("unverified") or (classes.get("unverified") or {}),
        # 外部文献（阶段 19 / P5）：与研究区证据分开，一律 scope=reference_only
        "literature": (research or {}).get("literature") or (classes.get("literature") or {}),
        "criteria": (research or {}).get("criteria") or [],
        "data_sources": sources,
        "gaps": (research or {}).get("gaps") or [],
    }


def _agent_status(agent: str, state: dict, report: dict) -> str:
    """把内部状态映射成产品要求的五种状态。"""
    status = str((state.get("agent_status") or {}).get(agent, "not_run"))
    if agent in (state.get("failed_agents") or []) or status == "failed":
        return "failed"
    if agent in (state.get("skipped_agents") or []) or status == "skipped":
        return "skipped"
    if status in ("", "not_run"):
        return "waiting"
    if status in ("partial", "uncertain"):
        return "partial"
    return "completed"


def _agent_summary(agent: str, state: dict, evidence: dict) -> str:
    if agent == AGENT_DATA:
        processed = (state.get("data_result") or {}).get("processed_data") or {}
        region_filter = processed.get("region_filter") or {}
        return (
            f"按『{region_filter.get('mode', '未标注')}』口径命中 {region_filter.get('matched', 0)} 条目录事件"
            f"（文本命中 {region_filter.get('text_matched', 0)} 条，其中区外 {region_filter.get('text_matched_outside_area', 0)} 条已剔除）"
        )
    if agent == AGENT_RESEARCH:
        research = state.get("research_result") or {}
        classes = research.get("evidence_classes") or {}
        return (
            f"本地证据 {'有' if (classes.get('local') or {}).get('available') else '无'}；"
            f"跨区参考 {len((classes.get('cross_region') or {}).get('cases') or [])} 条；"
            f"学术依据 {(classes.get('academic') or {}).get('count', 0)} 条；"
            f"未核实 {(classes.get('unverified') or {}).get('count', 0)} 条"
        )
    if agent == AGENT_RISK:
        return (
            f"研判路径 {evidence.get('assessment_path') or '未标注'}；"
            f"正式等级 {evidence.get('formal_risk_level')}；证据充分度 {evidence.get('evidence_sufficiency_label') or '未标注'}"
        )
    if agent == AGENT_SIMULATION:
        sim = state.get("simulation_result") or {}
        info = sim.get("model_info") or {}
        return f"情景 {len(sim.get('simulation_results') or [])} 个；真实预测={bool(info.get('is_real_prediction'))}"
    if agent == AGENT_WARNING:
        warn = state.get("warning_result") or {}
        alert = warn.get("alert") or {}
        return f"预警草稿等级 {alert.get('warning_level') or '无'}；仅演练稿={bool(alert.get('mock_only'))}"
    if agent == AGENT_FEEDBACK:
        fb = state.get("feedback_result") or {}
        summary = fb.get("summary") or {}
        return (
            f"复核结论 {fb.get('status') or '未跑'}；问题 {summary.get('issue_count', 0)} "
            f"条，其中需人工 {summary.get('needs_human_review_count', 0)} 条"
        )
    return ""


def _agent_records_section(state: dict, report: dict, evidence: dict) -> dict:
    call_log = state.get("agent_call_log") or []
    records = []
    for agent in AGENT_ORDER:
        attempts = [c for c in call_log if isinstance(c, dict) and c.get("agent") == agent]
        records.append(
            {
                "agent": agent,
                "cn_name": AGENT_CN_NAME.get(agent, agent),
                "status": _agent_status(agent, state, report),
                "attempts": len(attempts),
                "elapsed_s": round(sum(float(c.get("elapsed_s") or 0) for c in attempts), 2),
                "summary": _agent_summary(agent, state, evidence),
            }
        )
    return {
        "id": "agent_records",
        "title": "智能体执行记录",
        "records": records,
        "status_vocabulary": {
            "waiting": "等待执行",
            "running": "正在执行",
            "completed": "已完成",
            "partial": "部分完成",
            "failed": "执行失败",
            "skipped": "已跳过",
        },
        "note": "同步执行下不会出现『正在执行』；异步运行接入后由进度通道提供。",
    }


#: 条件 → "要补什么数据"的具体说法（只说缺什么，不给阈值）
_DATA_REQUEST_HINTS = {
    "rainfall_now": "逐小时降雨序列（建议至少 72 小时，含起止时间与雨量计位置）",
    "rainfall_history": "本区历史降雨触发记录（时间与位置可核）",
    "steep_slope": "更高分辨率 DEM 或坡度实测（说明是窗口平均还是点位）",
    "slope_band": "坡度数据（DEM 或实测），并说明统计口径",
    "new_snow": "24 小时新雪与积雪厚度观测（含观测时间与站点）",
    "snow_depth": "积雪厚度观测",
    "temperature": "气温序列（升温过程）",
    "aspect": "坡向数据",
    "soil_moisture": "土壤含水率监测",
    "crack": "危岩裂隙开度与位移监测",
    "freeze_thaw": "冻融循环或振动扰动记录",
    "channel_gradient": "沟道纵比降（DEM 水文分析或实测）",
    "catchment": "汇水面积",
    "sediment": "物源补给调查（松散物源量与分布）",
    "water_level": "冰湖水位、坝高、库容与坝体结构（这是冰湖溃决判定的硬前提）",
    "lake_volume": "冰湖库容",
    "ice_dynamics": "冰川活跃度与冰崩入湖判定",
    "historical": "本区历史灾害记录（时间、位置精度、来源）",
}


def _data_requests(state: dict, evidence: dict, risk: dict, research: dict) -> list[dict]:
    """要更准还需要补什么数据——按"缺哪个条件"逐条给，并说明为什么需要。"""
    qualitative = (risk or {}).get("qualitative") or {}
    requests: list[dict] = []
    seen: set[str] = set()

    def add(key: str, label: str, reason: str) -> None:
        if key in seen:
            return
        seen.add(key)
        requests.append(
            {
                "key": key,
                "item": label,
                "why": reason,
                "hint": _DATA_REQUEST_HINTS.get(key, "该条件的实测或可核验资料"),
                "priority": "decisive" if key in {"rainfall_now", "steep_slope", "slope_band", "new_snow", "water_level"} else "supporting",
            }
        )

    for condition in qualitative.get("conditions") or []:
        if not isinstance(condition, dict) or condition.get("status") != "unknown":
            continue
        key = str(condition.get("key") or "")
        add(key, str(condition.get("label") or key), str(condition.get("evidence") or "")[:160])

    data = state.get("data_result") or {}
    environment = data.get("environment") or {}
    terrain = data.get("terrain") or {}
    for item in environment.get("unavailable") or []:
        name = str((item or {}).get("name") or "")
        if name:
            add(f"source:{name}", f"数据源不可用：{name}", str((item or {}).get("reason") or "")[:160])
    if terrain and not terrain.get("available"):
        add("terrain", "地形（DEM）", str(terrain.get("reason") or "地形取数不可用")[:160])

    user = qualitative.get("user_provided") or {}
    for caveat in user.get("caveats") or []:
        add(f"caveat:{caveat}", f"用户已声明待核实：{caveat}", "用户原文提示该信息尚未核实")

    return requests[:12]


#: 定性条件信号 → 中文说法与排序值（只用于展示；"高"目前不会由研判产生——没有标定模型不越级）
_LEVEL_CN = {"high": "高", "medium": "中等", "low": "低", "undetermined": "无法判断", "": "无法判断"}
_LEVEL_RANK = {"low": 1, "medium": 2, "high": 3}


def _projection_section(state: dict, evidence: dict, risk: dict) -> dict:
    """推演结果：按现有条件继续发展，可能出现什么情况。

    有情景推演（Simulation 腿）就列情景；没有就做**条件推演**——把"决定性条件是否成立"
    翻译成"若条件持续会怎样"。两种都明确标注：**不是预测**（参数未标定、未独立验证）。
    """
    sim = state.get("simulation_result") or {}
    results = sim.get("simulation_results") or []
    qualitative = (risk or {}).get("qualitative") or {}
    level = str(qualitative.get("risk_level") or "")
    zones = ((state.get("data_result") or {}).get("danger_zones") or {}).get("zones") or []

    items: list[dict] = []
    definitions = sim.get("scenario_definitions") or []
    if results or definitions:
        mode = "情景推演"
        for index, item in enumerate(results[:4] or definitions[:4], start=1):
            if not isinstance(item, dict):
                continue
            # 专业情景推演把完整情景放在 `qualitative` 里（标题/前提/演化/假设/缺口）；
            # 老格式直接放在条目上。两种都认，取不到就用"情景N"。
            qualitative = item.get("qualitative")
            source = qualitative if isinstance(qualitative, dict) else item
            title = str(source.get("title") or item.get("title") or "").strip() or f"情景{index}"
            evolution = [str(line) for line in (source.get("evolution") or []) if str(line).strip()]
            assumptions = [str(line) for line in (source.get("assumptions") or []) if str(line).strip()]
            missing = [str(line) for line in (source.get("missing_data") or item.get("missing_data") or []) if str(line).strip()]
            items.append(
                {
                    "title": title,
                    "trigger": str(source.get("premise") or item.get("premise") or item.get("trigger") or ""),
                    "outcome": "；".join(evolution) or str(item.get("expected_outcome") or item.get("result") or ""),
                    "assumptions": assumptions[:3],
                    "missing": missing[:3],
                    "severity": str(item.get("severity_level") or ""),
                }
            )
    else:
        mode = "条件推演"
        if level == "medium":
            items.append(
                {
                    "title": "若当前条件持续",
                    "trigger": "决定性条件已具备（见研判明细）",
                    "outcome": "形成条件具备，需按中等关注度布设巡查与监测；条件继续发展时应及时复核",
                    "severity": "medium",
                }
            )
        elif level == "low":
            items.append(
                {
                    "title": "若当前条件持续",
                    "trigger": "决定性条件被现有证据否定",
                    "outcome": "按现有数据暂未发现形成条件，但仍需持续监测（不等于无风险）",
                    "severity": "low",
                }
            )
        else:
            items.append(
                {
                    "title": "若当前条件持续",
                    "trigger": "决定性条件缺数据",
                    "outcome": "无法判断条件持续后的演化——先补齐「需要补充的数据」里的决定性项",
                    "severity": "undetermined",
                }
            )
        if zones:
            items.append(
                {
                    "title": "重点关注区域",
                    "trigger": f"识别到 {len(zones)} 个候选片区",
                    "outcome": "这些片区是候选关注区，不是已确认的高风险区",
                    "severity": "",
                }
            )

    return {
        "id": "projection",
        "title": "推演结果",
        "mode": mode,
        "items": items,
        "note": "推演不是预测：模型参数未标定、未独立验证；用于说明「条件持续时需要关注什么」。",
    }


def _conclusion_section(state: dict, evidence: dict, risk: dict, requests: list[dict]) -> dict:
    """结论先行：一句话说清"是什么结论、凭什么、还缺什么"。"""
    from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME

    hazard = str(state.get("hazard_type") or "")
    outcome = (risk or {}).get("assessment_outcome") or derive_outcome(risk, state.get("data_result"))
    qualitative = (risk or {}).get("qualitative") or {}
    signal = str(qualitative.get("risk_level") or "")
    label = str(outcome.get("label") or "")

    level_code = signal if signal in _LEVEL_RANK else "undetermined"
    level_cn = _LEVEL_CN.get(level_code, "无法判断")
    if outcome.get("outcome") == "assessed":
        headline = f"{HAZARD_CN_NAME.get(hazard, hazard)}：危险性研判为{level_cn}（定性）"
    else:
        headline = f"{HAZARD_CN_NAME.get(hazard, hazard)}：{label}"

    decisive_missing = [str(item) for item in (qualitative.get("decisive_missing") or [])][:5]
    user = qualitative.get("user_provided") or {}
    return {
        "id": "conclusion",
        "title": "总结论",
        "headline": headline,
        "level_code": level_code,
        "level_cn": level_cn,
        "level_rank": _LEVEL_RANK.get(level_code, 0),
        "level_scale": ["低", "中等", "高"],
        "level_note": "定性危险性研判，不是正式风险等级（正式等级需标定过的定量模型）。",
        "outcome": outcome,
        "condition_signal": {
            "level": signal,
            "reason": str(qualitative.get("level_reason") or ""),
            "note": "条件信号是定性研判的结论，不是正式风险等级，也不是概率。",
        },
        "formal_level": str((risk or {}).get("formal_risk_level") or "undetermined"),
        "formal_level_note": "正式等级需标定过的定量模型；本项目目前没有，因此保持未定级。",
        "key_gaps": decisive_missing,
        "top_requests": [item["item"] for item in requests[:5]],
        "user_provided": user,
        "banner": (
            "本次研判使用了**用户提供的模拟/构造数据**，不代表真实观测；结论仅在该假设下成立。"
            if user.get("is_simulated")
            else ("本次研判使用了**用户提供的数据**（未经平台核验）。" if user.get("provided") else "")
        ),
        "note": "先看结论；逐条件依据、证据与智能体执行过程在下方，可按需展开。",
    }


def build_report_document(state: dict, report: dict, evidence: dict | None = None, advice: dict | None = None) -> dict:
    """把既有事实整理成八段式文档（只重排，不新增结论）。"""
    evidence = evidence if evidence is not None else (report.get("evidence_summary") or {})
    advice = advice if advice is not None else (report.get("response_advice") or {})
    research = report.get("research_evidence") or {}
    risk = state.get("risk_result") or {}
    if report.get("study"):
        study = report["study"]
        agents = _agent_records_section(state, report, evidence)
        agents["records"] = [r for r in agents["records"] if r["attempts"]]
        checks = study.get("audit", [])
        summaries = {
            "data_agent": f"核验研究资料 {len(study['sources'])} 份，空间补充清单命中 {len(study.get('inventory', []))} 份。",
            "research_agent": study["summary"],
            "feedback_agent": f"复核通过 {sum(bool(c['passed']) for c in checks)} / {len(checks)} 项。",
        }
        for record in agents["records"]:
            if record["status"] == "completed":
                record["summary"] = summaries.get(record["agent"], record["summary"])
        sections = [{"id": "study", **study}]
        if study.get("radius_km"):
            area = _study_area_section(state, evidence)
            area["map"]["static_image_url"] = ""
            sections.append(area)
        if agents["records"]:
            sections.append(agents)
        sections.append({"id": "export", "title": "导出"})
        return {
            "schema": SCHEMA,
            "generated_at": report.get("finished_at", ""),
            "sections": sections,
            "disclaimer": "仅用于科研复核。现场实时研判已跳过，未生成预警。",
            "capability_limits": report.get("capability_limits", []),
        }

    overview = {
        "id": "overview",
        "title": "一、任务概览",
        "event_id": report.get("event_id", ""),
        "hazard_type": report.get("hazard_type", ""),
        "region": report.get("region", ""),
        "research_goal": state.get("user_request", "") or "（用户未填写研究内容）",
        "task_type": report.get("task_type", ""),
        "task_status": report.get("task_status", ""),
        "finished_at": report.get("finished_at", ""),
        "analysis_time": report.get("analysis_time", ""),
        "plan_rationale": (report.get("execution_summary") or {}).get("plan_rationale", ""),
        "human_review_required": bool(report.get("human_review_required")),
        "key_points": [
            f"任务终态：{report.get('task_status', '')}",
            f"正式等级：{evidence.get('formal_risk_level', 'undetermined')}（{evidence.get('level_reason', '')[:80]}）",
            f"证据充分度：{evidence.get('evidence_sufficiency_label') or '未标注'}",
            f"待补数据项：{len(evidence.get('missing_key_data') or [])} 项",
            f"反馈复核：{(state.get('feedback_result') or {}).get('status', '未跑')}",
        ],
    }

    requests = _data_requests(state, evidence, risk, research)
    conclusion = _conclusion_section(state, evidence, risk, requests)
    data_requests_section = {
        "id": "data_requests",
        "title": "需要补充的数据",
        "items": requests,
        "note": "补齐这些数据后，相应条件才可能从'未知'变成有依据，结论会更精确；没有数据时系统不会替你猜。",
    }

    # 任务概览并进"研究区基本情况"（每个灾种重复一遍没有意义）
    study_area_section = _study_area_section(state, evidence)
    study_area_section["task_overview"] = {
        "research_goal": overview.get("research_goal", ""),
        "task_status": overview.get("task_status", ""),
        "finished_at": overview.get("finished_at", ""),
        "human_review_required": overview.get("human_review_required", False),
    }

    sections = [
        # 结论先行（阶段 20）：总结论 → 建议 → 需要补什么 → 推演 → 基本情况 → 明细（折叠）
        conclusion,
        _advice_section(state, advice, evidence),
        data_requests_section,
        _projection_section(state, evidence, risk),
        study_area_section,
        _hazard_section(state, evidence),
        _reasoning_section(state, evidence),
        _evidence_section(state, evidence, research),
        _agent_records_section(state, report, evidence),
        {
            "id": "export",
            "title": "导出",
            "formats": [
                {"id": "json", "label": "JSON（完整结构）", "available": True},
                {"id": "markdown", "label": "Markdown（摘要）", "available": True},
                {"id": "print", "label": "打印 / 另存为 PDF", "available": True, "note": "浏览器打印样式导出，不引入新依赖"},
            ],
            "note": "导出内容与本报告一致；AI 建议草稿在人工审核通过前不作为正式建议导出。",
        },
    ]

    return {
        "schema": SCHEMA,
        "generated_at": report.get("finished_at", ""),
        "sections": sections,
        "disclaimer": "本报告只重排上游交付物中的事实，不新增结论；证据不足处保留缺口。",
        "capability_limits": report.get("capability_limits") or [],
    }


__all__ = ["ADVICE_KINDS", "SCHEMA", "build_report_document"]
