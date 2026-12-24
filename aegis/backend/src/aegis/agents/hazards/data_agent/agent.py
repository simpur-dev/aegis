"""数据质量门本体（`data_quality`）：判"这份数据够不够研判"。

研判段在派单之前先问一句：够才值得花一次 LLM 调用，不够就把理由留在台账上、让降级
路径接手——而不是照研判一遍再发现数据根本不够。

两条输入路径，同一个动作：

- **生产路径**：平台推送了证据包（请求里的 `evidence`），本校验平台推来的**真实**证据；
- **闭环/演练路径**：请求里 `fetch=true`，本模块走自带的取数-清洗-校验链（数据源是
  Mock 源，产出全程带 mock 标记）。

两条路径的应答字段名**完全一致**（`is_valid` / `completeness_ratio` /
`validation_reason` / `sufficient` / `reason` / `missing_data`），调用方不必分叉。
取数路径额外带回 `processed_data`——那是下游因子引擎要的输入，不是给平台看的。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aegis.agents.agentkit import AgentKit, Reply
from aegis.agents.core.meta import trace_id_var
from aegis.agents.hazards.contracts import data_quality_response
from aegis.agents.hazards.data_agent.tools.evidence_quality_tool import evidence_quality_tool
from aegis.agents.hazards.errors import HazardRejected
from aegis.agents.hazards.pool import run_blocking
from aegis.agents.hazards.provenance import hazard_model_info
from aegis.domain.enums import Action
from aegis.domain.messages import AgentMessage
from aegis.errors import ErrorCode


@dataclass
class DataQualityAgent(AgentKit):
    """`data_quality` 的契约入口：证据包 → 研判准入判据。"""

    def _provenance(self):
        """D10 凭证：这条结论由哪条提示词、哪个模型产出。

        提示词版本来自唯一注册表；模型名取本体的 provider（未配置时留空，
        **不臆造模型名**）。因子引擎的版本不在这里重复——它在 payload 的
        `assessment.engine_version` 与业务 `model_info` dict 里。
        """
        from aegis.agents.hazards.llm import current_hazard_model_name

        return hazard_model_info(self.agent_id, model=current_hazard_model_name())

    async def handle(self, request: AgentMessage) -> Reply:
        """总线入口：挂 trace_id 后交给具体实现。

        节点在图里跑、拿不到总线信封，trace_id 靠 ContextVar 带进去——
        `pool.run_blocking` 的 `copy_context()` 保证切线程后仍然可读。
        """
        token = trace_id_var.set(request.trace_id)
        try:
            return await self._handle(request)
        finally:
            trace_id_var.reset(token)

    async def _handle(self, request: AgentMessage) -> Reply:
        if request.action != Action.ASSESS_DATA_QUALITY.value:
            raise HazardRejected(
                ErrorCode.SCHEMA_INVALID,
                f"本本体只处理 {Action.ASSESS_DATA_QUALITY.value}，收到 {request.action}",
                detail={"action": request.action},
            )
        payload = request.payload or {}
        evidence = payload.get("evidence") or {}
        if isinstance(evidence, dict) and evidence.get("observations") is not None:
            verdict = evidence_quality_tool(evidence, region_code=str(payload.get("region_code") or ""))
            verdict["is_mock"] = bool((evidence.get("provenance") or {}).get("is_mock"))
            return Reply(payload=data_quality_response(verdict), model_info=self._provenance())
        if payload.get("fetch"):
            return Reply(payload=await self._fetch_and_validate(payload), model_info=self._provenance())
        raise HazardRejected(
            ErrorCode.SCHEMA_INVALID,
            "数据质量门请求既没有证据包也没有 fetch=true：没有数据可判",
            detail={"action": request.action},
        )

    async def _fetch_and_validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """闭环/演练路径：取数 → 清洗 → 校验，并把取数产物带回给下游。"""
        from aegis.agents.hazards.data_agent.main import run_data_agent

        hazard_type = str(payload.get("hazard_type") or "")
        if not hazard_type:
            raise HazardRejected(ErrorCode.SCHEMA_INVALID, "取数路径必须给 hazard_type")
        task = str(payload.get("task") or "获取并处理观测数据")
        # region 是真实取数过滤条件：总线上同样要传下去，否则走总线时过滤静默失效，
        # 结果与本地直调不一致（同一请求两条接法给出两批数据）。
        # 闭环派单把它放在 `region_code` 里（契约既有字段，不新增键）。
        region = str(payload.get("region") or payload.get("region_code") or "")
        intent = payload.get("research_intent") or {}
        state = await run_blocking(run_data_agent, task, hazard_type=hazard_type, region=region, research_intent=intent)

        quality = state.get("data_quality") or {}
        sufficiency = state.get("data_sufficiency") or {}
        processed = state.get("processed_data") or {}
        verdict = data_quality_response(
            {
                "is_valid": quality.get("is_valid"),
                "completeness_ratio": quality.get("completeness_ratio"),
                "validation_reason": quality.get("validation_reason"),
                "sufficient": sufficiency.get("sufficient"),
                "reason": sufficiency.get("reason"),
                "missing_data": state.get("missing_data") or [],
            }
        )
        verdict["is_mock"] = bool(processed.get("is_mock", True))
        verdict["data_source"] = str(processed.get("data_source") or "mock")
        verdict["processed_data"] = processed
        verdict["status"] = str(state.get("status") or "")
        # 原生交付物：闭环的下一条腿（因子引擎/定性研判）按原形状吃它。
        # 研究意图、历史案例证据、当前环境探测都是下游 Risk 两条路径的输入，必须随交付物带回。
        verdict["native"] = {
            "processed_data": processed,
            "data_quality": quality,
            "missing_data": list(state.get("missing_data") or []),
            "data_sufficiency": sufficiency,
            "status": str(state.get("status") or ""),
            "hazard_type": str(state.get("hazard_type") or ""),
            "research_intent": state.get("research_intent") or {},
            "historical_evidence": state.get("historical_evidence") or {},
            "environment": state.get("environment") or {},
            "terrain": state.get("terrain") or {},
            "danger_zones": state.get("danger_zones") or {},
            "quantitative_ready": bool(state.get("quantitative_ready")),
            "region": str(state.get("region") or ""),
            # 阶段 20：用户在研究内容里给出的数据——必须随 native 带回来，
            # 否则走总线时 Risk 拿不到（白名单漏一个键，用户的输入就白写了）。
            "user_provided": state.get("user_provided") or {},
        }
        # 区域过滤事实随应答上行：闭环报告顶层要能读到"按区域筛过、命中几条"，
        # 否则前端只能看见事件数，看不出这个数是不是按用户填的区域筛出来的。
        verdict["region_filter"] = processed.get("region_filter", {}) or {}
        return verdict


__all__ = ["DataQualityAgent"]
