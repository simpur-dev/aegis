"""
result_check_node：对刚完成的专业 Agent 交付物做结构化核验（全确定性）

【核验项（第六节调度规则）】
  1. 交付物存在且为 dict、有 status；
  2. 灾种一致性：输出灾种 ≠ 任务灾种 → HAZARD_TYPE_MISMATCH（拒绝下游）；
  3. 结构完整性：成功交付物必须含下游消费的关键键 → INVALID_AGENT_OUTPUT；
  4. 数据侧：partial+不足够 → MISSING_REQUIRED_DATA；非 Mock 过期 → STALE_DATA；
  5. Mock 红线：data.is_mock=True 但下游声称非 Mock / simulation
     is_real_prediction=True → 按致命结构错误拦截（不重试、转人工）；
  6. 业务失败状态 → 按 Agent 归类到受控错误词表（交给 retry_decision）。

【红线】只读核验：不评价业务内容对错，绝不修改风险分数/预警等级/权重阈值；
  预警等级的唯一决定来源是 Warning Agent 规则引擎。
"""

import logging
from datetime import UTC, datetime

from aegis.agents.hazards.manager_agent.progress import emit_progress
from aegis.agents.hazards.manager_agent.state import (
    AGENT_DATA,
    AGENT_FEEDBACK,
    AGENT_RESEARCH,
    AGENT_RESULT_KEY,
    AGENT_RISK,
    AGENT_SIMULATION,
    AGENT_WARNING,
    ERROR_AGENT_EXECUTION,
    ERROR_FEEDBACK_REVIEW,
    ERROR_HAZARD_MISMATCH,
    ERROR_INVALID_OUTPUT,
    ERROR_MISSING_DATA,
    ERROR_SIMULATION_FAILURE,
    ERROR_STALE_DATA,
    ERROR_WARNING_VALIDATION,
    PARTIAL_STATUSES,
    SUCCESS_STATUSES,
    ManagerState,
)

log = logging.getLogger("aegis.agents.hazards.manager_agent.nodes.result_check_node")

# 各 Agent "成功交付物"必须包含的关键键（下游实际消费字段，以真实代码为准）
REQUIRED_KEYS = {
    AGENT_DATA: ["processed_data", "data_quality"],
    # 研究腿：四类证据必须都在（可以是空的，但必须如实分开呈现）
    AGENT_RESEARCH: ["evidence_classes"],
    AGENT_RISK: ["assessment"],
    AGENT_SIMULATION: ["simulation_results", "model_info"],
    AGENT_WARNING: ["alert"],
    AGENT_FEEDBACK: ["feedback_items", "status"],
}

# 业务失败状态 → 错误类型（受控词表映射）
BIZ_FAILURE_ERROR_TYPE = {
    AGENT_DATA: {"failed": ERROR_AGENT_EXECUTION},
    AGENT_RESEARCH: {"failed": ERROR_AGENT_EXECUTION},
    AGENT_RISK: {"failed": ERROR_AGENT_EXECUTION, "insufficient_data": ERROR_MISSING_DATA},
    AGENT_SIMULATION: {"failed": ERROR_SIMULATION_FAILURE, "insufficient_data": ERROR_SIMULATION_FAILURE},
    AGENT_WARNING: {
        "validation_failed": ERROR_WARNING_VALIDATION,
        "insufficient_data": ERROR_MISSING_DATA,
        "failed": ERROR_AGENT_EXECUTION,
    },
    AGENT_FEEDBACK: {"failed": ERROR_FEEDBACK_REVIEW},
}


def _output_hazard(agent: str, output: dict) -> str:
    """按各 Agent 实际交付物结构提取灾种标识（顶层优先；Warning 回退 alert 内嵌）。"""
    top = str(output.get("hazard_type", "") or "")
    if top:
        return top
    if agent == AGENT_WARNING:
        return str(((output.get("alert") or {}).get("hazard_type")) or "")
    return ""


def _parse_iso(ts: str):
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except (ValueError, TypeError):
        return None


