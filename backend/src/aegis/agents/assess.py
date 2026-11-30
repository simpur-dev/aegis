"""assess 研判智能体内环（§3.2）：LLM 结构化定级 + 双盲交叉验证 + D10 溯源。

R1/R8/R11 的落点：定级由 `chat_structured`（1–5 枚举强约束，越界即拒）产出，红/橙级触发
双盲（第二评估 + 分歧仲裁），结论自带 `model_info`（可复现）与 `disagreement`。两腿在
规则轨预触发（请求带 `rule_level`）时**并行**发出，预触发落空则按模型自己的结论补跑串行
第二腿——覆盖面不减，时延省一半的那条路要预触发才成立。取数经注入的
`AssessContextProvider`（Protocol），**不碰存储层**；LLM 缺位/超时/不合规一律让内环异常上抛，
由 agentkit 回执 error、平台规则降级轨接管（LLM 不可用≠平台不可用）。
上抛只适用于**关键路径**（第一遍定级）：双盲是增强腿，它的失败在腿内收口成 `double_blind=failed_*`
并保留第一遍结论——一次模型故障不该废掉已经拿到的研判。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field, ValidationError, field_validator

from aegis.agents.agentkit import AgentKit, Reply
from aegis.domain.assess import AssessRequest, AssessResponse
from aegis.domain.enums import HazardType, RiskLevel
from aegis.domain.messages import AgentMessage, ModelInfo, now_iso
from aegis.domain.provenance import DataProvenance
from aegis.observability.tracer import percentile
from aegis.services.llm.prompt_guard import fence_untrusted
from aegis.services.memory.memory import MemoryService, new_memory_record_id

log = logging.getLogger("aegis.agents.assess")


class AssessVerdict(BaseModel):
    """LLM 结构化定级的目标 schema：1–5 枚举冻结、置信度 0..1、rationale/evidence 必填可溯源。"""

    model_config = {"extra": "forbid"}

    risk_level: int = Field(ge=1, le=5)
    #: 灾种必须逐字落在 `HazardType` 上。此前这格是无约束 str：模型交回
    #: "暴雨诱发山洪、泥石流及滑坡" 也算通过，于是下游 `HazardType(...)` 要么炸、要么静默变 unknown
    #: ——那正是"定级一致率/灾种对不对"最容易被抹平的地方。
    hazard_type: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)

    @field_validator("risk_level")
    @classmethod
    def _frozen(cls, v: int) -> int:
        if v not in tuple(int(x) for x in RiskLevel):
            raise ValueError("等级必须落在 1-5 冻结枚举内")
        return v

    @field_validator("hazard_type")
    @classmethod
    def _hazard_in_enum(cls, v: str) -> str:
        allowed = tuple(str(item.value) for item in HazardType)
        if v not in allowed:
            raise ValueError(f"未知 hazard_type: {v}（只允许 {'/'.join(allowed)}）")
        return v


@runtime_checkable
class AssessContextProvider(Protocol):
    """研判佐证来源的窄接口（retrieval/cases/graph/memory 的 MB 期门面）。缺位即空上下文。"""

    async def corroborate(self, *, region_code: str, hazard_hint: str | None, hits: list[Any]) -> dict[str, Any]: ...


@dataclass
class AssessAgent(AgentKit):
    context: AssessContextProvider | None = None
    #: 群体认知记忆门面（§4.3）：在场则读同区域历史研判进上下文、并把本次结论写回共享命名空间。
    memory: MemoryService | None = None
    double_blind: bool = True
    #: 双盲分歧仲裁：初值未实测（联调回填）。一致时置信度上调的幅度同样未实测。
    confidence_floor: float = 0.6
    confidence_boost: float = 0.1
    #: 双盲预算门槛（未实测初值）：deadline 低于此就不跑第二/三次评估——它是增强腿、非关键路径（§3.2）。
    double_blind_min_deadline_ms: int = 800
    #: 增强腿的预算倍数（未实测初值）：跑下一条腿前，要求剩余预算 ≥ 此倍 × 上一次真实调用耗时。
    #: 真机实测教训：只看请求 deadline（20s）等于永远不跳过——深言并发下单次 1.3–5.6s，
    #: 串行 2–3 次就把事务拖到 19.5s 撞死在 deadline 上（协同成功率因此掉到 0.81）。
    #: 用"已观测到的真实耗时"做门槛，慢的时候主动少跑增强腿并留痕，快的时候双盲照跑。
    blind_budget_factor: float = 1.5

    def _budget_left(self, request: AgentMessage, started_at: float) -> float:
        """剩余预算（ms）：请求 deadline 减去本次内环已花掉的时间；没给 deadline 就当宽裕。

        只用来决定要不要再花一次模型调用——增强腿可以少跑，关键路径（第一条结论）不能没有。
        """
        if request.deadline_ms is None:
            return float("inf")
        return request.deadline_ms - (time.perf_counter() - started_at) * 1000

    def _llm(self) -> Any:
        """内环唯一的 LLM 出口。缺位在 `handle` 入口就抛，这里只做类型收窄（mypy 看不见那句判空）。"""
        if self.llm is None:
            raise RuntimeError("assess 内环需要 LLM 网关（缺位由平台规则降级轨接管）")
        return self.llm

    def _pre_flagged_high_risk(self, rule_level: RiskLevel | None) -> bool:
        """规则轨（平台风险引擎）已经把这次事件报成红/橙——并行预发第二腿的依据。

        它只回答"要不要现在就开两腿"，不参与判定：结论的出处仍然只有模型那一份。
        请求没带这一格（老调用方）就是不预触发，走原来的"模型报红/橙后补跑第二腿"。
        """
        if rule_level is None:
            return False
        return int(rule_level) <= int(RiskLevel.ORANGE)

    def _recent_grade_p50_ms(self) -> float:
        """网关台账里 `assess` 任务的历史 p50：并行发车之前唯一能拿到的耗时事实。

        台账在真实网关上是一个方法（`LlmGateway.usage_records()`）。按属性读会拿到绑定方法，
        迭代它就是 TypeError——而这条路径只在规则轨报红/橙时才走，恰好把最该研判的事件打回本地轨。
        """
        # 新形态：网关维护 per-task 尾窗 p50（O(1) 读，见 LlmGateway.latency_p50_for_task）
        tail = getattr(self.llm, "latency_p50_for_task", None)
        if callable(tail):
            return float(tail("assess"))
        # 旧形态回退（假网关/未接统计）：全量扫台账（兼容保留，量级由调用方承担）
        ledger = getattr(self.llm, "usage_records", None)
        records = ledger() if callable(ledger) else []
        latencies = sorted(float(record.latency_ms) for record in records if getattr(record, "task", "") == "assess")
        return percentile(latencies, 50) if latencies else 0.0

    def _pair_affordable(self, request: AgentMessage, started_at: float) -> bool:
        """现在就发两条腿吗：deadline 太紧整对不开；有历史耗时时还要求剩余预算够 p50 的倍数。

        串行那一程当场拿"上一趟实测"做判据，并行必须在发车前就有数——所以读的是调用台账。
        读不到（新装、假网关）时只按 deadline 判：宁可不预估，也不拍一个数当事实。
        """
        deadline = request.deadline_ms
        if deadline is not None and deadline < self.double_blind_min_deadline_ms:
            return False
        estimate = self._recent_grade_p50_ms()
        return estimate <= 0.0 or self._budget_left(request, started_at) >= self.blind_budget_factor * estimate

    async def _grade(self, *, task: str, base_vars: dict[str, str], request: AgentMessage) -> tuple[AssessVerdict, float]:
        """一趟结构化定级 + 它的真实耗时（增强腿的预算闸用的是这个数，不是常量）。"""
        started = time.perf_counter()
        verdict = await self._llm().chat_structured(
            [],
            schema=AssessVerdict,
            task=task,
            prompt_key="assess",
            prompt_vars=base_vars,
            agent_id=self.agent_id,
            trace_id=request.trace_id,
        )
        return verdict, (time.perf_counter() - started) * 1000

    async def _blind_leg(self, *, base_vars: dict[str, str], request: AgentMessage) -> tuple[AssessVerdict | BaseException, float]:
        """第二评估（异模型路由、上下文独立，§3.2）：失败不外抛，把异常本身交回调用方。

        并行时它是 `gather` 的一路——抛出会让另一路一起被取消，整段研判跟着死（那就是 MB-7c 修掉的
        那个形状）；串行时它同样只该收口在增强腿。两种走法共用"异常当结果返回"这一个形状。
        """
        started = time.perf_counter()
        try:
            verdict = await self._llm().chat_structured(
                [],
                schema=AssessVerdict,
                task="arbitration",
                prompt_key="assess",
                prompt_vars=base_vars,
                agent_id=self.agent_id,
                trace_id=request.trace_id,
            )
        except Exception as exc:
            return exc, (time.perf_counter() - started) * 1000
        return verdict, (time.perf_counter() - started) * 1000

    async def _resolve_blind(
        self,
        first: AssessVerdict,
        second: AssessVerdict,
        *,
        request: AgentMessage,
        started_at: float,
        leg_ms: float,
        region: str,
        hits: list[Any],
        ctx: dict[str, Any],
        history: str = "",
    ) -> tuple[AssessVerdict, bool | None, str]:
        """两腿都在：一致则上调置信，分歧则第三 call 仲裁（两份 rationale 并入）；仲裁失败也只在增强腿内收口。"""
        if int(second.risk_level) == int(first.risk_level):
            boosted = first.model_copy(update={"confidence": min(0.99, first.confidence + self.confidence_boost)})
            return boosted, False, "agreed"
        if self._budget_left(request, started_at) < self.blind_budget_factor * leg_ms:
            # 分歧已经发生却没时间仲裁：取更保守（等级更高=数字更小）的一条，并留痕
            conservative = first if int(first.risk_level) <= int(second.risk_level) else second
            return conservative, True, "arbitrated_skipped_budget"
        arb_vars = self._prompt_vars(region=region, hits=hits, ctx=ctx, divergence=(first, second), history=history)
        try:
            arb, _ = await self._grade(task="arbitration", base_vars=arb_vars, request=request)
        except Exception as exc:
            log.warning(
                "研判双盲仲裁腿失败，保留第一遍结论",
                extra={"leg": "arbitration", "err": type(exc).__name__, "trace_id": request.trace_id},
            )
            # 仲裁没落地就还没做出比较：既不能说一致，也不能说已判定分歧
            return first, None, f"failed_arbitration:{type(exc).__name__}"
        return arb, True, "arbitrated"

    async def stop(self) -> None:
        """停机时关掉取数门面自建的 HTTP 客户端。

        `RestAssessContext` 复用 client（否则每次请求都要重载 CA 证书包，实测 11 ms/次
        且阻塞事件循环），复用就意味着它有连接池要关——**谁建谁关**。
        MCP 门面没有可关的东西（会话按次开合），故用"有 aclose 才关"的口径。
        """
        await super().stop()
        close = getattr(self.context, "aclose", None)
        if close is not None:
            await close()

    async def handle(self, request: AgentMessage) -> Reply:
        if self.llm is None:
            raise RuntimeError("assess 内环需要 LLM 网关（缺位由平台规则降级轨接管）")
        # 预算与网关同锚：从请求到达算起，不是从 handle 开始算（排队时间不是免费的）
        started_at = time.perf_counter() - self.elapsed_ms(request) / 1000
        try:
            req = AssessRequest.model_validate(request.payload or {})
        except ValidationError as exc:
            raise RuntimeError(f"研判请求不合 assess.v1：{len(exc.errors())} 处字段错误") from exc
        region = req.region_code
        hits = [hit.model_dump(mode="json") for hit in req.hits]
        hazard_hint = req.hazard_type.value if req.hazard_type is not None else self._first_hazard(hits)

        ctx: dict[str, Any] = {}
        if self.context is not None and not req.historical_replay:
            ctx = await self.context.corroborate(region_code=region, hazard_hint=hazard_hint, hits=list(hits))

        # §3.2：同区域历史研判经共享记忆命名空间回注上下文（跨事件的经验闭环）。缺位/失败只降级不阻断。
        if self.memory is not None and not req.historical_replay:
            try:
                prior = await self.memory.read_shared(kind="assessment", region_code=region or None, limit=3)
                if prior:
                    ctx = {**ctx, "memory": [record.content for record in prior], "memory_refs": [record.record_id for record in prior]}
            except Exception as exc:
                log.warning("assess 历史研判召回降级", extra={"err": type(exc).__name__})

        # 历史画像块：直接读证据包的 site_profile 属性（不是 observations）——观测列表有
        # 48 条上限、裁剪从尾部切，history_* 恰好排在尾部会被静默切掉；画像属性不受该上限影响，
        # 且这里要的是"描述性先验"，与因子观测的用途本就不同。
        # 它是**先验**不是实时观测——提示词指引"参考构成、不得据此抬等级"。
        history_block = ""
        if req.evidence is not None and req.evidence.site_profile is not None:
            history_pairs = [
                (attribute.key, attribute.value)
                for attribute in req.evidence.site_profile.attributes
                if attribute.key.startswith("history_")
            ]
            if history_pairs:
                history_block = "该区域历史灾害画像（公路台账统计，先验非实时证据）：" + "；".join(
                    f"{key}={value}" for key, value in history_pairs
                )
                # 季节偏离：确定性信号，由画像的 peak_month 与当前月份算（不让模型自己做月份算术）。
                peak_raw = next((str(value) for key, value in history_pairs if key == "history_peak_month"), "")
                season = self._seasonal_deviation(peak_raw, req.evidence.generated_at)
                if season:
                    history_block += f"；季节提示：{season}"
        if req.evidence is not None and req.evidence.historical_references:
            references = [item.model_dump() for item in req.evidence.historical_references]
            history_block += "\n历史地理参考（仅用于背景说明，禁止作为实时触发和定级依据）：" + str(references)
        base_vars = self._prompt_vars(region=region, hits=hits, ctx=ctx, history=history_block)
        # §3.2 要求"并行第二评估"，但"要不要第二腿"的触发条件（初始定级 ≤2）长在模型的第一份结论上——
        # 那是第二腿发车之前拿不到的东西。所以并行只在**规则轨已经报了红/橙**时预触发：`rule_level` 是
        # 平台在 dispatch 之前就算好的事实，拿它当预触发不引入新阈值，也不参与判定（结论的出处仍然只有
        # 模型那一份）。预触发不成立时照旧在模型报出红/橙后补跑第二腿：覆盖面不减，只是那一程串行。
        blind_status = "not_applicable"
        blind_mode = ""
        second_leg: tuple[AssessVerdict | BaseException, float] | None = None
        if self.double_blind and self._pre_flagged_high_risk(req.rule_level) and self._pair_affordable(request, started_at):
            blind_mode = "parallel"
            # return_exceptions=True：主腿抛出时 gather 的默认行为是**连坐取消**第二腿——
            # 被取消一路的 chat_structured 半途死亡：无台账行（首过率分母漏计）+ 半开试探
            # 名额泄漏（取消是 BaseException）。两路都收尸后再决定：主腿失败照旧上抛
            # （stages 的降级语义不变），第二腿的结果/异常照常消费。
            main_outcome, blind_outcome = await asyncio.gather(
                self._grade(task="assess", base_vars=base_vars, request=request),
                self._blind_leg(base_vars=base_vars, request=request),
                return_exceptions=True,
            )
            if isinstance(main_outcome, BaseException):
                # 主腿失败照旧上抛（stages 的降级语义不变）——但第二腿已收尸，不连坐取消
                if not isinstance(blind_outcome, BaseException):
                    second_leg = (blind_outcome[0], blind_outcome[1])
                raise main_outcome
            first, first_ms = main_outcome
            # blind_outcome 是 (verdict|BaseException, float) 元组或 BaseException；
            # 元组形态赋给 second_leg（消费方的 isinstance 分支收口异常），异常形态（腿内
            # 收口失败时 gather 已转成值，这里不会再是裸异常）保持 None 走既有 not_applicable。
            if not isinstance(blind_outcome, BaseException):
                second_leg = (blind_outcome[0], blind_outcome[1])
        else:
            first, first_ms = await self._grade(task="assess", base_vars=base_vars, request=request)
            # 双盲只对高危（红=1/橙=2）触发（§8 成本对策）；一致则上调置信，分歧则第三 call 仲裁。
            if self.double_blind and int(first.risk_level) <= int(RiskLevel.ORANGE):
                deadline = request.deadline_ms
                if deadline is not None and deadline < self.double_blind_min_deadline_ms:
                    # §3.2：双盲是增强腿、非关键路径——deadline 紧张时跳过并留痕，不冒超期风险。
                    blind_status = "skipped_deadline"
                elif self._budget_left(request, started_at) < self.blind_budget_factor * first_ms:
                    blind_status = "skipped_budget"
                    log.info(
                        f"研判双盲增强腿跳过：剩余预算不足上一次调用的 {self.blind_budget_factor:.1f} 倍",
                        extra={"first_ms": round(first_ms, 1)},
                    )
                else:
                    blind_mode = "serial"
                    second_leg = await self._blind_leg(base_vars=base_vars, request=request)

        final = first
        disagreement: bool | None = None
        if second_leg is not None:
            outcome, second_ms = second_leg
            if isinstance(outcome, BaseException):
                # 增强腿的失败/取消只能收口在增强腿：第一遍结论已经到手，第二/三遍任何异常
                # 都不许穿出 handle()——穿出就等于用一次模型故障废掉整段研判（真机 503 风暴
                # 实测：四条链路 stages 全成 mode=local、协同成功率 0.0，而第一遍结论本可以
                # 活下来）。gather 收尸路径取消的第二腿此前落 not_applicable，与 parallel
                # 自相矛盾——统一如实落 failed_second:*。
                blind_status = f"failed_second:{type(outcome).__name__}"
                log.warning(
                    "研判双盲增强腿失败，保留第一遍结论",
                    extra={"leg": "second", "err": type(outcome).__name__, "trace_id": request.trace_id},
                )
            else:
                final, disagreement, blind_status = await self._resolve_blind(
                    first,
                    outcome,
                    request=request,
                    started_at=started_at,
                    leg_ms=max(first_ms, second_ms),
                    region=region,
                    hits=hits,
                    ctx=ctx,
                    history=history_block,
                )

        # §3.2 双盲状态如实留痕：agreed / arbitrated / skipped_deadline / skipped_budget /
        # arbitrated_skipped_budget / not_applicable —— 收腿这件事必须看得见，不能伪装成"跑了且一致"。
        # 这两遍是同时发的还是排队发的由 `double_blind_mode` 记录；"" 就是压根没开。
        # 取数哪条腿没拿到（REST 503/超时/连不上）放进 assessment，否则"没有佐证"会读成"佐证就是这些"。
        result_payload = self._to_response(final, req=req, blind_status=blind_status, blind_mode=blind_mode, ctx=ctx)

        if self.memory is not None and not req.historical_replay:
            try:
                await self.memory.write_shared(
                    kind="assessment",
                    agent_id=self.agent_id,
                    record_id=new_memory_record_id(),
                    content=f"{int(final.risk_level)}级/{final.hazard_type}：{final.rationale[:180]}",
                    region_code=region or None,
                    refs=[str(e) for e in (result_payload.get("evidence_refs") or [])][:8],
                    disagreement=bool(disagreement),
                    valid_at=now_iso(),
                )
            except Exception as exc:
                log.warning("assess 研判写记忆降级", extra={"err": type(exc).__name__})

        return Reply(payload=result_payload, model_info=self._provenance(), disagreement=disagreement)

    def _to_response(
        self,
        verdict: AssessVerdict,
        *,
        req: AssessRequest,
        blind_status: str,
        blind_mode: str,
        ctx: dict[str, Any],
    ) -> dict[str, Any]:
        """内部定级 → 统一 `AssessResponse` 载荷（平台侧直接按契约校验，不再做字段解析）。"""
        evidence = list(verdict.evidence_refs) or [self._rule_id(h) for h in req.hits]
        rationale = verdict.rationale
        if verdict.confidence < self.confidence_floor:
            # 低置信不拦发布（漏报代价高于误报），但如实标"建议人工核签"，交 assistant 人工闸承接（§3.2 护栏）。
            rationale = f"{rationale}（建议人工核签：置信度 {verdict.confidence:.2f} < {self.confidence_floor:.2f}）"
        request_provenance = req.evidence.provenance if req.evidence is not None else DataProvenance()
        response = AssessResponse(
            hazard_type=HazardType(verdict.hazard_type),
            region_code=req.region_code,
            risk_level=RiskLevel(int(verdict.risk_level)),
            confidence=float(verdict.confidence),
            confidence_basis=f"llm_confidence+floor/boost;double_blind={blind_status}",
            rationale=rationale[:1000],
            evidence_refs=[str(item) for item in evidence][:32],
            assessed_at=now_iso(),
            assessed_by=self.agent_id,
            human_review_suggested=bool(verdict.confidence < self.confidence_floor),
            double_blind=blind_status,
            double_blind_mode=blind_mode,
            source="platform.builtin",
            data_provenance=DataProvenance(
                data_kind=request_provenance.data_kind,
                sources=list(request_provenance.sources)[:16],
                method="llm",
                method_version="assess.v1",
                is_mock=request_provenance.is_mock,
                disclaimer=request_provenance.disclaimer,
            ),
            assessment={
                "context_degraded": list(ctx.get("degraded") or []),
                **({"memory_refs": ctx["memory_refs"]} if ctx.get("memory_refs") else {}),
            },
        )
        return response.model_dump(mode="json")

    def _provenance(self) -> ModelInfo | None:
        getter = getattr(self.llm, "model_info_for_task", None)
        if getter is None:
            return None
        info = getter("assess")
        return ModelInfo(model=info.get("model"), prompt_version=info.get("prompt_version"))

    def _prompt_vars(
        self,
        *,
        region: str,
        hits: list[Any],
        ctx: dict[str, Any],
        divergence: tuple[AssessVerdict, AssessVerdict] | None = None,
        history: str = "",
    ) -> dict[str, str]:
        """把上下文压成 PromptRegistry `assess` 模板的填充变量（正文单一真源在注册表，§4.1.6）。"""
        context = "".join(f"{label} 佐证：{ctx[label]}\n" for label in ("retrieval", "cases", "graph", "memory") if ctx.get(label))
        arbitration = ""
        if divergence is not None:
            a, b = divergence
            arbitration = (
                f"两次独立研判分歧：{int(a.risk_level)}级({a.rationale}) vs {int(b.risk_level)}级({b.rationale})，请给出最终仲裁等级。\n"
            )
        # 外部文本（触发命中携带的站点串、检索/案例/图谱/记忆佐证、分歧 rationale）过提示注入围栏（§4.8.2）。
        return {
            "region": region,
            # 枚举清单进提示词：只说"取枚举之一"而不给清单，模型就交回"暴雨诱发山洪、泥石流"这类
            # 中文描述——schema 现在会拒它（以前不拒，于是坏口径静默进下游）。同 plan 那条的教训。
            "hazards": "、".join(str(item.value) for item in HazardType),
            "hits": fence_untrusted("触发命中", str(list(hits)[:8])),
            "context": fence_untrusted("外部佐证", context) if context else "",
            "arbitration": fence_untrusted("分歧", arbitration) if arbitration else "",
            "history": fence_untrusted("历史画像", history) if history else "",
        }

    @staticmethod
    def _seasonal_deviation(peak_raw: str, generated_at: str) -> str:
        """ "当前月份 vs 历史高发月"的确定性偏离提示（空串 = 无偏离或读不出）。

        为什么不让模型自己算：份数算术是确定性事实，模型算月份差会出错（且 rationale 里的
        数字必须可溯源）。历史高发月取自数据集聚合的 `history_peak_month`（形如 "8月"）；
        偏离 ≥2 个月时只如实说相差几个月，**不说"基线较低"**——模型会照这句话压等级。
        """
        digits = "".join(ch for ch in str(peak_raw or "") if ch.isdigit())
        if not digits:
            return ""
        try:
            peak_month = int(digits)
            current_month = int(generated_at[5:7])
        except (ValueError, IndexError):
            return ""
        if not 1 <= peak_month <= 12 or not 1 <= current_month <= 12:
            return ""
        # 环形距离：12 月与 1 月只差 1 个月
        distance = min(abs(current_month - peak_month), 12 - abs(current_month - peak_month))
        if distance < 2:
            return ""
        # 只说"偏离"这个可核查的事实，不断言"风险基线较低"——
        # 单个月份峰值不足以支撑"低风险季节"的结论，而模型会照着这句话压等级。
        return f"当前 {current_month} 月不在历史高发月（{peak_month} 月）附近（相差 {distance} 个月）"

    @staticmethod
    def _first_hazard(hits: list[Any]) -> str | None:
        for h in hits:
            if isinstance(h, dict) and h.get("hazard_type"):
                value = str(h["hazard_type"])
                try:
                    return HazardType(value).value
                except ValueError:
                    return value
        return None

    @staticmethod
    def _rule_id(hit: Any) -> str:
        return str(hit.get("rule_id", "R-UNKNOWN")) if isinstance(hit, dict) else "R-UNKNOWN"
