"""灾害响应五段的**唯一实现**：感知 → 研判 → 决策 → 执行 → 反馈。

架构决策（D7 编排归一 §4.6）：这里既有"段的判定"，也有"段的记账"（`stage_*_ms` 账本样本、
跨度属性、`StageResult`、降级留痕、D10 凭证转记）。谁按什么顺序调用这五段是编排器的职责，
而编排器现在只有一个：`pipeline/workflow_chain.py`（标准五段模板 + `chain_stage` 节点）。
退役前那份固定顺序实现调的也是**同一批方法**，所以"判定只有一份，账也只有一份"这件事
在退役前后都成立；分叉过一次的历史（触达段两处实现口径不一）正是 §4.6 列出的退役理由。

每一段都是"智能体优先、平台降级"：
- 智能体在线且契约合法 → 采纳其结论（mode=agent）；
- 智能体缺位/超时/产出不合契约 → 平台规则引擎与本地剧本兜底（mode=local），链路永不阻断。

这正是把智能体接入工作外包给队友的前提：平台不依赖任何智能体也能完成端到端预警，
真实智能体上线后按契约逐个替换降级路径（e2e 与 parity 用例覆盖两种形态）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError

from aegis.bus import subjects
from aegis.bus.gateway import AgentGateway
from aegis.bus.registry import AgentRegistry, SelectionReason
from aegis.config import Settings, get_settings
from aegis.contracts import ContractRegistry
from aegis.domain.assess import AssessRequest, AssessResponse
from aegis.domain.chain import STAGE_ORDER, ChainResult, StageResult, model_receipt
from aegis.domain.enums import Action, AgentType, HazardType
from aegis.domain.messages import (
    AgentMessage,
    StandardizedTaskUnit,
    TelemetryReading,
    TriggerHit,
    WarningRecord,
    make_event,
    now_iso,
    parse_iso,
)
from aegis.domain.verdict import RiskVerdict
from aegis.errors import AegisError
from aegis.knowledge.provider import CaseMatch, KnowledgeProvider
from aegis.observability import instrumentation
from aegis.observability.tracer import Tracer
from aegis.pipeline.assess_input import AssessEvidenceBuilder
from aegis.pipeline.board import ChainBoard
from aegis.pipeline.evidence_export import EvidenceExporter
from aegis.pipeline.publisher import WarningPublisher
from aegis.services.interpret.text_guard import invented_numbers
from aegis.services.response.delivery import AllChannelsFailedError, DeliveryDispatcher
from aegis.services.response.task_parser import TaskParser
from aegis.services.response.warning_service import WarningService
from aegis.services.rules.risk_engine import RiskEngine
from aegis.services.rules.trigger_rules import RuleEngine

if TYPE_CHECKING:
    # 只在类型面出现：段实现运行时不 import 检索层（装配层守住"内核不依赖持久/检索实现"这条边界）。
    from aegis.integrations.dataset_workbench import DatasetWorkbench
    from aegis.retrieval.service import HybridRetrievalService

log = logging.getLogger("aegis.pipeline")

# 参考案例条数：3 条足够支撑"凭什么这么判"的可解释性，再多会把规划 payload 撑成噪声
_CASE_RECALL_LIMIT = 3
# 注入的检索上下文块数：与案例召回分开计数，块越长下游研判读的越多但预算也吃得更紧
_CONTEXT_DOC_LIMIT = 5

#: 信封里的分歧格只有三种事实：False（两遍一致）、True（两遍不一致）、缺席（老版应答没带这一格）。
#: 把 None 折成 False 就是"没评估"冒充"评估过且一致"——§3.2 双盲最怕的正是这种读法。
_DISAGREEMENT_LABELS: dict[bool | None, str] = {True: "两遍不一致", False: "两遍一致", None: "分歧格未带"}

#: 平票时的灾种先后：取枚举声明顺序，保证两次相同输入选出同一个主灾种。
_HAZARD_ORDER = {hazard: index for index, hazard in enumerate(HazardType)}


def _hazard_or_none(value: str) -> HazardType | None:
    try:
        return HazardType(value)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class _AssessOutcome:
    """研判段交回编排器的三件事：结论、谁答的、双盲走到哪一步。

    智能体在信封里带了 `double_blind` 与 `disagreement`（D10 的可选字段），此前链路只读结论：
    于是"双盲做了且分歧、由仲裁改判"与"根本没做双盲"在 `chain_runs` 里长同一个样，
    事后想查"这段时间模型自相矛盾的频率"就没有出处。这一段的事实必须由这一段落账。
    """

    verdict: RiskVerdict | None
    answered_by_agent: bool
    blind_status: str = ""
    disagreement: bool | None = None
    blind_mode: str = ""

    def note_suffix(self) -> str:
        """降级轨（本地定级）没有双盲这件事，不补半句；智能体那一程把状态串原样带上。

        `parallel` / `serial` 说的是这两遍是同时发的还是排队发的——它是这一段时延形状的事实，
        没有这格，"预触发没生效"与"预触发了但两腿一致"在台账上会长得一模一样。
        """
        if not self.answered_by_agent or not self.blind_status:
            return ""
        label = _DISAGREEMENT_LABELS[self.disagreement]
        head = f"双盲 {self.blind_mode}/{self.blind_status}" if self.blind_mode else f"双盲 {self.blind_status}"
        return f"；{head}（{label}）"


@dataclass(frozen=True, slots=True)
class _AgentHit:
    """一条来自总线事件的智能体命中，连同"它属于哪条链路、什么时候到的"。

    命中载荷本身（`TriggerHit`）没有 trace 格，而事件在总线上是全局的：同区域两条链路相差几秒
    开跑时，只按区域取命中会让先到的那条把另一条的命中吞掉。所以入盘时把 trace 与到达时刻
    一起记下，取用时两条都验：`trace` 相同才合并，超过 TTL 的直接清出盘面（不会无限堆积）。
    """

    hit: TriggerHit
    trace_id: str
    received_mono: float


class SuggestionSink(Protocol):
    """反馈段把"待人工确认的阈值建议"交给谁——由装配点注入，内核不认识持久层。

    返回一句**状态**而不是布尔："没这张表"、"台账自己拒了"、"库里写不进去"是三件不同的事，
    压成一个 False 就等于把降级藏进返回值里（铁律 7：降级要看得见）。
    """

    async def record(
        self,
        *,
        trace_id: str,
        attribution: dict[str, Any],
        warning_id: str = "",
        region_code: str = "",
        hazard_type: str = "",
    ) -> str: ...


class HazardStages:
    """五段的执行体：每段自己写自己的账，交给编排器的就是那条 `StageResult`。"""

    def __init__(
        self,
        *,
        gateway: AgentGateway,
        registry: AgentRegistry,
        contracts: ContractRegistry,
        tracer: Tracer | None = None,
        settings: Settings | None = None,
        rule_engine: RuleEngine | None = None,
        risk_engine: RiskEngine | None = None,
        task_parser: TaskParser | None = None,
        warning_service: WarningService | None = None,
        dispatcher: DeliveryDispatcher | None = None,
        publisher: WarningPublisher | None = None,
        agent_hit_window: int = 512,
        agent_hit_ttl_seconds: float | None = None,
        warnings_window: int = 5_000,
        knowledge: KnowledgeProvider | None = None,
        retrieval: HybridRetrievalService | None = None,
        suggestions: SuggestionSink | None = None,
        assess_evidence: AssessEvidenceBuilder | None = None,
        evidence_exporter: EvidenceExporter | None = None,
        datasets: DatasetWorkbench | None = None,
    ) -> None:
        self._gateway = gateway
        self._registry = registry
        self._contracts = contracts
        self._tracer = tracer or Tracer()
        self._settings = settings or get_settings()
        self._rule_engine = rule_engine or RuleEngine()
        self._risk_engine = risk_engine or RiskEngine(self._rule_engine)
        self._task_parser = task_parser or TaskParser(contracts, settings=self._settings)
        self._warning_service = warning_service or WarningService(self._tracer, settings=self._settings)
        # 发布语义只有一份：装配点传入共享实例，单测不传时用同一类自建（不是第二套逻辑）。
        self._publisher = publisher or WarningPublisher(dispatcher=dispatcher, gateway=gateway)
        # 命中存活期对齐接入 SLA：超过"读数观测→入库"窗口的命中已不属于任何在跑的链路。
        # 缺省不另立旋钮——多一个配置项就多一处"两个数互相打脸"的机会。
        self._agent_hit_ttl = float(agent_hit_ttl_seconds if agent_hit_ttl_seconds is not None else self._settings.sla_ingest_seconds)
        self._agent_hits: deque[_AgentHit] = deque(maxlen=agent_hit_window)
        #: 本进程发布过的预警（按 warning_id 覆盖）。
        #: **有界**：与 `_agent_hits` 同一个道理——长跑进程里这个 dict 只增不减，
        #: 每条 WarningRecord 约 4 KB，十万条就是 150 MB；而预警的**权威读视图**
        #: 是 `store.warnings`（已自带上限），这里这份只是 `warnings` 属性用的便捷副本。
        self._warnings: dict[str, WarningRecord] = {}
        self._warnings_window = int(warnings_window)
        self._knowledge = knowledge
        self._retrieval = retrieval
        self._suggestions = suggestions
        self._assess_evidence = assess_evidence
        # 校准观测采集（默认关）：证据构建时把 assess.v1 证据包旁路落盘，供权重校准直读。
        self._evidence_exporter = evidence_exporter
        self._datasets = datasets

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def tracer(self) -> Tracer:
        return self._tracer

    @property
    def warnings(self) -> dict[str, WarningRecord]:
        return dict(self._warnings)

    @property
    def agent_txn_ms(self) -> int:
        """LLM 段事务的预算（§5 A 案）：与段预算同一档，不用两个数互相打脸。"""
        return int(self._settings.sla_agent_txn_ms)

    @property
    def agent_txn_ttl_ms(self) -> int:
        # TTL 必须宽于预算：默认 30s 的 TTL 会在投递前就把 60s 事务判成"超期丢弃"，
        # 等于让一个传输层默认值偷偷改小业务预算。留 5s 给排队与回程。
        return int(self._settings.sla_agent_txn_ms) + 5_000

    # ---------- 上行事件消费（网关 result handler） ----------

    async def handle_agent_message(self, message: AgentMessage) -> None:
        if message.action == Action.PERCEIVE_TRIGGER_HIT.value:
            try:
                hit = TriggerHit.model_validate(message.payload)
            except Exception as exc:
                log.warning("智能体触发命中载荷非法", extra={"error": str(exc), "msg_id": message.msg_id})
                return
            # 事件类命中只有回带同一条 trace 才会被那条链路采纳（见 `_AgentHit`）。
            # 用 perf_counter 而非 monotonic：后者在 Windows 上步进 15.6 ms，会让毫秒级的存活窗失效。
            self._agent_hits.append(_AgentHit(hit=hit, trace_id=message.trace_id, received_mono=time.perf_counter()))
        elif message.action == Action.PERCEIVE_ANOMALY.value:
            # 感知标注是"这条读数像异常"的单点事实，没有 rule_id/hazard_type 可溯源，
            # 不参与链路的命中合并；留一行可见记录，免得后来的人以为它悄悄丢了。
            log.info(
                "收到感知标注（不并入链路命中）",
                extra={"msg_id": message.msg_id, "trace_id": message.trace_id, "station_id": message.payload.get("station_id")},
            )
        elif message.action == Action.FEEDBACK_STATUS.value:
            log.info("收到反馈", extra={"warning_id": message.payload.get("warning_id")})

    def _drain_agent_hits(self, region_code: str, trace_id: str) -> list[TriggerHit]:
        """取走本条链路（同 trace、同区域）的智能体事件命中，顺手清掉过窗的旧命中。

        其余链路的命中留在盘面上等它们自己的感知段——这是"同区域并发两条链路"不串味的关键：
        旧的按区域取用会让先到的链路把别人的命中计入自己的预警。
        """
        cutoff = time.perf_counter() - self._agent_hit_ttl
        kept: deque[_AgentHit] = deque(maxlen=self._agent_hits.maxlen)
        picked: list[TriggerHit] = []
        for entry in self._agent_hits:
            if entry.received_mono <= cutoff:
                continue  # 过窗：它的链路口径上早已结束，不再参与任何合并
            if entry.trace_id == trace_id and entry.hit.region_code == region_code:
                picked.append(entry.hit)
            else:
                kept.append(entry)
        self._agent_hits = kept
        return picked

    def _agent_ready(self, agent_type: AgentType, capability: str, result: ChainResult, *, stage: str) -> bool:
        """本段该不该走智能体腿。

        "一个也没注册"是纯本地部署形态（`StageResult.mode` 已是 local），不算降级；
        "注册了却没人能接"是运营事故——失联、饱和、能力或灾种错位，必须把原因写进降级台账。
        两种情形都曾经只表现为 mode=local，外部读不出"本该有智能体在跑"。
        """
        report = self._registry.explain(agent_type.value, capability)
        if report.available:
            return True
        if report.reason is not SelectionReason.NO_AGENTS:
            result.degradations.append(f"{stage}降级: 智能体暂不可用（{report.summary()}）")
        return False

    # ---------- 段的统一入口（编排器只有这一个调用方） ----------

    async def run_stage(self, name: str, board: ChainBoard) -> StageResult:
        """按段名跑一段并把 `StageResult` 记进盘面。

        链路的编排（DAG 的 `chain_stage` 节点经 `ChainStations`）只调这一个方法：
        "同一段在同一条链路上跑两次会不会长出两套账"这件事，因此结构上不可能发生。
        段名就是指标样本名的一部分（`stage_<name>_ms`），所以这里的名字与 `STAGE_ORDER` 一起构成契约。
        """
        result = board.result
        if name == "perceive":
            stage = await self.perceive(
                result, board.readings, board.region, board.trace, preset_hits=board.preset_hits, intake=board.intake
            )
        elif name == "assess":
            stage = await self.assess(
                result,
                result.hits,
                board.region,
                board.trace,
                preset_verdict=board.preset_verdict,
                reported=board.reported,
                readings=board.readings,
                intake=board.intake,
            )
        elif name == "plan":
            stage = await self.plan(result, board.trace)
        elif name == "execute":
            stage = await self.execute(result, board.trace, started_at=board.started_at, readings=board.readings)
        elif name == "feedback":
            stage = await self.feedback(result, board.trace)
        else:
            raise ValueError(f"未知段名：{name}（可用：{', '.join(STAGE_ORDER)}）")
        result.stages.append(stage)
        if self._datasets is not None and name in {"execute", "feedback"}:
            notes = result.stage_notes
            await self._datasets.consume(
                trace=board.trace,
                stage=name,
                refs=[*notes.get("data.inputs", []), *notes.get("data.references", [])],
                agent=notes.get(f"data.{name}.agent"),
                outcome="linked" if stage.ok else "failed",
                detail={
                    "event_id": result.event_id,
                    "warning_id": result.warning.warning_id if result.warning else None,
                    "task_unit_ids": [unit.task_unit_id for unit in result.task_units],
                    "stage_result": stage.as_dict(),
                    "replay": bool(notes.get("data.replay")),
                },
            )
        return stage

    async def _record_data(
        self,
        result: ChainResult,
        stage: str,
        refs: list[dict[str, Any]],
        response: AgentMessage | None,
        detail: dict[str, Any],
        *,
        cited: list[str] | None = None,
    ) -> None:
        if self._datasets is None or not refs:
            return
        selected = set(cited or [])
        sent = [ref for ref in refs if ref.get("doc_id") not in selected]
        used = [ref for ref in refs if ref.get("doc_id") in selected]
        for evidence, outcome in ((sent, "answered" if response is not None else "platform"), (used, "cited")):
            await self._datasets.consume(
                trace=result.trace_id,
                stage=stage,
                refs=evidence,
                agent=response.source if response is not None else None,
                outcome=outcome,
                detail={**detail, "replay": bool(result.stage_notes.get("data.replay"))},
            )

    # ---------- ① 感知 ----------

    async def perceive(
        self,
        result: ChainResult,
        readings: list[TelemetryReading],
        region: str,
        trace: str,
        *,
        preset_hits: list[TriggerHit] | None = None,
        intake: str = "telemetry",
    ) -> StageResult:
        """命中（规则 ⊕ 智能体扫描 ⊕ 智能体事件）写进 `result.hits`，返回感知段的账。"""
        reported = intake == "report"
        before = len(result.degradations)
        async with instrumentation.span("stage_perceive_ms", trace_id=trace) as span:
            with self._tracer.span("stage_perceive_ms", trace_id=trace) as sp:
                hits, agent_hit_count = await self._perceive(readings, region, trace, result, preset_hits=preset_hits, intake=intake)
            if len(result.degradations) > before:
                # 感知腿的派单失败/回收不合契约也是降级：只在台账末行可见，值班员要读到段尾才知道
                instrumentation.mark_degraded(span, result.degradations[-1])
            # 阶段结论写在账本计时之外：跨度不参与任何时延测量
            instrumentation.set_attributes(
                span,
                span_attrs={
                    "aegis.hits": len(hits),
                    "aegis.agent_hits": agent_hit_count,
                    "aegis.intake": intake,
                    "aegis.mode": "hybrid" if agent_hit_count else "local",
                },
            )
        result.hits = hits
        refs = result.stage_notes.get("data.inputs", [])
        if self._datasets is not None and not result.stage_notes.get("data.perceive.recorded"):
            await self._record_data(
                result,
                "perceive",
                refs,
                None,
                {"input": [r.model_dump() for r in readings[:4]], "output": [hit.model_dump(mode="json") for hit in hits[:6]]},
            )
        return StageResult(
            "perceive",
            "hybrid" if agent_hit_count else "local",
            True,
            sp.finished_ms or 0.0,
            ("上报文本判定：" if reported else "") + f"命中 {len(hits)} 条（智能体 {agent_hit_count} 条）",
        )

    async def _perceive(
        self,
        readings: list[TelemetryReading],
        region: str,
        trace: str,
        result: ChainResult,
        *,
        preset_hits: list[TriggerHit] | None = None,
        intake: str = "telemetry",
    ) -> tuple[list[TriggerHit], int]:
        # 上报腿的命中是 `services/semantic_parser` 用同一张规则表算出来的，这里不重算阈值。
        local_hits = list(preset_hits) if preset_hits is not None else self._rule_engine.evaluate(readings, region_code=region).hits
        merged = list(local_hits)
        seen = {h.rule_id for h in merged}
        # 事件腿与扫描腿合并在同一张去重表上：同一条规则/同一条聚集命中只算一次。
        adopted = self._adopt_agent_hits(merged, seen, self._drain_agent_hits(region, trace), trace)
        reply_hits = await self._request_agent_hits(readings, region, trace, result, local_hits=local_hits, intake=intake)
        adopted += self._adopt_agent_hits(merged, seen, reply_hits, trace)
        return self._cap_hits(merged, adopted, trace, result)

    #: assess.v1 契约的 hits 上限（`AssessRequest.hits` max_length=64）。超限不是"少发几条"
    #: 的问题——ValidationError 会穿透研判段把整条链路打死，恰好发生在"多站 × 多规则
    #: 同时命中"这种最该发预警的场景。截断按确定性口径（分数降序，同分按 rule_id/station
    #: 稳定排序），溢出量进降级留痕。
    _HITS_CAP = 64

    def _cap_hits(self, merged: list[TriggerHit], adopted: int, trace: str, result: ChainResult) -> tuple[list[TriggerHit], int]:
        if len(merged) <= self._HITS_CAP:
            return merged, adopted
        ordered = sorted(merged, key=lambda h: (-h.score, h.rule_id, h.hazard_type, h.observed_at))
        overflow = len(merged) - self._HITS_CAP
        kept = ordered[: self._HITS_CAP]
        note = f"命中超过契约上限 {self._HITS_CAP}（实测 {len(merged)}），按分数保留前 {self._HITS_CAP} 条、丢弃 {overflow} 条"
        result.degradations.append(note)
        self._tracer.record("perceive_hits_capped", float(overflow), trace_id=trace, outcome="capped")
        return kept, adopted

    def _adopt_agent_hits(self, merged: list[TriggerHit], seen: set[str], candidates: list[TriggerHit], trace: str) -> int:
        """把智能体命中并入本地命中，返回真正被采纳的条数（重复的不算）。"""
        adopted = 0
        for hit in candidates:
            if hit.rule_id in seen:
                continue
            seen.add(hit.rule_id)
            merged.append(hit)
            adopted += 1
            self._tracer.record("perceive_agent_hit_ms", 0.0, trace_id=trace, outcome="agent")
        return adopted

    async def _request_agent_hits(
        self,
        readings: list[TelemetryReading],
        region: str,
        trace: str,
        result: ChainResult,
        *,
        local_hits: list[TriggerHit],
        intake: str,
    ) -> list[TriggerHit]:
        """把本批读数交给感知智能体扫一遍，回收 `trigger_hits`。

        动作用规范里平台→perceive 的既有入口 `assess.hazard`（"请求灾种识别"），不新造动作：
        v1 动作表是冻结集，新增一条要动双侧契约，而这条入口本来就声明给了 perceive。
        没有读数就不派单——空扫描只会白烧一次事务，还回收不到任何可溯源命中。
        """
        if not readings:
            return []
        if not self._agent_ready(AgentType.PERCEIVE, "anomaly_detect", result, stage="感知"):
            return []
        candidates = sorted({h.hazard_type for h in local_hits}) or [h.value for h in HazardType if h is not HazardType.UNKNOWN]
        try:
            response = await self._gateway.dispatch(
                AgentType.PERCEIVE,
                Action.ASSESS_HAZARD,
                {
                    "region_code": region,
                    "window": "1h",
                    "candidate_hazards": candidates,
                    "readings": [r.model_dump() for r in readings],
                    "intake": intake,
                },
                trace_id=trace,
                capability="anomaly_detect",
                deadline_ms=self.agent_txn_ms,
                ttl_ms=self.agent_txn_ttl_ms,
            )
        except AegisError as exc:
            result.degradations.append(f"感知降级: {exc.message}")
            return []
        if self._datasets is not None and result.stage_notes.get("data.inputs"):
            await self._record_data(
                result,
                "perceive",
                result.stage_notes["data.inputs"],
                response,
                {
                    "input": [r.model_dump() for r in readings[:4]],
                    "output": {"trigger_hits": (response.payload.get("trigger_hits") or [])[:6]},
                },
            )
            result.stage_notes["data.perceive.recorded"] = True
        return self._parse_agent_hits(response.payload, region, result)

    @staticmethod
    def _parse_agent_hits(payload: dict[str, Any], region: str, result: ChainResult) -> list[TriggerHit]:
        """回收感知应答：逐条过 `TriggerHit` 契约；坏载荷与跨区域命中都要在台账上留名。"""
        raw = payload.get("trigger_hits")
        if not isinstance(raw, list):
            result.degradations.append("感知产出不含 trigger_hits，仅采用本地规则命中")
            return []
        hits: list[TriggerHit] = []
        invalid = 0
        foreign = 0
        for item in raw:
            try:
                hit = TriggerHit.model_validate(item)
            except Exception:
                invalid += 1
                continue
            if hit.region_code != region:
                foreign += 1
                continue
            hits.append(hit)
        if invalid:
            result.degradations.append(f"感知命中 {invalid} 条不合契约，已丢弃")
        if foreign:
            result.degradations.append(f"感知命中 {foreign} 条不属于区域 {region}，已丢弃")
        return hits

    # ---------- ② 研判 ----------

    async def assess(
        self,
        result: ChainResult,
        hits: list[TriggerHit],
        region: str,
        trace: str,
        *,
        preset_verdict: RiskVerdict | None = None,
        reported: bool = False,
        readings: list[TelemetryReading] | None = None,
        intake: str = "telemetry",
    ) -> StageResult:
        """定级写进 `result.verdict`；None 就是研判未产出，编排器据此早退。"""
        before = len(result.degradations)
        async with instrumentation.span("stage_assess_ms", trace_id=trace) as span:
            with self._tracer.span("stage_assess_ms", trace_id=trace) as sp:
                outcome = await self._assess(
                    hits,
                    region,
                    result,
                    trace,
                    preset_verdict=preset_verdict,
                    reported=reported,
                    readings=list(readings or []),
                    intake=intake,
                )
            verdict = outcome.verdict
            if verdict is not None and intake == "drill" and not verdict.data_provenance.is_mock:
                provenance = verdict.data_provenance.model_copy(
                    update={
                        "data_kind": "mock",
                        "is_mock": True,
                        "disclaimer": "模拟演练数据，仅供演练。",
                    }
                )
                verdict = replace(verdict, data_provenance=provenance)
            if verdict is None:
                instrumentation.mark_error(span, "研判未产出定级结论", code="assess_failed")
            elif len(result.degradations) > before:
                # 智能体缺位/超时/产出不合契约 → 平台规则引擎接管：降级，不是故障
                instrumentation.mark_degraded(span, result.degradations[-1])
            instrumentation.set_attributes(
                span,
                span_attrs={
                    "aegis.assessed_by": verdict.assessed_by if verdict else "",
                    "aegis.risk_level": int(verdict.risk_level) if verdict else 0,
                },
            )
        result.verdict = verdict
        return StageResult(
            "assess",
            "agent" if outcome.answered_by_agent else "local",
            verdict is not None,
            sp.finished_ms or 0.0,
            (f"等级 {int(verdict.risk_level)}" if verdict else "定级失败") + outcome.note_suffix(),
            model_info=result.stage_models.get("assess"),
        )

    async def _assess(
        self,
        hits: list[TriggerHit],
        region: str,
        result: ChainResult,
        trace: str,
        *,
        preset_verdict: RiskVerdict | None = None,
        reported: bool = False,
        readings: list[TelemetryReading] | None = None,
        intake: str = "telemetry",
    ) -> _AssessOutcome:
        """结论与"这一段是谁答的、双盲走到哪一步"。降级路径的结论来自规则引擎或上报解析腿。"""
        provenance = AssessEvidenceBuilder.provenance(
            [reading for reading in readings or () if reading.quality_flag == "ok"],
            None,
            intake,
        )
        local = preset_verdict or self._risk_engine.assess(hits, region_code=region, provenance=provenance)
        fallback_note = "采用上报解析定级" if preset_verdict is not None else "采用规则定级"
        if not self._agent_ready(AgentType.ASSESS, "risk_assess", result, stage="研判"):
            return _AssessOutcome(local, False)

        # 证据只在智能体腿真的要派单时才构建：纯本地部署不该为一次不会发生的请求多查一遍库。
        evidence = None
        historical: list[dict[str, Any]] = []
        if self._assess_evidence is not None:
            try:
                historical_time = max(parse_iso(r.observed_at) for r in readings) if intake == "replay" and readings else None
                evidence = await self._assess_evidence.build(
                    region=region,
                    hits=hits,
                    readings=list(readings or []),
                    intake=intake,
                    now=historical_time,
                )
            except Exception as exc:  # 证据构建失败不许炸段：外部会诚实拒绝，本地结论仍能兜底
                result.degradations.append(f"研判证据构建降级: {type(exc).__name__}: {exc}")
        if evidence is not None:
            historical = [row.model_dump(mode="json") for row in evidence.historical_references]
        if evidence is not None and preset_verdict is None:
            # 本地兜底与智能体看到同一份证据的出处：台账里"规则定级"也知道它建立在什么数据上。
            local = self._risk_engine.assess(hits, region_code=region, provenance=evidence.provenance) or local

        window = self._assess_evidence.window if self._assess_evidence is not None else f"{self._settings.assess_window_minutes}m"
        candidates = self._candidate_hazards(hits)
        if evidence is not None and self._evidence_exporter is not None and intake not in {"replay", "drill"}:
            # 校准观测采集是旁路：写盘失败只计数不炸段（导出器自己告警日志）。
            # 挂在 window/candidates 都算完之后——导出行要的就是这次研判真正用的口径。
            await self._evidence_exporter.export(
                case_id=result.event_id,
                trace_id=trace,
                region_code=region,
                evidence=evidence,
                candidate_hazards=[hazard.value for hazard in candidates],
                window=window,
            )
        request = AssessRequest(
            region_code=region,
            window=window,
            hazard_type=self._request_hazard(local, hits, candidates),
            candidate_hazards=candidates,
            hits=hits,
            # 规则轨的等级随请求交给智能体，只用作 §3.2 双盲的**预触发信号**（并行发两条腿要在看到
            # 模型结论之前就决定）；判定口径不变，结论的出处仍然只有模型那一份。规则轨没结论时
            # 干脆不送这一格——读不到就不预触发，比填一个数冒充"规则也说高危"诚实。
            rule_level=local.risk_level if local is not None else None,
            intake="report" if reported else "telemetry",
            historical_replay=intake == "replay",
            evidence=evidence,
            data_refs=[f"evidence:{region}:{window}"],
        )
        payload = request.model_dump(mode="json")
        # ① 证据质量门：数据不够研判就别花 LLM 预算。门只判"够不够"，不碰等级——
        #    定级仍然只有主研判一个出处（§3.2）。
        #    门只服务**遥测**路径：上报型请求（intake="report"）的证据本来就是文本，
        #    遥测观测为零是常态，拿遥测完备度去判它等于类别错误——上报腿会被自己的门误杀。
        gate = await self._check_data_quality(payload, result, trace) if intake != "replay" and request.intake == "telemetry" else None
        if gate is not None and not gate.get("sufficient", True):
            result.degradations.append(f"研判证据质量不足（{gate.get('reason') or gate.get('validation_reason')}），回落本地规则轨")
            result.stage_notes["assess.data_quality"] = gate
            return _AssessOutcome(local, False)

        # ② 主研判与因子引擎**并行**：两条腿引擎不同源（LLM 主结论 vs 确定性因子），
        #    比对才有意义；并行则不为交叉验证多付一个往返的时延。
        factor_ready = self._agent_ready(AgentType.ASSESS, "factor_risk_assess", result, stage="研判")
        main_task = self._gateway.dispatch(
            AgentType.ASSESS,
            Action.ASSESS_HAZARD,
            payload,
            trace_id=trace,
            capability="risk_assess",
            # 事务预算 = LLM 档（§5 A 案）：与 `stage_*_ms` 同档同钟；
            # 不再用 `llm_timeout_seconds`（单次 HTTP 超时），也不蹭 ≤10s 调度档。
            deadline_ms=self.agent_txn_ms,
            ttl_ms=self.agent_txn_ttl_ms,
            priority=1,
        )
        factor_task = (
            self._gateway.dispatch(
                AgentType.ASSESS,
                Action.ASSESS_FACTOR_RISK,
                payload,
                trace_id=trace,
                capability="factor_risk_assess",
                deadline_ms=self.agent_txn_ms,
                ttl_ms=self.agent_txn_ttl_ms,
                priority=2,
            )
            if factor_ready
            else None
        )
        try:
            if factor_task is not None:
                main_reply, factor_reply = await asyncio.gather(main_task, factor_task, return_exceptions=True)
            else:
                # factor 腿缺席时同样走 try：主腿超期/报错的 AegisError 必须落进降级轨，
                # 不能因为重构丢了 except 而让异常穿出段落（那会炸掉整条链路的研判段）。
                main_reply, factor_reply = await main_task, None
        except AegisError as exc:
            result.degradations.append(f"研判降级: {exc.message}")
            return _AssessOutcome(local, False)
        if isinstance(main_reply, BaseException):
            message = getattr(main_reply, "message", None) or str(main_reply)
            result.degradations.append(f"研判降级: {message}")
            # 主腿失败不等于因子腿没跑：它若成功，结论照常进台账——
            # 降级文本旁边躺着一份可用的交叉验证结论，比"什么都不留"有用得多。
            if not isinstance(factor_reply, BaseException) and factor_reply is not None:
                factor = self._parse_factor_assessment(factor_reply.payload)
                if factor is not None:
                    result.stage_notes["assess.factor_risk"] = factor
            return _AssessOutcome(local, False)
        response = main_reply

        try:
            assessed = AssessResponse.model_validate(response.payload)
        except ValidationError as exc:
            result.degradations.append(f"研判结论不合契约（{self._short_validation_error(exc)}），{fallback_note}")
            return _AssessOutcome(local, False)
        if assessed.region_code != region:
            result.degradations.append(f"研判结论区域 {assessed.region_code} 与请求 {region} 不一致，{fallback_note}")
            return _AssessOutcome(local, False)
        if request.candidate_hazards and assessed.hazard_type not in request.candidate_hazards:
            result.degradations.append(f"研判结论灾种 {assessed.hazard_type.value} 不在候选内，{fallback_note}")
            return _AssessOutcome(local, False)

        refs = [*result.stage_notes.get("data.inputs", []), *historical]
        memory_refs = assessed.assessment.get("memory_refs") or []
        if isinstance(memory_refs, list):
            refs.extend(
                {"dataset_id": "agent-memory", "version": "runtime", "record_id": key}
                for key in memory_refs[:3]
                if isinstance(key, str) and 0 < len(key) <= 128
            )
        if evidence is not None and evidence.site_profile is not None:
            from aegis.integrations.dataset_catalog import digest

            profile = evidence.site_profile.model_dump(mode="json")
            refs.append({"dataset_id": "site-profiles", "version": digest(profile)[:24], "record_id": region, "profile": profile})
        await self._record_data(
            result,
            "assess",
            refs,
            response,
            {
                "input": {"region": region, "quality": evidence.provenance.model_dump(mode="json") if evidence else None},
                "output": {
                    "risk_level": int(assessed.risk_level),
                    "hazard_type": assessed.hazard_type.value,
                    "evidence_refs": assessed.evidence_refs,
                },
            },
        )
        if refs:
            result.stage_notes["data.references"] = [ref for ref in refs if ref not in result.stage_notes.get("data.inputs", [])]

        verdict = assessed.to_verdict(hits=hits)
        if (receipt := model_receipt(response)) is not None:
            result.stage_models["assess"] = receipt
        # 因子交叉验证：与主结论**并列**记录，不改主结论（仲裁权在主研判手里，§3.2）。
        # 分歧要看得见——两套引擎给出不同等级时，人得有机会看一眼。
        if isinstance(factor_reply, BaseException):
            message = getattr(factor_reply, "message", None) or str(factor_reply)
            result.degradations.append(f"因子交叉验证降级: {message}")
        elif factor_reply is not None:
            factor = self._parse_factor_assessment(
                factor_reply.payload,
                expected_region=request.region_code,
                expected_hazards={hazard.value for hazard in candidates},
            )
            if factor is None:
                result.degradations.append(
                    "因子交叉验证结论不合契约或未通过隔离校验（不是第二意见/冒充真实定量/区域灾种不符），不作交叉参考"
                )
            else:
                result.stage_notes["assess.factor_risk"] = factor
                if int(factor.get("risk_level") or 0) != int(assessed.risk_level):
                    qualifier = "模拟/未标定第二意见，不作结论" if factor.get("is_mock") else "第二意见，不作结论"
                    result.degradations.append(
                        f"因子引擎（{qualifier}）与主研判分歧：主研判 {int(assessed.risk_level)} 级、"
                        f"因子引擎 {int(factor.get('risk_level') or 0)} 级，留待人工复核"
                    )
        # 双盲是增强腿：它失败时主结论照用第一遍，但这件事必须落在台账上——
        # 不落的后果是"双盲没做成"被读成"双盲做成了且一致"（铁律 7：降级要看得见）。
        blind = assessed.double_blind
        if blind.startswith("failed"):
            result.degradations.append(f"研判增强腿失败: {blind}（主结论取第一遍）")
        return _AssessOutcome(
            verdict,
            True,
            blind_status=blind,
            disagreement=response.disagreement,
            blind_mode=assessed.double_blind_mode,
        )

    async def _check_data_quality(
        self,
        payload: dict[str, Any],
        result: ChainResult,
        trace: str,
    ) -> dict[str, Any] | None:
        """证据质量门：这份证据够不够支撑一次研判。

        门只判"够不够"（`sufficient`），不判等级——定级仍然只有主研判一个出处。
        门不可用或应答不合契约时返回 None：调用方据此**继续**走主研判，不把门的缺席
        变成研判的缺席。
        """
        if not self._agent_ready(AgentType.ASSESS, "data_quality", result, stage="研判"):
            return None
        try:
            response = await self._gateway.dispatch(
                AgentType.ASSESS,
                Action.ASSESS_DATA_QUALITY,
                payload,
                trace_id=trace,
                capability="data_quality",
                deadline_ms=self.agent_txn_ms,
                ttl_ms=self.agent_txn_ttl_ms,
                priority=2,
            )
        except AegisError as exc:
            result.degradations.append(f"证据质量门降级: {exc.message}")
            return None
        verdict = self._parse_data_quality(response.payload)
        if verdict is None:
            result.degradations.append("证据质量门结论不合契约，按未设门处理")
            return None
        return verdict

    @staticmethod
    def _parse_data_quality(payload: dict[str, Any]) -> dict[str, Any] | None:
        """回收证据质量门应答：六个判据字段缺一不可，`sufficient` 必须是布尔。"""
        if not isinstance(payload, dict):
            return None
        required = ("is_valid", "completeness_ratio", "sufficient")
        if any(key not in payload for key in required):
            return None
        if not isinstance(payload.get("sufficient"), bool):
            return None
        try:
            ratio = float(payload.get("completeness_ratio") or 0.0)
        except (TypeError, ValueError):
            return None
        if not 0.0 <= ratio <= 1.0:
            return None
        return {
            "is_valid": bool(payload.get("is_valid")),
            "completeness_ratio": ratio,
            "validation_reason": str(payload.get("validation_reason") or ""),
            "sufficient": bool(payload.get("sufficient")),
            "reason": str(payload.get("reason") or ""),
            "missing_data": list(payload.get("missing_data") or [])[:32],
        }

    @staticmethod
    def _parse_factor_assessment(
        payload: dict[str, Any],
        *,
        expected_region: str | None = None,
        expected_hazards: set[str] | None = None,
    ) -> dict[str, Any] | None:
        """回收因子引擎应答：定级相关的字段缺一不可。

        这条腿的应答**不是** `assess.v1`（它有自己的动作），所以不拿 `AssessResponse`
        去校验——那份 DTO 是主研判的契约，套上来会逼这条腿去扮演另一个角色。

        阶段 19 / P3 的**隔离校验**（不满足就不作交叉参考，宁可少一条参考也不放行）：
          · 必须自报 `result_class=heterogeneous_second_opinion` 且 `advisory_only=True`；
          · 自称**非 mock** 的定量结果必须**通过定量准入闸门**——否则就是拿未标定方法冒充真实模型；
          · 区域与灾种必须与本次请求一致。
        """
        if not isinstance(payload, dict):
            return None
        if payload.get("result_class") != "heterogeneous_second_opinion" or payload.get("advisory_only") is not True:
            return None
        # 阶段 19 / P4：未定级的"占位等级"不是结论，不作交叉参考（不能拿它和主研判比高低）
        if payload.get("level_is_placeholder") is True:
            return None
        gate = payload.get("quantitative_gate")
        gate = gate if isinstance(gate, dict) else {}
        # 声称是真实定量结果：必须真的过了闸门（applied 且未 blocked），否则拒绝
        if payload.get("is_mock") is not True and not (gate.get("applied") is True and gate.get("blocked") is not True):
            return None
        if expected_region is not None and str(payload.get("region_code") or "") != expected_region:
            return None
        if expected_hazards is not None and str(payload.get("hazard_type") or "") not in expected_hazards:
            return None
        for key in ("hazard_type", "region_code", "risk_level", "confidence"):
            if key not in payload:
                return None
        try:
            level = int(payload["risk_level"])
            confidence = float(payload["confidence"])
        except (TypeError, ValueError):
            return None
        if not 1 <= level <= 5:
            return None
        if not 0.0 <= confidence <= 1.0:
            return None
        return {
            "hazard_type": str(payload.get("hazard_type") or ""),
            "region_code": str(payload.get("region_code") or ""),
            "risk_level": level,
            "confidence": confidence,
            "rationale": str(payload.get("rationale") or "")[:1000],
            "source": str(payload.get("source") or ""),
            "assessed_by": str(payload.get("assessed_by") or ""),
            "human_review_suggested": bool(payload.get("human_review_suggested")),
            # 隔离标记随台账一起留痕（不再只藏在 data_provenance 里被丢掉）
            "result_class": str(payload.get("result_class") or ""),
            "advisory_only": bool(payload.get("advisory_only")),
            "is_mock": bool(payload.get("is_mock", True)),
            "quantitative_gate": gate,
            "assessment_outcome": payload.get("assessment_outcome") if isinstance(payload.get("assessment_outcome"), dict) else {},
            "data_provenance": payload.get("data_provenance") if isinstance(payload.get("data_provenance"), dict) else {},
            # 因子信封原样带出：执行段的预警素材腿以 `assessment_status=scored` 为前提，
            # 而这个信封只有因子引擎给得出——它是研判段与执行段之间唯一的桥。
            "assessment": payload.get("assessment") if isinstance(payload.get("assessment"), dict) else {},
        }

    @classmethod
    def _request_hazard(cls, local: RiskVerdict | None, hits: list[TriggerHit], candidates: list[HazardType]) -> HazardType | None:
        """派单灾种必须与本地兜底结论同源：外部拒单/超时时，降级文本里的灾种就是台账里的灾种。

        本地结论灾种不在 hits 候选内（上报解析腿可能给出没有对应命中的灾种）时，退回按 score 选主灾种，
        保证 `AssessRequest.hazard_type ∈ candidate_hazards`。"""
        if local is not None and (not candidates or local.hazard_type in candidates):
            return local.hazard_type
        return cls._primary_hazard(hits)

    @staticmethod
    def _candidate_hazards(hits: list[TriggerHit]) -> list[HazardType]:
        seen = {hazard for hit in hits if (hazard := _hazard_or_none(hit.hazard_type)) is not None}
        return [hazard for hazard in HazardType if hazard in seen]

    @staticmethod
    def _primary_hazard(hits: list[TriggerHit]) -> HazardType | None:
        """按 hits 的最高 score 选主灾种；平票按 `HazardType` 的声明顺序（结果可复现）。"""
        best: HazardType | None = None
        best_score = -1.0
        best_order = len(_HAZARD_ORDER)
        for hit in hits:
            hazard = _hazard_or_none(hit.hazard_type)
            if hazard is None:
                continue
            score = float(hit.score)
            order = _HAZARD_ORDER[hazard]
            if score > best_score or (score == best_score and order < best_order):
                best, best_score, best_order = hazard, score, order
        return best

    @staticmethod
    def _short_validation_error(exc: ValidationError) -> str:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ())) or "payload"
        return f"{where}: {first.get('msg', '不合契约')}"[:200]

    # ---------- ③ 决策 ----------

    async def plan(self, result: ChainResult, trace: str) -> StageResult:
        verdict = result.verdict
        if verdict is None:
            raise ValueError("plan 段需要研判段的定级结论：编排器必须在研判早退后停手")
        before = len(result.degradations)
        async with instrumentation.span("stage_plan_ms", trace_id=trace) as span:
            with self._tracer.span("stage_plan_ms", trace_id=trace) as sp:
                units = await self._plan(verdict, result, trace)
            if not units:
                instrumentation.mark_error(span, "决策未产出任务单元", code="plan_empty")
            elif len(result.degradations) > before:
                instrumentation.mark_degraded(span, result.degradations[-1])
            instrumentation.set_attributes(span, span_attrs={"aegis.task_units": len(units)})
        result.task_units = units
        return StageResult(
            "plan",
            "agent" if any(u.created_by != "platform.task_parser" for u in units) else "local",
            bool(units),
            sp.finished_ms or 0.0,
            f"生成 {len(units)} 个任务单元",
            model_info=result.stage_models.get("plan"),
        )

    async def _plan(self, verdict: RiskVerdict, result: ChainResult, trace: str) -> list[StandardizedTaskUnit]:
        # 召回放在取本地剧本之前：无论最终由智能体还是本地剧本产出任务单元，
        # "参考过哪些历史案例"都是这条链路的证据，不该只在智能体在线时才存在。
        references = await self._recall_cases(verdict, result)
        local = self._task_parser.parse(verdict, event_id=result.event_id)
        if not self._agent_ready(AgentType.PLAN, "task_decompose", result, stage="决策"):
            return local
        # 检索块只在智能体在场时取：本地剧本不消费正文块，为它付一次 CPU 推理不值。
        context = await self._retrieve_context(verdict, result)
        try:
            response = await self._gateway.dispatch(
                AgentType.PLAN,
                Action.PLAN_STU,
                {
                    "event_id": result.event_id,
                    "risk": verdict.as_payload(),
                    "objective": "按灾种处置剧本生成标准化任务单元",
                    "constraints": {"sla_warning_gen_seconds": self._settings.sla_warning_gen_seconds},
                    "reference_cases": references,
                    "retrieved_context": context,
                    "historical_replay": bool(result.stage_notes.get("data.replay")),
                },
                trace_id=trace,
                capability="task_decompose",
                deadline_ms=self.agent_txn_ms,
                ttl_ms=self.agent_txn_ttl_ms,
                priority=1,
            )
        except AegisError as exc:
            result.degradations.append(f"决策降级: {exc.message}")
            return local

        raw_units = response.payload.get("task_units")
        if not isinstance(raw_units, list):
            result.degradations.append("决策产出不含 task_units，采用本地剧本")
            return local
        payloads = [u for u in raw_units if isinstance(u, dict)]
        if errors := self._contracts.stu_errors(payloads):
            result.degradations.append(f"STU 校验失败 {len(errors)} 项，采用本地剧本")
            return local
        try:
            units = [StandardizedTaskUnit.model_validate(p) for p in payloads]
        except Exception as exc:
            result.degradations.append(f"STU 解析失败: {exc}，采用本地剧本")
            return local
        if units and (receipt := model_receipt(response)) is not None:
            # 只有真采纳了智能体产的任务单元才记凭证：回落本地剧本那一程没有模型参与，
            # 记了就等于把本地结果算到某个模型头上。
            result.stage_models["plan"] = receipt
        citations = [item["dataset_ref"] for item in context if "dataset_ref" in item]
        allowed = {item["doc_id"] for item in citations}
        used = [ref.id for unit in units for ref in unit.input_data_refs if ref.id in allowed][:20]
        case_refs = [{"dataset_id": "knowledge-cases", "version": "runtime", "record_id": case} for case in result.reference_cases]
        await self._record_data(
            result,
            "plan",
            [*citations, *case_refs],
            response,
            {
                "input": {"retrieved_context": context, "reference_cases": references},
                "output": {"task_units": [unit.task_unit_id for unit in units], "citations": used},
            },
            cited=used,
        )
        if citations or case_refs:
            result.stage_notes.setdefault("data.references", []).extend([*citations, *case_refs])
        return units or local

    async def _recall_cases(self, verdict: RiskVerdict, result: ChainResult) -> list[dict[str, Any]]:
        """规划前的案例召回：LLM 与图谱都不进这条路径的必需依赖，失败只记降级、绝不阻断预警。

        预算来自 knowledge_recall_budget_ms：宁可少给几条参考案例，也不能让一次知识检索
        把"≤3min 预警生成"的窗口吃掉。命中切片由 `CaseMatch.planning_brief()` 给出，
        与案例知识 API 共用同一份映射（段实现不自己抄一遍字段）。
        """
        if self._knowledge is None:
            return []
        query = self._planning_query(verdict)
        try:
            matches: list[CaseMatch] = await self._knowledge.recall(
                query,
                hazard_type=verdict.hazard_type.value,
                region_code=verdict.region_code,
                limit=_CASE_RECALL_LIMIT,
                budget_ms=self._settings.knowledge_recall_budget_ms,
            )
        except Exception as exc:  # 知识层是增强腿：任何异常都降级，不外抛到预警路径
            log.warning("案例召回降级", extra={"trace_id": result.trace_id, "err": type(exc).__name__})
            result.degradations.append(f"案例召回降级: {type(exc).__name__}")
            return []

        result.reference_cases = [match.case_id for match in matches]
        return [match.planning_brief() for match in matches]

    @staticmethod
    def _planning_query(verdict: RiskVerdict) -> str:
        """案例召回与检索上下文共用同一句查询串：两处各拼一遍迟早漂成两个口径。"""
        return f"{verdict.hazard_type.cn} {verdict.region_code} {verdict.rationale}"

    async def _retrieve_context(self, verdict: RiskVerdict, result: ChainResult) -> list[dict[str, Any]]:
        """规划前的混合检索上下文：dense + 词法 + RRF，LLM 一次都不进这条回路。

        与案例召回的分工写在字段上就清楚了：`reference_cases` 是结构化的历史处置方案，
        `context_docs` 是按语义排好序的上下文块（当前是 pgvector 上的历史任务单元 + 案例语料）。
        预算来自 retrieval_budget_ms；密集腿因缺少连接而被"跳过"时不记降级——那是装配状态，
        已由 `/api/v1/integrations` 报出，写进每一条预警只会淹没真正的故障。
        """
        if self._retrieval is None:
            return []
        from aegis.retrieval.service import RetrievalQuery  # 延迟导入：段实现不因此依赖检索层的 I/O 面

        try:
            outcome = await self._retrieval.retrieve(
                RetrievalQuery(
                    text=self._planning_query(verdict),
                    k=_CONTEXT_DOC_LIMIT,
                    trace_id=result.trace_id,
                    budget_ms=self._settings.retrieval_budget_ms,
                )
            )
        except Exception as exc:  # 检索是增强腿：任何异常都降级，不外抛到预警路径
            log.warning("检索上下文降级", extra={"trace_id": result.trace_id, "err": type(exc).__name__})
            result.degradations.append(f"检索上下文降级: {type(exc).__name__}")
            return []

        for item in outcome.degradations:
            if not item.is_skipped:
                result.degradations.append(f"检索腿降级: {item.leg}/{item.reason}"[:160])
        result.context_docs = [doc.doc_id for doc in outcome.docs]
        references = [doc.as_reference() for doc in outcome.docs]
        if self._datasets is not None:
            for citation in references:
                try:
                    if reference := await self._datasets.cite(citation["doc_id"]):
                        citation["dataset_ref"] = reference
                except Exception:
                    result.degradations.append("部分检索出处暂不可用")
        return references

    # ---------- ④ 执行 ----------

    async def execute(
        self,
        result: ChainResult,
        trace: str,
        *,
        started_at: float,
        readings: list[TelemetryReading] | None = None,
    ) -> StageResult:
        """出文案、发预警、广播；产物写进 `result.warning`（None 表示发布失败）。

        `started_at` 必须是**链路起点**的 perf_counter 读数，由编排器传下来：
        `warning_generation_ms`（≤3min 那一项）量的就是"链路开始→预警就绪"，
        在生成步里现取会恒为 0。`readings` 用于判断本次链路是不是演练（见 `_broadcast`）。
        """
        verdict = result.verdict
        if verdict is None:
            raise ValueError("execute 段需要研判段的定级结论：编排器必须在研判早退后停手")
        before = len(result.degradations)
        async with instrumentation.span("stage_execute_ms", trace_id=trace) as span:
            with self._tracer.span("stage_execute_ms", trace_id=trace) as sp:
                warning, used_agent = await self._execute(verdict, result, trace, started_at=started_at, readings=readings)
            if warning is None:
                instrumentation.mark_error(span, "预警发布失败", code="execute_failed")
            elif len(result.degradations) > before:
                instrumentation.mark_degraded(span, result.degradations[-1])
            instrumentation.set_attributes(
                span, span_attrs={"aegis.warning_id": warning.warning_id if warning else "", "aegis.used_agent": used_agent}
            )
        result.warning = warning
        return StageResult(
            "execute",
            "agent" if used_agent else "local",
            warning is not None,
            sp.finished_ms or 0.0,
            ("历史预警草稿，未发布" if result.stage_notes.get("data.replay") else warning.warning_id) if warning else "预警发布失败",
            model_info=result.stage_models.get("execute"),
        )

    async def _execute(
        self,
        verdict: RiskVerdict,
        result: ChainResult,
        trace: str,
        *,
        started_at: float | None = None,
        readings: list[TelemetryReading] | None = None,
    ) -> tuple[WarningRecord | None, bool]:
        """出文案与发预警是两件事：智能体只产文案，发送与回执永远属于平台交付腿。

        升级前这里是这么写的：注册了 execute 智能体，就把它 ack 里的 `channel_results`
        直接当触达证据（`_parse_ack`），没给就替每条通道造一条 `status="delivered"` 的回执。
        那等于"谁来答这一跳，谁就能自己宣布送达"——≤20min 触达指标与 `warning_reach_ms`
        会跟着一起变成编的。现在：智能体的自报通道结果一律不采信（只留一行可见事实），
        触达记录只能来自 `DeliveryDispatcher.dispatch()` 的真回执。
        """
        draft = await self._warning_service.generate(verdict, event_id=result.event_id, trace_id=trace, started_at=started_at)
        record = draft.record
        replay = bool(result.stage_notes.get("data.replay"))
        drill = bool(result.stage_notes.get("data.drill")) or self._is_drill(readings)
        used_agent = False
        if self._agent_ready(AgentType.EXECUTE, "warn_publish", result, stage="执行"):
            content_ready = self._agent_ready(AgentType.EXECUTE, "warn_content", result, stage="执行")
            # 事实池算一次、两条腿共用：_copy_facts 是纯拼接，同参重复调只是白费
            content_refs = self._copy_facts(record, verdict)
            warn_task = self._gateway.dispatch(
                AgentType.EXECUTE,
                Action.EXECUTE_WARN,
                {
                    "warning_id": record.warning_id,
                    "level": int(record.risk_level),
                    "regions": record.region_codes,
                    "audiences": record.audiences,
                    "content": {"zh": record.body_zh, "bo": record.body_bo},
                    "channels": [] if replay or drill else record.channels,
                    "historical_replay": replay,
                    # 文案里的数字必须有出处可查：把预警事实的引用交给智能体，
                    # 回收时再拿同一批事实做防幻觉闸（§3.4 护栏）。
                    "content_refs": content_refs,
                },
                trace_id=trace,
                capability="warn_publish",
                deadline_ms=self.agent_txn_ms,
                ttl_ms=self.agent_txn_ttl_ms,
                priority=1,
            )
            content_task = (
                self._gateway.dispatch(
                    AgentType.EXECUTE,
                    Action.EXECUTE_WARN_CONTENT,
                    {
                        "warning_id": record.warning_id,
                        "level": int(record.risk_level),
                        "regions": record.region_codes,
                        "audiences": record.audiences,
                        "hazard_type": verdict.hazard_type.value,
                        # 风险结论：平台口径 + 因子引擎的信封。预警素材腿以
                        # `assessment_status=scored` 为前提（"数据门控已过、风险已评分"），
                        # 那个信封只有因子引擎给得出——研判段的因子腿是这两段之间唯一的桥。
                        "risk_result": self._material_risk_result(verdict, result),
                        "content_refs": content_refs,
                    },
                    trace_id=trace,
                    capability="warn_content",
                    deadline_ms=self.agent_txn_ms,
                    ttl_ms=self.agent_txn_ttl_ms,
                    priority=2,
                )
                if content_ready
                else None
            )
            try:
                if content_task is not None:
                    response, content_reply = await asyncio.gather(warn_task, content_task, return_exceptions=True)
                else:
                    response, content_reply = await warn_task, None
                if isinstance(response, BaseException):
                    # 原样重抛（NoCapableAgentError / 超期……各自的错误码与判别信息都在），
                    # 不压平成泛化 AegisError——那会把 no_agent/timeout 在台账里抹成 INTERNAL。
                    raise response
                used_agent = True
                if self._datasets is not None:
                    result.stage_notes["data.execute.agent"] = response.source
                pre_adopt = record
                record = self._adopt_agent_copy(record, response.payload, result, verdict=verdict)
                if record != pre_adopt and (receipt := model_receipt(response)) is not None:
                    # 只有智能体写的文字真的进了这条预警才记凭证：文案全被数字闸拦回、保留平台模板的那一程，
                    # 记上模型名字等于把模板产出的东西算到某个模型头上（与规划段同一条判据）。
                    result.stage_models["execute"] = receipt
                # 预警素材腿：只产素材（CAP 报文 / 建议动作 / 解释文本），**不持发布权**。
                # 素材进台账（stage_notes），不进这条预警的正文——发布口径仍由平台执行内环负责。
                if isinstance(content_reply, BaseException):
                    message = getattr(content_reply, "message", None) or str(content_reply)
                    result.degradations.append(f"预警素材腿降级: {message}")
                elif content_reply is not None:
                    material = self._parse_warn_content(content_reply.payload)
                    if material is None:
                        result.degradations.append("预警素材不合契约，不作素材采用")
                    else:
                        result.stage_notes["execute.warn_content"] = material
                        if material.get("is_mock") is True:
                            # 素材建立在模拟/未标定的因子信封上：如实落一条降级，别让它被当成正式依据
                            result.degradations.append("预警素材基于模拟/未标定的因子信封（第二意见），仅作草稿，不作发布依据")
            except AegisError as exc:
                result.degradations.append(f"执行智能体失败，文案回落平台模板: {exc.message}")
        if replay:
            result.stage_notes["data.preview"] = {"warning_id": record.warning_id, "title": record.title_zh}
            return record, used_agent
        try:
            dispatched = await self._publisher.release(record, trace=trace, drill=drill)
        except AllChannelsFailedError as exc:
            result.errors.append(f"全部通道失败: {exc.message}")
            return None, used_agent
        self._warnings[dispatched.warning_id] = dispatched
        self._evict_warnings()
        return dispatched, used_agent

    def _evict_warnings(self) -> None:
        """超出窗口就丢最旧的。

        dict 按插入序迭代，删掉最前面的若干条即可（Python 3.7+ 的 dict 保序）。
        同 warning_id 覆盖时长度不变，不会误删。
        """
        overflow = len(self._warnings) - self._warnings_window
        if overflow <= 0:
            return
        for warning_id in list(self._warnings)[:overflow]:
            self._warnings.pop(warning_id, None)

    @staticmethod
    def _copy_facts(record: WarningRecord, verdict: RiskVerdict) -> str:
        """给文案防幻觉闸用的事实池：平台已产出的预警正文 + 定级依据与证据引用。

        只做拼接、不改数值——数字口径的唯一真源仍是 record 与 verdict，智能体不能往里加东西。
        """
        refs = [f"{hit.rule_id}={hit.score}" for hit in verdict.hits]
        return " ".join(
            [
                record.title_zh,
                record.body_zh,
                record.body_bo or "",
                " ".join(record.region_codes),
                str(int(record.risk_level)),
                verdict.rationale,
                f"confidence={verdict.confidence}",
                *refs,
            ]
        )

    @staticmethod
    def _material_risk_result(verdict: RiskVerdict, result: ChainResult) -> dict[str, Any]:
        """给预警素材腿的风险结论：平台口径 + 因子引擎的信封。

        因子信封（`assessment`）来自研判段的因子交叉验证腿——它是"数据门控已过、风险已
        评分"的唯一出处，平台自己的 RiskVerdict 没有这层。没有信封时素材腿会判"条件不
        满足"并给出空素材：那是**如实**，不是失败。
        """
        payload = dict(verdict.as_payload())
        payload["status"] = "success"
        factor = result.stage_notes.get("assess.factor_risk") or {}
        envelope = factor.get("assessment") if isinstance(factor, dict) else {}
        payload["assessment"] = envelope if isinstance(envelope, dict) else {}
        # 阶段 19 / P3：素材腿必须知道这个信封是**第二意见**来的、是不是模拟的
        payload["assessment_source"] = "factor_engine_second_opinion"
        payload["second_opinion_only"] = True
        payload["assessment_is_mock"] = bool(factor.get("is_mock", True)) if isinstance(factor, dict) else True
        return payload

    @staticmethod
    def _parse_warn_content(payload: dict[str, Any]) -> dict[str, Any] | None:
        """回收预警素材应答。

        **只认素材**：应答里没有"已发布"、没有通道回执、没有官方等级——发布权在平台
        执行内环，触达证据只认平台交付腿的真回执（铁律 7）。这里若读到这些字段，说明
        契约被改了，宁可弃用整份素材。
        """
        if not isinstance(payload, dict):
            return None
        if not payload.get("content_only"):
            return None
        for banned in ("alert_status", "official_grade", "channel_results"):
            if payload.get(banned):
                return None
        return {
            "explanation_text": str(payload.get("explanation_text") or "")[:2000],
            "suggested_actions": list(payload.get("suggested_actions") or [])[:16],
            "cap_xml": str(payload.get("cap_xml") or "")[:20000],
            "cap_dict": payload.get("cap_dict") if isinstance(payload.get("cap_dict"), dict) else {},
            "based_on": list(payload.get("based_on") or [])[:16],
            "warning_level": str(payload.get("warning_level") or "")[:32],
            "target_region": str(payload.get("target_region") or "")[:64],
            "is_mock": bool(payload.get("is_mock")),
        }

    @staticmethod
    def _adopt_agent_copy(record: WarningRecord, payload: dict[str, Any], result: ChainResult, *, verdict: RiskVerdict) -> WarningRecord:
        """采纳智能体的文案，但采纳的是【文字】不是送达：数字必须都在事实池里，否则整段弃用。"""
        claims = payload.get("channel_results")
        if isinstance(claims, list) and claims:
            result.degradations.append(f"执行智能体自报 {len(claims)} 条通道结果未采信（无 dispatcher 凭证）：触达证据只认平台交付腿回执")
        facts = HazardStages._copy_facts(record, verdict)
        update: dict[str, Any] = {}
        for slot in ("title_zh", "body_zh", "body_bo"):
            value = payload.get(slot)
            if not isinstance(value, str) or not value.strip():
                continue
            invented = sorted(invented_numbers(value, facts))
            if invented:
                result.degradations.append(f"执行智能体文案含预警事实之外的数字 {invented}，该字段弃用，保留平台模板")
                continue
            update[slot] = value
        copies = payload.get("audience_copies")
        if isinstance(copies, dict):
            kept: dict[str, str] = {}
            dropped: list[str] = []
            for role, text in copies.items():
                if not isinstance(role, str) or not isinstance(text, str) or not text.strip():
                    continue
                bad = sorted(invented_numbers(text, facts))
                if bad:
                    dropped.append(role)
                else:
                    kept[role.strip()] = text.strip()
            if dropped:
                result.degradations.append(f"执行智能体受众分支 {sorted(dropped)} 含预警事实之外的数字，不入库")
            if kept:
                update["audience_copies"] = kept
        if not update:
            return record
        adopted = record.model_copy(update=update)
        result.degradations.append("预警文案取自执行智能体（送达记录仍由平台交付腿产生）")
        return adopted

    @staticmethod
    def _is_drill(readings: list[TelemetryReading] | None) -> bool:
        """本次链路是不是演练：读数**全部**来自模拟器才算。

        一半真一半假的数据混进来的链路，按真实告警处置——宁可多提醒一次，
        也不让演练标识吞掉一次真警（升级只对真实告警生效，漏标演练是反向危险）。
        人工上报（没有读数）不算演练。
        """
        return bool(readings) and all(reading.source == "simulator" for reading in (readings or []))

    # ---------- ⑤ 反馈 ----------

    async def feedback(self, result: ChainResult, trace: str) -> StageResult:
        """回执汇总 → 派发给反馈智能体归因 → 状态进 ops 流。

        §3.5 的归因、阈值建议、教训写记忆都发生在 FeedbackAgent 内环里；这一段负责把它**叫起来**
        并把采纳结果记进台账。此前只广播不派发，于是智能体在册却收不到请求，那三件事在真栈上
        发生 0 次。
        """
        before = len(result.degradations)
        async with instrumentation.span("stage_feedback_ms", trace_id=trace) as span:
            with self._tracer.span("stage_feedback_ms", trace_id=trace) as sp:
                attribution, suggestion_ledger = await self._feedback(result.warning, trace, result)
            if len(result.degradations) > before:
                instrumentation.mark_degraded(span, result.degradations[-1])
            instrumentation.set_attributes(span, span_attrs={"aegis.reach_expected": result.warning is not None})
        return StageResult(
            "feedback",
            "agent" if attribution is not None else "local",
            True,
            sp.finished_ms or 0.0,
            # 归因结论要点进台账：`chain_runs.stages` 是事后唯一还能查到的地方
            self._feedback_note(attribution, suggestion_ledger),
            model_info=result.stage_models.get("feedback"),
        )

    @staticmethod
    def _feedback_note(attribution: dict[str, Any] | None, suggestion_ledger: str = "none") -> str:
        if attribution is None:
            return "触达回执已归档"
        head = (
            f"触达回执已归档｜效果分 {attribution['effect_score']:.3f}"
            f"｜归因腿 {attribution['decided_by']}｜建议 {attribution['suggestion_status']}"
        )
        if attribution["suggestion_status"] != "pending_human_review":
            return head
        # 建议"挂着待谁确认"必须能说出口：只在 ops 瞬时指标里过一遍，值班员下次看见它就没了
        return f"{head}｜建议入账 {suggestion_ledger}"

    async def _feedback(self, record: WarningRecord | None, trace: str, result: ChainResult) -> tuple[dict[str, Any] | None, str]:
        """归因结论 + 一句"这条建议入账了没有"。第二个返回值进段注，不进取证载荷。"""
        if record is None:
            return None, "none"
        deliveries = record.deliveries
        delivered = sum(1 for d in deliveries if d.status in ("delivered", "retried"))
        failed = sum(1 for d in deliveries if d.status == "failed")
        reach_stats = {
            "channels": len(deliveries),
            "total": len(deliveries),
            "delivered": delivered,
            "failed": failed,
            "pending": max(0, len(deliveries) - delivered - failed),
            "reach_seconds": record.reach_seconds(),
        }
        response_state = "pending" if delivered else "unknown"
        attribution: dict[str, Any] | None = None
        if self._agent_ready(AgentType.FEEDBACK, "reach_track", result, stage="反馈"):
            try:
                response = await self._gateway.dispatch(
                    AgentType.FEEDBACK,
                    Action.FEEDBACK_ATTRIBUTE,
                    {
                        "warning_id": record.warning_id,
                        "region_code": record.region_codes[0] if record.region_codes else "",
                        "reach_stats": reach_stats,
                        "response_state": response_state,
                        "historical_replay": bool(result.stage_notes.get("data.replay")),
                    },
                    trace_id=trace,
                    capability="reach_track",
                    deadline_ms=self.agent_txn_ms,
                    ttl_ms=self.agent_txn_ttl_ms,
                )
            except AegisError as exc:
                # 反馈段排在预警已发布之后：它失败只能塌自己这一腿，不许把已经发出去的预警拖回降级
                result.degradations.append(f"反馈归因降级: {exc.message}")
            else:
                if self._datasets is not None:
                    result.stage_notes["data.feedback.agent"] = response.source
                parsed = self._parse_agent_feedback(response.payload)
                if parsed is None:
                    result.degradations.append("反馈结论不合契约，按平台回执归档")
                else:
                    attribution = parsed
                    # 凭证只跟着真正由模型产出的归因走：`decided_by=local` 时那段文字是规则摘要，
                    # 记到模型头上与"规划回落本地剧本不记凭证"是同一条判据。
                    if parsed["decided_by"] == "agent" and (receipt := model_receipt(response)) is not None:
                        result.stage_models["feedback"] = receipt
        payload: dict[str, Any] = {
            "warning_id": record.warning_id,
            "reach_stats": reach_stats,
            "response_state": response_state,
            "observed_at": now_iso(),
        }
        if attribution is not None:
            payload.update(attribution)
        if result.stage_notes.get("data.replay"):
            return attribution, "none"
        event = make_event(
            source="platform.feedback",
            action=Action.FEEDBACK_STATUS.value,
            trace_id=trace,
            target="platform.feedback_sink",
            payload=payload,
        )
        await self._gateway.publish_to(subjects.ops("feedback", "status"), event)
        return attribution, await self._record_suggestion(attribution, record, trace)

    async def _record_suggestion(self, attribution: dict[str, Any] | None, record: WarningRecord, trace: str) -> str:
        """把"待人工确认"的阈值建议交给台账；没这条腿、或台账自己不收，都要能说出是哪一种。

        放在发布事件**之后**：入账失败不许拖走已经归好因的 ops 事件——那条是 §3.5 的凭据，
        而这一笔只是让它可被消解。`attribution is None`（降级轨没有归因）也算"没有建议可入账"，
        不是错误。
        """
        if attribution is None or attribution["suggestion_status"] != "pending_human_review":
            return "none"
        if self._suggestions is None:
            return "skipped_no_sink"
        return await self._suggestions.record(
            trace_id=trace,
            attribution=attribution,
            warning_id=record.warning_id,
            region_code=record.region_codes[0] if record.region_codes else "",
            hazard_type=record.hazard_type,
        )

    @staticmethod
    def _parse_agent_feedback(payload: dict[str, Any]) -> dict[str, Any] | None:
        """只收契约内的字段；效果分不是 0—1 的数就整份弃用（宁可没有归因，不要编一个）。"""
        try:
            score = float(payload["effect_score"])
            text = str(payload["attribution"])
        except (KeyError, TypeError, ValueError):
            return None
        if not 0.0 <= score <= 1.0 or not text:
            return None
        return {
            "effect_score": round(score, 3),
            "attribution": text[:500],
            "unreached_audiences": [str(item) for item in (payload.get("unreached_audiences") or [])][:16],
            "lag_stage": str(payload.get("lag_stage", ""))[:120],
            "threshold_suggestion": str(payload.get("threshold_suggestion", ""))[:500],
            "suggestion_status": str(payload.get("suggestion_status", "none")),
            "decided_by": str(payload.get("decided_by", "local")),
        }