def _data_special_checks(state: ManagerState, output: dict) -> tuple:
    """Data 交付物专属核验：充分性与时效。

    返回 (error_type, message, non_retryable) 或 ('', '', False)。
    `non_retryable=True` 表示重试改变不了结果（区域无法定位就是这一类：
    同样的输入再跑一遍还是定位不出来），由 retry_decision 直接进入终局处置。
    """
    status = str(output.get("status", ""))
    # partial：以 Data Agent 自报的充分性为准（不替它猜）
    if status == "partial":
        suff = output.get("data_sufficiency") or {}
        if not suff.get("sufficient", False):
            data_source = str((output.get("processed_data") or {}).get("data_source") or "")
            # 区域无法定位 / 目录文件缺失都是确定性失败：重试只会把同一条路再走一遍
            non_retryable = data_source in {"region_unresolved", "catalog_missing"}
            return (
                ERROR_MISSING_DATA,
                f"数据部分可用但自报不足以支撑评估：{suff.get('reason', '')}",
                non_retryable,
            )
    # 时效检查：仅对非 Mock 数据（Mock 时间戳固定，检查会系统性误报——
    # 与 Data/Feedback Agent 既有约定一致）
    proc = output.get("processed_data") or {}
    if proc.get("is_mock") is False:
        from aegis.agents.hazards.config import MANAGER_DATA_MAX_AGE_HOURS

        raw_ts = proc.get("fetch_timestamp") or ((proc.get("events") or [{}])[0].get("time", ""))
        ts = _parse_iso(raw_ts)
        if ts is None:
            return (ERROR_INVALID_OUTPUT, "非 Mock 数据缺少可解析的 fetch_timestamp/time", False)
        age_h = (datetime.now(UTC) - ts).total_seconds() / 3600.0
        if age_h > MANAGER_DATA_MAX_AGE_HOURS:
            return (ERROR_STALE_DATA, f"数据已过期：获取于 {ts.date()}（{age_h:.0f}h 前，阈值 {MANAGER_DATA_MAX_AGE_HOURS}h）", False)
    return ("", "", False)


def _mock_redline(agent: str, state: ManagerState, output: dict) -> tuple:
    """Mock/Real 一致性核验：冒充真实的交付物按致命错误拦截（不重试）。"""
    data_mock = ((state.get("data_result") or {}).get("processed_data") or {}).get("is_mock")
    if agent == AGENT_SIMULATION and (output.get("model_info") or {}).get("is_real_prediction") is True:
        return (True, "红线违规：Mock 环境的模拟结果声称 is_real_prediction=True")
    if agent == AGENT_RISK and data_mock is True and (output.get("model_info") or {}).get("is_mock") is False:
        return (True, "红线违规：上游为 Mock 数据，风险结果却声称非 Mock 计算")
    if agent == AGENT_WARNING and data_mock is True and (output.get("alert") or {}).get("mock_only") is False:
        return (True, "红线违规：上游为 Mock 数据，预警对象却声称非 Mock（mock_only=False）")
    return (False, "")


def _build_advice_for_audit(state: ManagerState) -> dict:
    """Risk 完成后立即生成建议草稿（供 Feedback 核查；失败如实留空，不伪造）。"""
    try:
        from aegis.agents.hazards.manager_agent.nodes.finalize_node import _build_response_advice

        return _build_response_advice(state)
    except Exception as exc:  # 建议是增强项：失败不阻断闭环，但必须让反馈看得到"没生成"
        log.warning("[Manager/Check] 建议草稿生成失败: %s", exc)
        return {
            "advice": [],
            "knowledge_refs": [],
            "generated_by": "none",
            "llm_used": False,
            "notices": [f"建议草稿生成失败：{type(exc).__name__}"],
            "kb_version": "",
            "review_status": "ai_draft",
            "is_formal": False,
        }


