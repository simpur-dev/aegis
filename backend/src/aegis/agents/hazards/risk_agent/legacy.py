"""Risk Agent 的 events 口径入口（闭环/演练路径）。

平台的研判路径走 `assess.v1`（见 `main.run_risk_agent`）；本模块保留 events 形状，
**当前仍被闭环 Manager 实际使用**（`manager_agent/dispatcher.py:run_risk` 与
`risk_agent/agent.py:_assess_from_data_result` 都调它）——它不是"未接线"的死代码，
改造闭环时必须一并考虑。它也不是平台适配层：平台路径不引用本模块。

本模块把旧 `data_result.processed_data.events`（扁平的灾种事件）转成统一证据包的
`FactorObservation` 列表——`data_kind="unknown"`，如实说明这批数据的出处不可考。
"""

from __future__ import annotations

import json
import sys
from typing import Any

from aegis.agents.hazards.hazard_registry import normalize_hazard_type
from aegis.agents.hazards.risk_agent.graph import create_risk_agent
from aegis.agents.hazards.risk_agent.state import RiskAgentState
from aegis.agents.hazards.risk_agent.tools.hazard_risk_registry import get_hazard_risk_profile
from aegis.domain.provenance import DataProvenance

_TELEMETRY_KEYS = frozenset({"event_id", "time", "latitude", "longitude", "region", "source", "hazard_type", "field_source"})


def _observations_from_events(events: list) -> list[dict]:
    """旧 events → `FactorObservation` dump。同名字段跨事件合并成一个窗口聚合。"""
    numeric: dict[str, list[float]] = {}
    classes: dict[str, str] = {}
    conflicts: set[str] = set()
    latest: dict[str, str] = {}
    total: dict[str, int] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = str(event.get("time") or "")
        for key, value in event.items():
            if key in _TELEMETRY_KEYS or value is None:
                continue
            total[key] = total.get(key, 0) + 1
            latest[key] = max(latest.get(key, ""), stamp)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric.setdefault(key, []).append(float(value))
            else:
                # 类别因子跨事件取值冲突时**不再静默首值胜出**：路由因子（如
                # water_source_type）取错会改权重变体。冲突在 quality_flags 里留痕，
                # 取值仍取首个（维持口径），但下游能看到"这一项有分歧"。
                text = str(value)
                if key in classes and classes[key] != text:
                    conflicts.add(key)
                else:
                    classes.setdefault(key, text)

    rows: list[dict] = []
    for key in total:
        values = numeric.get(key, [])
        row: dict[str, Any] = {
            "factor": key,
            "samples": total[key],
            "observed_at": latest.get(key) or "unknown",
            "quality": "partial",
            "sources": ["legacy_events"],
            "derivation": "legacy_data_result",
        }
        if key in conflicts:
            row["quality_flags"] = [f"class_conflict:{key}"]
        if values:
            row["min_value"] = min(values)
            row["max_value"] = max(values)
            row["mean_value"] = sum(values) / len(values)
        elif key in classes:
            row["class_value"] = classes[key]
        else:
            continue
        rows.append(row)
    return rows


