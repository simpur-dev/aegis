"""
DataOutput 节点（面向西藏五类山地地质灾害）

职责：
  - 组装最终结构化输出（携带 hazard_type / 数据来源 / Mock 标记 / 数据充分性）
  - 标记成功/失败状态
  - 将结果写入共享 State，供下游 Risk Agent 使用

设计思想：
  Data Agent 不生成自然语言报告，只输出结构化数据。
  下游 Agent 自行决定如何使用这些数据。
"""

import logging
from typing import Any

from aegis.agents.hazards.data_agent.state import DataAgentState

log = logging.getLogger("aegis.agents.hazards.data_agent.nodes.data_output_node")


def data_output_node(state: DataAgentState) -> dict[str, Any]:
    """数据输出节点：组装结构化结果（含灾种与数据充分性标记）。"""

    data_quality = state.get("data_quality", {})
    processed_data = state.get("processed_data", {})
    missing_data = state.get("missing_data", [])
    error_message = state.get("error_message", "")
    hazard_type = state.get("hazard_type", "")

    # ---------- 判断最终状态 ----------
    is_valid = data_quality.get("is_valid", False)
    data_source = processed_data.get("data_source", "") if isinstance(processed_data, dict) else ""
    if is_valid:
        status = "success"
    elif error_message:
        status = "failed"
    else:
        status = "partial"  # 数据部分可用

    # ---------- 数据充分性评估（是否足以支撑后续风险评估）----------
    if is_valid:
        data_sufficiency = {
            "sufficient": True,
            "reason": data_quality.get("validation_reason", "数据质量合格"),
        }
    elif error_message:
        data_sufficiency = {"sufficient": False, "reason": f"数据获取失败: {error_message}"}
    elif data_source != "mock":
        # 真实历史事件目录：监测矩阵字段（降雨/坡度等）缺失是数据源性质（历史目录无实时监测），
        # 不是数据质量问题。事件/时间/位置等目录字段可用，足以支撑下游有限分析（risk 降级为低置信）。
        status = "partial"
        data_sufficiency = {
            "sufficient": True,
            "reason": (
                f"真实历史事件目录部分可用: {data_quality.get('validation_reason', '质量未达标')}；"
                f"监测矩阵字段缺失为数据源性质所致（历史目录无实时监测），"
                f"目录字段（事件/时间/位置）可用，支撑事件级有限分析"
            ),
        }
    else:
        data_sufficiency = {
            "sufficient": False,
            "reason": (
                f"数据部分可用: {data_quality.get('validation_reason', '质量未达标')}；缺失: {missing_data if missing_data else '无明细'}"
            ),
        }

    # ---------- processed_data 自描述化（下游可独立读取灾种与 Mock 标记）----------
    processed_data_out = dict(processed_data) if isinstance(processed_data, dict) else {}
    processed_data_out["hazard_type"] = hazard_type
    processed_data_out["is_mock"] = processed_data_out.get("data_source") == "mock"

    # ---------- 研究证据：历史案例聚合 + 当前环境探测（定性/定量两条路径的输入）----------
    # 这两块是"研究请求真正影响分析"的落点：历史案例按用户意图的触发因素标注印证强度，
    # 当前环境数据只报平台真实接上的源，缺失即如实列不可用。
    intent = state.get("research_intent") or {}
    events = processed_data_out.get("events") or []
    try:
        from aegis.agents.hazards.data_agent.tools.historical_evidence import build_historical_evidence

        historical_evidence = build_historical_evidence(
            events if isinstance(events, list) else [],
            triggers=list(intent.get("triggers") or []),
            time_window_days=intent.get("time_window_days"),
        )
    except Exception as exc:  # 证据聚合失败不阻断链路：如实记一条空证据 + 原因
        historical_evidence = {"case_count": 0, "evidence_notes": [f"历史案例聚合失败：{type(exc).__name__}: {exc}"]}
        log.warning("[DataOutput] 历史案例聚合失败: %s", exc)

    try:
        from aegis.agents.hazards.data_agent.tools.environment_probe import probe_current_environment

        environment = probe_current_environment(str(state.get("region") or ""))
    except Exception as exc:
        environment = {"region": str(state.get("region") or ""), "available": False, "factors": {}, "sources": [], "unavailable": [], "notes": [f"环境探测失败：{type(exc).__name__}: {exc}"]}
        log.warning("[DataOutput] 环境探测失败: %s", exc)

    # 定量路径可用性：真实监测因子齐备才允许；历史目录本身永远不含监测矩阵字段。
    real_factor_count = len(environment.get("factors") or {})
    quantitative_ready = bool(real_factor_count) and not bool(processed_data_out.get("is_mock"))

    log.info(
        f"[DataOutput] status={status} hazard_type={hazard_type} sufficient={data_sufficiency['sufficient']} "
        f"cases={historical_evidence.get('case_count')} env_factors={real_factor_count} quant_ready={quantitative_ready}"
    )

    return {
        "hazard_type": hazard_type,  # >>> 归一化标准键透传给下游 Risk Agent
        "processed_data": processed_data_out,
        "data_quality": data_quality,
        "missing_data": missing_data,
        "data_sufficiency": data_sufficiency,  # >>> 数据是否足以支撑风险评估
        "research_intent": intent,
        "historical_evidence": historical_evidence,
        "environment": environment,
        "quantitative_ready": quantitative_ready,
        "status": status,
        "error_message": error_message,
        "next": "end",
    }