def result_check_node(state: ManagerState) -> dict:
    """核验 current_agent 刚返回的交付物，产出 check_result（供确定性路由）。"""
    agent = state.get("current_agent", "")
    if not agent:
        return {"check_result": state.get("check_result") or {"verdict": "ok", "agent": ""}}

    # dispatch 阶段调用异常 → 结论已写好（带 from_dispatch_exception 标记），透传给路由
    prev = state.get("check_result") or {}
    if prev.get("agent") == agent and prev.get("verdict") == "failed" and prev.get("from_dispatch_exception"):
        return {}

    raw_output = state.get(AGENT_RESULT_KEY[agent])
    output = raw_output if isinstance(raw_output, dict) else {}
    updates: dict = {
        "agent_status": dict(state.get("agent_status") or {}),
        "completed_agents": list(state.get("completed_agents") or []),
        "failed_agents": list(state.get("failed_agents") or []),
        "pending_agents": list(state.get("pending_agents") or []),
        "error_history": list(state.get("error_history") or []),
    }

    status = str(output.get("status", ""))
    verdict, error_type, message, fatal = "ok", "", "", False
    # 确定性失败标记（区域无法定位/目录缺失）：重试改变不了结果
    non_retryable = False

    # ---- 1. 空交付物 / 无 status ----
    if not output or not status:
        verdict, error_type = "failed", ERROR_INVALID_OUTPUT
        message = f"{agent} 返回缺少 status 字段或交付物为空"
    else:
        # ---- 2. 灾种一致性 ----
        out_h = _output_hazard(agent, output)
        if status in SUCCESS_STATUSES[agent] | PARTIAL_STATUSES.get(agent, set()) and out_h and out_h != state.get("hazard_type", ""):
            verdict, error_type, fatal = "failed", ERROR_HAZARD_MISMATCH, True
            message = f"{agent} 输出灾种'{out_h}'与任务灾种'{state.get('hazard_type')}'不一致"
        # ---- 3. 业务失败状态 ----
        elif status not in SUCCESS_STATUSES[agent] | PARTIAL_STATUSES.get(agent, set()):
            verdict = "failed"
            error_type = BIZ_FAILURE_ERROR_TYPE.get(agent, {}).get(status, ERROR_AGENT_EXECUTION)
            detail = (
                output.get("error_message") or output.get("unsupported_reason") or output.get("missing_info") or output.get("reasons") or ""
            )
            message = f"{agent} 状态={status}：{str(detail)[:200]}"
        else:
            # ---- 4. 成功态交付物：结构完整性（键存在性核验；
            #      如 feedback_items=[] 这类"合法空结果"属语义问题，归 Feedback Agent 判）----
            missing_keys = [k for k in REQUIRED_KEYS.get(agent, []) if k not in output or output[k] is None or output[k] == ""]
            if missing_keys:
                verdict, error_type = "failed", ERROR_INVALID_OUTPUT
                message = f"{agent} 交付物缺少关键键: {missing_keys}"
            else:
                # ---- 5. Mock 红线（致命，不重试）----
                fatal, redline_msg = _mock_redline(agent, state, output)
                if fatal:
                    verdict, error_type, message = "failed", ERROR_INVALID_OUTPUT, redline_msg
                # ---- 6. Data 专属：充分性 / 时效 ----
                elif agent == AGENT_DATA:
                    error_type, message, non_retryable = _data_special_checks(state, output)
                    verdict = "failed" if error_type else "ok"

    if verdict == "ok":
        if updates["pending_agents"] and updates["pending_agents"][0] == agent:
            updates["pending_agents"] = updates["pending_agents"][1:]
        if agent not in updates["completed_agents"]:
            updates["completed_agents"].append(agent)
        # 状态原值登记（不覆盖为"success"——保留各 Agent 语义）
        updates["agent_status"][agent] = status

        # ---- 阶段 18：建议草稿必须在反馈之前生成 ----
        # 现状审计的缺陷：建议在 finalize 才生成，而反馈在它之前跑完 → 建议永远审不到。
        # Risk 一成功就生成建议，Feedback 才有机会核"建议有没有挂到危险因素、阈值有没有依据"。
        if agent == AGENT_RISK:
            updates["advice_result"] = _build_advice_for_audit(state)
        # 区域一致性提示（非致命）：上下文 region 与数据实际区域冲突仅记录
        _region_note(state, agent, output, updates)

        # ---- Phase 7：运行时动态路由（基于刚完成的交付物）----
        adjustments = list(state.get("dynamic_adjustments") or [])
        pending = list(updates["pending_agents"])
        skipped = list(updates.get("skipped_agents", state.get("skipped_agents") or []))
        completed = list(updates["completed_agents"])
        user_request = str(state.get("user_request") or "")
        text = user_request.lower()
        sim_keywords = ("模拟", "情景", "推演", "演化", "scenario", "simulation")
        user_wants_sim = any(k in text for k in sim_keywords)
        before_pending = list(pending)

        # Risk 降级为定性研判 → 仅当用户未明确要求模拟时跳过 Simulation
        if agent == AGENT_RISK:
            path = str(
                output.get("assessment_path")
                or (output.get("qualitative") or {}).get("assessment_path")
                or output.get("assessment_mode")
                or ""
            )
            is_qualitative = "qualitative" in path.lower()
            require_simulation = bool(state.get("require_simulation"))
            if is_qualitative and AGENT_SIMULATION in pending and not user_wants_sim and not require_simulation:
                pending = [a for a in pending if a != AGENT_SIMULATION]
                if AGENT_SIMULATION not in skipped:
                    skipped.append(AGENT_SIMULATION)
                updates["skipped_agents"] = skipped
                adjustments.append(
                    {
                        "when": "after_risk",
                        "agent": AGENT_SIMULATION,
                        "action": "skip",
                        "trigger": "risk_qualitative_and_no_explicit_sim_request",
                        "reason": "Risk 降级为定性研判且用户未明确要求模拟，跳过 Simulation（定性情景推演仍可由用户显式请求）",
                        "before_pending": before_pending,
                        "after_pending": list(pending),
                    }
                )
            missing = (
                output.get("missing_info")
                or (output.get("qualitative") or {}).get("decisive_missing")
                or (output.get("qualitative") or {}).get("missing_key_data")
                or []
            )
            if missing:
                adjustments.append(
                    {
                        "when": "after_risk",
                        "agent": AGENT_RISK,
                        "action": "note",
                        "trigger": "risk_missing_data",
                        "reason": f"风险研判记录数据缺口：{list(missing)[:3]}",
                        "before_pending": before_pending,
                        "after_pending": list(pending),
                    }
                )

        # Data 完成 → 仅在满足准入条件时动态追加 Simulation
        if agent == AGENT_DATA and not (state.get("research_intent") or {}).get("study_kind"):
            intent = state.get("research_intent") or {}
            triggers = list(intent.get("triggers") or [])
            focus = str(intent.get("focus") or "")
            data_suff = bool((output.get("data_sufficiency") or {}).get("sufficient", True))
            risk_kw_present = any(k in text for k in ("风险", "成因", "机制", "risk", "cause"))
            warn_kw_present = any(k in text for k in ("预警", "防范", "建议", "warning"))
            is_history_only = focus == "case_comparison" and not risk_kw_present and not user_wants_sim and not warn_kw_present
            wants_sim = user_wants_sim or ("outburst" in triggers)
            if (
                wants_sim
                and data_suff
                and not is_history_only
                and AGENT_SIMULATION not in pending
                and AGENT_SIMULATION not in completed
                and AGENT_SIMULATION not in skipped
            ):
                # 依赖：Risk 必须已调度/完成在 Simulation 之前；Simulation 插入到 Warning 之前
                if AGENT_WARNING in pending:
                    idx = pending.index(AGENT_WARNING)
                    pending = [*pending[:idx], AGENT_SIMULATION, *pending[idx:]]
                else:
                    pending = [*pending, AGENT_SIMULATION]
                adjustments.append(
                    {
                        "when": "after_data",
                        "agent": AGENT_SIMULATION,
                        "action": "add",
                        "trigger": "outburst_or_explicit_sim_request_with_sufficient_data",
                        "reason": "研究意图/数据满足 Simulation 准入条件，动态追加 Simulation（Risk 将先于其执行）",
                        "before_pending": before_pending,
                        "after_pending": list(pending),
                    }
                )
        updates["pending_agents"] = pending
        updates["dynamic_adjustments"] = adjustments
    else:
        if fatal:
            # 灾种串线/红线冒充：重试无意义，直接移出队列记为失败（转人工）
            if updates["pending_agents"] and updates["pending_agents"][0] == agent:
                updates["pending_agents"] = updates["pending_agents"][1:]
            if agent not in updates["failed_agents"]:
                updates["failed_agents"].append(agent)
            updates["agent_status"][agent] = "failed"
        updates["error_history"].append(
            {
                "agent": agent,
                "error_type": error_type,
                "message": message,
                "fatal": fatal,
                "attempt": sum(1 for c in (state.get("agent_call_log") or []) if c.get("agent") == agent),
            }
        )

    updates["check_result"] = {
        "verdict": verdict,
        "agent": agent,
        "error_type": error_type,
        "message": message,
        "fatal": fatal,
        "status": status,
        # 确定性失败（区域无法定位/目录缺失）：重试无意义，交给 retry_decision 直接收尾
        "retryable": False if (verdict == "failed" and non_retryable) else None,
    }
    log.info(
        f"[Manager/Check] {agent}: status={status} → verdict={verdict}" + (f"（{error_type}: {message[:80]}）" if verdict != "ok" else "")
    )
    emit_progress(
        str(state.get("event_id") or ""),
        {
            "type": "agent_checked",
            "agent": agent,
            "status": status,
            "verdict": verdict,
            "error_type": error_type,
            "message": message[:300],
            "fatal": fatal,
        },
    )
    return updates


def _region_note(state: ManagerState, agent: str, output: dict, updates: dict) -> None:
    """region 上下文一致性：仅记录观察，不阻断。

    Data Agent **已**按 `region` 真实过滤历史目录（见 real_data_source.load_real_events
    的 `_match_region`）。这里记录的是"命中事件自带的 region 字段与用户输入的区域串
    写法不同"——目录里是英文行政区名（如 `Tibet Autonomous Region`），用户填的是中文，
    属口径差异，不是过滤失效。
    """
    if agent != AGENT_DATA or not state.get("region"):
        return
    events = ((output.get("processed_data") or {}).get("events")) or []
    regions = {e["region"] for e in events if isinstance(e, dict) and isinstance(e.get("region"), str) and e["region"]}
    if regions and state["region"] not in regions:
        updates["error_history"].append(
            {
                "agent": agent,
                "error_type": "REGION_CONTEXT_NOTE",
                "message": f"任务上下文区域'{state['region']}'与命中事件自带的区域字段"
                f"{sorted(regions)}写法不一致（区域过滤已生效；目录区域字段为英文行政区名，"
                f"仅作记录不阻断）",
                "fatal": False,
                "attempt": 0,
            }
        )