def run_risk_agent_legacy(
    task: str,
    data_result: dict,
    hazard_type: str,
    max_retries: int = 3,
    revision_requests: list | None = None,
    user_provided: dict | None = None,
) -> dict:
    """旧形状入口：返回 Risk 最终 `risk_result` dict（未接线的 manager 读它）。

    【两条路径的输入都从这里下去】
      定量路径要 `observations`（监测因子，历史目录通常为空）；
      定性路径要 `historical_evidence` / `environment` / `research_intent`（Data Agent 聚合的真实证据）。
    两者都随 State 进入图，由 assess 节点决定用哪条（或两条并用交叉验证）。
    """
    hazard = normalize_hazard_type(hazard_type) or hazard_type
    processed = data_result.get("processed_data") or {}
    events = processed.get("events") or []
    # 定量准入（阶段 5）：把"能不能跑定量引擎"作为显式状态传下去，
    # 未通过准入（未标定/未验证/缺输入）时引擎不运行，改走证据化定性研判。
    from aegis.agents.hazards.risk_agent.calibration_registry import method_readiness

    terrain = data_result.get("terrain") or {}
    precipitation = (data_result.get("environment") or {}).get("precipitation") or {}
    available_inputs: list[str] = []
    if terrain.get("available"):
        available_inputs += ["DEM", "slope_profile", "slope_angle"]
    if precipitation:
        available_inputs.append("rainfall_time_series")
    readiness = method_readiness(hazard, available_indicators=available_inputs)
    region = str(data_result.get("region") or "") or (
        str(events[0].get("region", "unknown")) if events and isinstance(events[0], dict) else "unknown"
    )
    provenance = DataProvenance(
        data_kind="mock" if bool(processed.get("is_mock")) else "reported",
        sources=[str(processed.get("data_source") or "historical_catalog")],
        method="unknown",
        is_mock=bool(processed.get("is_mock")),
        disclaimer="输入来自 Data Agent 的真实历史目录/环境聚合；方法出处由 Risk 输出节点改写",
    )
    initial_state: RiskAgentState = {
        "task": task,
        "hazard_type": hazard,
        "region_code": region,
        "observations": _observations_from_events(events),
        "site_profile": None,
        "data_provenance": provenance.model_dump(mode="json"),
        "max_retries": max_retries,
        "risk_factors": [],
        "calculation_result": {},
        "risk_result": {},
        "evidence": [],
        "uncertainties": [],
        "validation_result": {},
        "retry_count": 0,
        "next": "",
        "error_message": "",
        "status": "",
        # 定性路径输入（Data Agent 聚合的真实证据）
        "historical_evidence": data_result.get("historical_evidence") or {},
        "environment": data_result.get("environment") or {},
        "research_intent": data_result.get("research_intent") or state_intent(data_result),
        "quantitative_ready": bool(data_result.get("quantitative_ready")),
        "method_ready": bool(readiness["ready"]),
        "terrain": data_result.get("terrain") or {},
        "danger_zones": data_result.get("danger_zones") or {},
        # 阶段 20：用户在研究内容里给出的数据（由 Data 腿解析并随交付物带下来）
        "user_provided": user_provided or data_result.get("user_provided") or {},
    }
    final_state = create_risk_agent().invoke(initial_state)
    result = final_state.get("risk_result", {})
    if isinstance(result, dict):
        from aegis.agents.hazards.assessment_outcome import derive_outcome

        result["assessment_outcome"] = derive_outcome(result, data_result)
    if revision_requests:
        # 阶段 18：返工意见必须真的进到 Risk——按意见收紧交付物并给出逐条回执，
        # 而不是用同样的输入盲目重跑一遍。
        from aegis.agents.hazards.risk_agent.revision import apply_revision_requests

        result = apply_revision_requests(result, revision_requests, data_result)
    return result


def state_intent(data_result: dict) -> dict:
    """从 data_result 里取研究意图（processed_data 里可能带，顶层优先）。"""
    intent = data_result.get("research_intent")
    if isinstance(intent, dict) and intent:
        return intent
    processed = data_result.get("processed_data") or {}
    nested = processed.get("research_intent")
    return nested if isinstance(nested, dict) else {}


def _mock_data_result(hazard_type: str = "debris_flow", complete: bool = True) -> dict:
    """构造旧口径的 Mock data_result（仅供本模块自测与未接线 manager 联调）。"""
    profile = get_hazard_risk_profile(hazard_type)
    events = []
    for i in range(1, 3):
        event = {
            "event_id": f"MOCK-{profile['hazard_type_cn']}-{i:03d}",
            "time": "2024-07-08T03:00:00Z",
            "latitude": 29.6 + i * 0.01,
            "longitude": 95.3 + i * 0.01,
            "region": "西藏",
            "source": "mock",
        }
        for field, value in profile.get("sample_values", {}).items():
            event[field] = value if complete else None
        events.append(event)
    return {
        "processed_data": {"events": events, "data_source": "mock", "hazard_type": profile["hazard_type"], "is_mock": True},
        "data_quality": {"is_valid": True, "completeness_ratio": 1.0, "validation_reason": "Mock 合格"},
        "missing_data": [],
        "status": "success",
        "error_message": "",
        "hazard_type": profile["hazard_type"],
    }


if __name__ == "__main__":
    _reconfigure = getattr(sys.stdout, "reconfigure", None)
    if _reconfigure is not None:
        try:
            _reconfigure(encoding="utf-8")
        except Exception:
            pass
    result = run_risk_agent_legacy("评估泥石流风险", _mock_data_result("debris_flow"), hazard_type="debris_flow")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


__all__ = ["run_risk_agent_legacy"]
