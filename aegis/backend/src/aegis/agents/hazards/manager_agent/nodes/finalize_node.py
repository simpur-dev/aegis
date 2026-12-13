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

from aegis.agents.hazards.manager_agent.state import (
    AGENT_CN_NAME,
    AGENT_ORDER,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_INSUFFICIENT_DATA,
    TASK_NEED_CLARIFICATION,
    TASK_NEEDS_HUMAN_REVIEW,
    TASK_PARTIALLY_COMPLETED,
    TASK_UNSUPPORTED_HAZARD,
)

log = logging.getLogger("aegis.agents.hazards.manager_agent.nodes.finalize_node")

_TERMINAL_SET = {TASK_NEED_CLARIFICATION, TASK_UNSUPPORTED_HAZARD, TASK_INSUFFICIENT_DATA}


def _max_feedback_loops() -> int:
    from aegis.agents.hazards.config import MANAGER_MAX_FEEDBACK_LOOPS

    return int(MANAGER_MAX_FEEDBACK_LOOPS)


def _decide_task_status(state: dict) -> str:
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


def _mock_disclosure(state: dict) -> dict:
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


def _evidence_summary(state: dict) -> dict:
    """证据摘要：历史案例 + 环境可用性 + 研判路径（给前端"人话视图"直接读）。"""
    data = state.get("data_result") or {}
    historical = data.get("historical_evidence") or {}
    environment = data.get("environment") or {}
    risk = state.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    return {
        "historical_case_count": historical.get("case_count", 0),
        "historical_time_span": historical.get("time_span", {}),
        "historical_max_size": (historical.get("severity_profile") or {}).get("max_size_label", ""),
        "historical_reference_cases": (historical.get("reference_cases") or [])[:5],
        "trigger_matched_events": historical.get("matched_trigger_events", 0),
        "environment_available": bool(environment.get("available")),
        "environment_factors": environment.get("factors") or {},
        "environment_unavailable": [u.get("name") for u in (environment.get("unavailable") or [])],
        "environment_background": environment.get("background") or {},
        "assessment_path": risk.get("assessment_path", ""),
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


def _build_response_advice(state: dict) -> dict:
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
        from aegis.knowledge.response_kb import search_knowledge

        entries = search_knowledge(
            hazard_type,
            " ".join([str(state.get("user_request") or ""), str(state.get("region") or "")] + list(intent.get("triggers") or [])),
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

    # 登记人工审核单（AI 草稿，未经审核不得作为正式建议）
    review_id = ""
    try:
        from aegis.services.review import get_review_store

        item = get_review_store().create(
            event_id=str(state.get("event_id") or ""),
            hazard_type=hazard_type,
            region=str(state.get("region") or ""),
            ai_analysis={
                "risk_level": risk.get("risk_level"),
                "evidence_sufficiency": risk.get("evidence_sufficiency"),
                "level_reason": risk.get("level_reason"),
                "conditions": qualitative.get("conditions") or [],
                "scope": risk.get("scope"),
            },
            ai_advice=advice,
        )
        review_id = item["review_id"]
    except Exception as exc:
        log.warning("[Manager/Finalize] 审核单登记失败: %s", exc)

    return {
        **advice,
        "review_id": review_id,
        "review_status": "ai_draft" if review_id else "",
        "is_formal": False,  # AI 草稿永远不是正式建议
        "note": "以上为 AI 生成的待审建议草稿；经人工审核通过后才形成正式建议。",
    }


def _build_image_evidence(state: dict) -> dict:
    """用户上传图片证据（辅助证据）。无图片时返回空块（count=0）。"""
    image_ids = list(state.get("image_ids") or [])
    if not image_ids:
        return {"count": 0, "kind": "user_uploaded_image", "role": "auxiliary_evidence", "images": []}
    try:
        from aegis.agents.hazards.user_image import build_image_evidence

        return build_image_evidence(image_ids)
    except Exception as exc:
        log.warning("[Manager/Finalize] 图片证据汇总失败: %s", exc)
        return {"count": 0, "kind": "user_uploaded_image", "role": "auxiliary_evidence", "images": [], "note": f"图片证据汇总失败：{type(exc).__name__}"}


def finalize_node(state: dict) -> dict:
    task_status = _decide_task_status(state)
    retry_counts = state.get("retry_counts") or {}
    _response_advice = _build_response_advice(state)
    _image_evidence = _build_image_evidence(state)

    agent_status = {}
    for a in AGENT_ORDER:
        agent_status[a] = (state.get("agent_status") or {}).get(a, "not_run")

    report = {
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
            "completed_agents": state.get("completed_agents", []),
            "failed_agents": state.get("failed_agents", []),
            "skipped_agents": state.get("skipped_agents", []),
            "retry_counts": retry_counts,
            "total_retries": sum(retry_counts.values()),
            "feedback_loop_count": state.get("feedback_loop_count", 0),
            "agent_call_log": state.get("agent_call_log", []),
        },
        "error_history": state.get("error_history", []),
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
        "research_intent": state.get("research_intent") or {},
        "evidence_summary": _evidence_summary(state),
        # 个性化防范建议草稿（知识库依据 + LLM；未经审核，非正式建议）
        "response_advice": _response_advice,
        # 用户上传图片（辅助证据；视觉识别能力如实标注）
        "image_evidence": _image_evidence,
        "capability_limits": [
            "历史案例是经验证据，不是当前实时风险，也不是模型训练标签；结论必须结合当前环境数据判读。",
            "当前环境数据仅在平台真实接上的源（如外部降水腿/站点画像）可用时参与分析；不可用时已如实标注。",
            "定量因子引擎权重为 MOCK-v0.1、R 为原型候选公式；定性路径为显式规则，均未经专业验证。",
        ],
        "summary_text": _summary_text(state, task_status, agent_status),
    }

    # 可选 LLM 润色（llm_polish=True 时启用；失败自动走确定性兜底，
    # 只生成叙述文字，不改变任何结构化事实）
    if state.get("llm_polish"):
        report["llm_summary"], report["llm_summary_used_llm"] = _llm_polish(report)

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


def _summary_text(state: dict, task_status: str, agent_status: dict) -> str:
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
