"""assess 内环测试（§3.2）：结构化定级 / 双盲一致上调 / 分歧仲裁 / 低置信护栏 / D10 溯源。

直接驱动 handle()（壳到响应的集成由 test_agentkit 覆盖），用假网关按脚本回放 chat_structured，
断言到"选了什么 task、调了几次、结论怎么合成"的要素级事实。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from aegis.agents.assess import AssessAgent, AssessVerdict
from aegis.agents.core.prompts import PromptRegistry
from aegis.config import Settings
from aegis.domain.enums import AgentType, HazardType
from aegis.domain.messages import make_request, now_iso
from aegis.services.llm.llm_gateway import LlmGateway, MalformedLlmOutputError
from aegis.services.memory.memory import InMemoryAgentMemory, MemoryService, new_memory_record_id

TRACE = "trc_" + "7" * 16
REQUEST_PAYLOAD = {
    "region_code": "540121",
    "window": "60m",
    "hits": [{"rule_id": "R-DEBRIS-RAIN-1", "hazard_type": "debris_flow", "region_code": "540121", "score": 0.9}],
}


class _StubCompletions:
    """最小可用客户端：按脚本回放正文，并把每次 create 的入参记下。"""

    def __init__(self, outputs: list[str]) -> None:
        self._outputs = list(outputs)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        content = self._outputs.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


def _stub_client(outputs: list[str]) -> tuple[Any, _StubCompletions]:
    completions = _StubCompletions(outputs)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


def _assess_vars() -> dict[str, str]:
    return {
        "region": "540121",
        "hits": "R-DEBRIS-RAIN-1",
        "hazards": "、".join(str(item.value) for item in HazardType),
        "context": "",
        "history": "",
        "arbitration": "",
    }


class FakeGateway:
    def __init__(self, *verdicts: Any) -> None:
        self._q = list(verdicts)
        self.calls: list[dict[str, Any]] = []

    async def chat_structured(
        self, messages, *, schema, task="default", agent_id=None, trace_id=None, prompt_key=None, prompt_vars=None, **kw
    ):
        self.calls.append({"task": task, "messages": messages, "prompt_key": prompt_key, "prompt_vars": prompt_vars})
        v = self._q.pop(0)
        if isinstance(v, Exception):
            raise v
        return v

    def model_info_for_task(self, task):
        return {
            "model": {"assess": "qwen-plus", "arbitration": "qwen-max"}.get(task, "qwen-plus"),
            "fallback_model": "",
            "task": task,
            "prompt_version": "1.2.0",
        }


def agent(*verdicts: Any, **kw: Any) -> tuple[AssessAgent, FakeGateway]:
    gw = FakeGateway(*verdicts)
    a = AssessAgent(
        transport=_NullTransport(), agent_type=AgentType.ASSESS, agent_id="assess.real01", capabilities=["risk_assess"], llm=gw, **kw
    )
    return a, gw


class _NullTransport:
    name = "null"

    async def publish(self, *a: object, **k: object) -> None: ...


class SlowGateway(FakeGateway):
    """给每次调用注入真实墙钟耗时：预算闸看的必须是实际花掉的时间，不是配置里的假设值。"""

    def __init__(self, *verdicts: Any, delays: list[float] | None = None) -> None:
        super().__init__(*verdicts)
        self._delays = list(delays or [])

    async def chat_structured(self, messages, **kw: Any) -> Any:
        delay = self._delays.pop(0) if self._delays else 0.0
        if delay:
            await asyncio.sleep(delay)
        return await super().chat_structured(messages, **kw)


def _request(deadline_ms: int = 5000, rule_level: int | None = None) -> Any:
    payload = dict(REQUEST_PAYLOAD)
    if rule_level is not None:
        # 规则轨的等级：§3.2 并行双盲的预触发信号（由链路在 dispatch 前算好交下来）
        payload["rule_level"] = rule_level
    return make_request(
        source="platform.gateway",
        target="assess.real01",
        action="assess.hazard",
        payload=payload,
        trace_id=TRACE,
        reply_to="reply.gw0000000a.inbox",
        deadline_ms=deadline_ms,
    )


def verdict(level: int, *, confidence: float = 0.8, rationale: str = "强降雨叠加泥位抬升") -> AssessVerdict:
    return AssessVerdict(
        risk_level=level, hazard_type="debris_flow", confidence=confidence, rationale=rationale, evidence_refs=["R-DEBRIS-RAIN-1"]
    )


class TestHistoryGrounding:
    """历史画像（外部数据集聚合）进证据包 → 提示词：先验只校准、季节偏离必须如实写明。

    数据集不能只"在库"：这一组钉住它真的走到了 LLM 输入侧，且确定性信号（季节偏离）
    由平台算，不让模型自己做月份算术（rationale 里的数字必须可溯源）。
    """

    def test_季节偏离按环形距离算(self) -> None:
        from aegis.agents.assess import AssessAgent

        assert "3 个月" in AssessAgent._seasonal_deviation("8月", "2026-11-21T08:00:00Z")
        assert AssessAgent._seasonal_deviation("8月", "2026-08-15T08:00:00Z") == "", "当季不提示偏离"
        # 环形距离：12 月与 1 月差 1 个月，不算偏离
        assert AssessAgent._seasonal_deviation("12月", "2026-01-15T08:00:00Z") == ""
        # 读不出高发月时静默（不臆造偏离）
        assert AssessAgent._seasonal_deviation("", "2026-11-21T08:00:00Z") == ""

    def test_历史观测压成提示词块且带季节提示(self) -> None:
        """_prompt_vars 收到 history 块后原样进模板变量（过注入围栏），空块不留痕。"""
        from aegis.agents.assess import AssessAgent

        agent = AssessAgent.__new__(AssessAgent)  # 只测纯函数，不建总线依赖
        vars_with = agent._prompt_vars(region="540121", hits=[], ctx={}, history="历史画像：history_peak_month=8月")
        assert "历史画像：history_peak_month=8月" in vars_with["history"]
        vars_without = agent._prompt_vars(region="540121", hits=[], ctx={})
        assert vars_without["history"] == "", "没有画像时提示词不该出现空标签"


class TestHistoryGroundingEndToEnd:
    """离线端到端：真 SiteProfile → AssessEvidenceBuilder 证据包 → AssessAgent 组装提示词。

    比"纯函数单测"更强的一层：历史画像如果在证据构建这一跳折掉（key 形状、quality、
    上限截断），LLM 永远拿不到——这条用例盯的就是那一跳。真实 LLM 的 rationale 引用
    （PG 形态实测："历史画像显示该区以泥石流为主导灾种（10年39次、峰值8月）"）由联测覆盖。
    """

    @pytest.mark.asyncio
    async def test_历史画像经证据包进入实际发送的提示词(self) -> None:
        from aegis.domain.site import SiteAttribute, SiteProfile
        from aegis.pipeline.assess_input import AssessEvidenceBuilder
        from aegis.storage.store import PlatformStore

        store = PlatformStore()
        store.site_profiles.upsert(
            SiteProfile(
                region_code="540121",
                name="540121 历史灾害画像（数据集聚合）",
                hazard_types=[HazardType.DEBRIS_FLOW],
                attributes=[
                    SiteAttribute(key="history_debris_flow_events_10y", value=39.0, unit="起", source="sciencedb-road-census"),
                    SiteAttribute(key="history_dominant_hazard", value="泥石流", source="sciencedb-road-census"),
                    SiteAttribute(key="history_peak_month", value="8月", source="sciencedb-road-census"),
                ],
            )
        )
        builder = AssessEvidenceBuilder(store, window_minutes=60, allow_research_profiles=True)
        evidence = await builder.build(region="540121", hits=[], readings=[], intake="telemetry")

        a, gw = agent(verdict(1))
        request = _request()
        request.payload["evidence"] = evidence.model_dump(mode="json")
        await a.handle(request)

        sent = gw.calls[0]["prompt_vars"]
        history = sent["history"]
        assert "history_debris_flow_events_10y=39.0" in history
        assert "history_dominant_hazard=泥石流" in history
        # 季节偏离由平台确定性算（当前月份来自证据 generated_at，不是模型推测）
        assert "季节提示" in history and "8 月" in history

    @pytest.mark.asyncio
    async def test_观测裁剪不影响历史画像块(self) -> None:
        """观测列表有 48 条上限、裁剪从尾部切——history_* 恰在尾部。历史块改读
        site_profile 之后，即使观测被裁光，先验也照样进提示词（不再静默消失）。"""
        from aegis.domain.site import SiteAttribute, SiteProfile
        from aegis.pipeline.assess_input import AssessEvidenceBuilder
        from aegis.storage.store import PlatformStore

        store = PlatformStore()
        store.site_profiles.upsert(
            SiteProfile(
                region_code="540121",
                name="540121 历史灾害画像（数据集聚合）",
                hazard_types=[HazardType.DEBRIS_FLOW],
                attributes=[
                    SiteAttribute(key="history_debris_flow_events_10y", value=39.0, unit="起", source="sciencedb-road-census"),
                    SiteAttribute(key="history_peak_month", value="8月", source="sciencedb-road-census"),
                ],
            )
        )
        builder = AssessEvidenceBuilder(store, window_minutes=60, allow_research_profiles=True)
        evidence = await builder.build(region="540121", hits=[], readings=[], intake="telemetry")
        # 模拟裁剪把 history_* 观测全部切掉：证据包里只剩 site_profile 兜底
        evidence = evidence.model_copy(
            update={"observations": [obs for obs in evidence.observations if not obs.factor.startswith("history_")]}
        )

        a, gw = agent(verdict(1))
        request = _request()
        request.payload["evidence"] = evidence.model_dump(mode="json")
        await a.handle(request)

        history = gw.calls[0]["prompt_vars"]["history"]
        assert "history_debris_flow_events_10y=39.0" in history, "观测被裁后历史画像块仍须进提示词"


class TestHazardEnum:
    """灾种这格以前是无约束 str：模型交回"暴雨诱发山洪、泥石流及滑坡"也算通过，静默进下游。

    收紧成 `HazardType` 枚举后，约束与提示词必须成对在位——只加 schema 不给清单，
    这条研判腿就结构上不可能成功（plan 白名单那次的真机教训：3 次 MalformedLlmOutputError）。
    """

    def test_中文灾种描述被schema拒收(self) -> None:
        with pytest.raises(ValidationError):
            AssessVerdict(risk_level=2, hazard_type="泥石流", confidence=0.7, rationale="强降雨叠加泥位抬升")

    def test_枚举里每个值都是合法产出(self) -> None:
        for item in HazardType:
            assert AssessVerdict(risk_level=3, hazard_type=item.value, confidence=0.5, rationale="r").hazard_type == item.value

    async def test_研判提示词逐字给全灾种清单(self) -> None:
        a, _ = agent(verdict(3))
        vars_ = a._prompt_vars(region="540121", hits=[], ctx={})
        messages, _ = PromptRegistry.builtin().build("assess", **vars_)
        sent = "\n".join(m["content"] for m in messages)
        for item in HazardType:
            assert item.value in sent, f"灾种 {item.value} 没进提示词：schema 会拒模型的一切合法候选答案"

    async def test_中文灾种走完整链路时被拒并触发一次修复重试(self) -> None:
        """经真网关（非 FakeGateway）：证明拒绝发生在 schema 层、且修复轮真的重发了一次。"""
        malformed = '{"risk_level": 2, "hazard_type": "泥石流", "confidence": 0.7, "rationale": "强降雨", "evidence_refs": []}'
        client, calls = _stub_client([malformed, malformed])
        g = LlmGateway(client=client, model="qwen-plus", settings=Settings(env="test"))
        with pytest.raises(MalformedLlmOutputError):
            await g.chat_structured([], schema=AssessVerdict, task="assess", prompt_key="assess", prompt_vars=_assess_vars())
        assert len(calls.calls) == 2, "一次修复重试：只重发一次，不无限重试"


class TestSingleAssessment:
    async def test_yellow_no_double_blind_and_carries_model_info(self) -> None:
        a, gw = agent(verdict(3))
        reply = await a.handle(_request())
        assert len(gw.calls) == 1, "非红橙级不应触发双盲（§8 成本对策）"
        # 正文改由 PromptRegistry 装配：智能体只交 prompt_key + 变量，不再内联提示词（单一真源）。
        assert gw.calls[0]["prompt_key"] == "assess"
        assert gw.calls[0]["messages"] == []
        assert gw.calls[0]["prompt_vars"]["region"] == "540121"
        assert "R-DEBRIS-RAIN-1" in gw.calls[0]["prompt_vars"]["hits"]
        assert reply.payload["risk_level"] == 3
        assert reply.payload["assessed_by"] == "assess.real01"
        assert reply.payload["evidence_refs"] == ["R-DEBRIS-RAIN-1"]
        assert reply.disagreement is None
        assert reply.model_info is not None and reply.model_info.model == "qwen-plus"
        assert reply.model_info.prompt_version == "1.2.0"

    async def test_low_confidence_flags_human_review(self) -> None:
        a, _ = agent(verdict(4, confidence=0.4))
        reply = await a.handle(_request())
        assert reply.payload["human_review_suggested"] is True
        assert "建议人工核签" in reply.payload["rationale"]

    async def test_missing_llm_raises_for_platform_degrade(self) -> None:
        a = AssessAgent(
            transport=_NullTransport(), agent_type=AgentType.ASSESS, agent_id="assess.nollm", capabilities=["risk_assess"], llm=None
        )
        with pytest.raises(RuntimeError):
            await a.handle(_request())


class TestDoubleBlind:
    async def test_agreement_boosts_confidence_and_no_disagreement(self) -> None:
        a, gw = agent(verdict(2, confidence=0.8), verdict(2, confidence=0.8))
        reply = await a.handle(_request())
        assert [c["task"] for c in gw.calls] == ["assess", "arbitration"]
        assert reply.disagreement is False
        assert round(reply.payload["confidence"], 3) == pytest.approx(0.9)

    async def test_divergence_triggers_arbitration(self) -> None:
        a, gw = agent(verdict(1, rationale="初判红"), verdict(3, rationale="次判黄"), verdict(2, rationale="仲裁橙"))
        reply = await a.handle(_request())
        assert [c["task"] for c in gw.calls] == ["assess", "arbitration", "arbitration"]
        assert reply.disagreement is True
        assert reply.payload["risk_level"] == 2
        assert reply.payload["rationale"] == "仲裁橙"
        # 仲裁轮把两份分歧交给注册表模板的 arbitration 变量（可解释、可审计）。
        assert "分歧" in gw.calls[2]["prompt_vars"]["arbitration"]

    async def test_double_blind_can_be_disabled(self) -> None:
        a, gw = agent(verdict(1), double_blind=False)
        reply = await a.handle(_request())
        assert len(gw.calls) == 1
        assert reply.disagreement is None
        assert reply.payload["risk_level"] == 1

    async def test_第二遍失败保留第一遍结论(self) -> None:
        """增强腿（§3.2 非关键路径）炸了不许打死主结论。

        改前的事实：第二遍 `chat_structured` 一抛就穿出 `handle()`，agentkit 回执 error，
        平台把**已经到手的**第一遍结论连同整段研判降级到规则轨——真机 503 风暴里就是这样，
        四条落库链路的 stages 全成 `mode=local`，协同成功率 0.0。
        """
        a, gw = agent(verdict(2, confidence=0.7, rationale="初判橙"), RuntimeError("transport: 503 Service is too busy"))
        reply = await a.handle(_request())
        assert len(gw.calls) == 2, "只发了两次：第二遍失败后不该再要仲裁"
        assert reply.payload["risk_level"] == 2, "第一遍的等级必须活下来"
        assert reply.payload["rationale"] == "初判橙"
        assert reply.payload["double_blind"] == "failed_second:RuntimeError"
        # 没做成比较就不能声称"一致"，也不能声称"分歧"：disagreement 只能留 None
        assert reply.disagreement is None
        assert reply.model_info is not None, "结论仍要带可复现凭证（D10）"

    async def test_仲裁腿失败保留第一遍结论(self) -> None:
        """分歧已经发生、仲裁调用才炸：同样收口在增强腿，取第一遍而不是丢整段。"""
        a, gw = agent(verdict(1, rationale="初判红"), verdict(3, rationale="次判黄"), ValueError("仲裁正文不合 schema"))
        reply = await a.handle(_request())
        assert len(gw.calls) == 3
        assert reply.payload["risk_level"] == 1
        assert reply.payload["double_blind"] == "failed_arbitration:ValueError"
        assert reply.disagreement is None, "仲裁没落地，就不能把没完成的分歧当成已判定"

    async def test_第一遍失败仍上抛交平台降级轨(self) -> None:
        """关键路径不收口：第一遍拿不到结论时维持原语义（内环异常上抛 → 规则降级轨接管）。"""
        a, gw = agent(RuntimeError("内环超时"), verdict(1))
        with pytest.raises(RuntimeError, match="内环超时"):
            await a.handle(_request())
        assert len(gw.calls) == 1


class TestContextInjection:
    async def test_corroborator_invoked_and_context_in_prompt(self) -> None:
        seen: dict[str, Any] = {}

        class FakeCtx:
            async def corroborate(self, *, region_code, hazard_hint, hits):
                seen["region"] = region_code
                seen["hazard_hint"] = hazard_hint
                return {"retrieval": ["历史同域泥石流案例 3 起"], "graph": ["降雨→泥位→物源链"]}

        a, gw = agent(verdict(3))
        a.context = FakeCtx()
        await a.handle(_request())
        assert seen["region"] == "540121"
        assert seen["hazard_hint"] == "debris_flow"
        context = gw.calls[0]["prompt_vars"]["context"]
        assert "retrieval 佐证" in context and "graph 佐证" in context
        assert "AEGIS_DATA" in context  # 外部佐证文本已进提示注入围栏（§4.8.2）


class TestDoubleBlindDeadline:
    """§3.2：双盲是增强腿非关键路径，deadline 紧则跳过并留痕，不冒超期风险。"""

    async def test_tight_deadline_skips_double_blind_and_traces(self) -> None:
        a, gw = agent(verdict(2))  # 只提供一份结论：若仍跑双盲会因缺第二次输出而炸
        reply = await a.handle(_request(deadline_ms=200))  # 200 < double_blind_min_deadline_ms(800)
        assert len(gw.calls) == 1, "预算紧时不跑第二评估"
        assert reply.payload["double_blind"] == "skipped_deadline"
        assert reply.payload["risk_level"] == 2  # 结论照发（漏报代价高于误报）

    async def test_generous_deadline_runs_double_blind_agreed(self) -> None:
        a, gw = agent(verdict(2, confidence=0.8), verdict(2, confidence=0.8))
        reply = await a.handle(_request(deadline_ms=3000))
        assert reply.payload["double_blind"] == "agreed"
        assert len(gw.calls) == 2

    async def test_non_severe_not_applicable(self) -> None:
        a, gw = agent(verdict(4))
        reply = await a.handle(_request(deadline_ms=3000))
        assert reply.payload["double_blind"] == "not_applicable"
        assert len(gw.calls) == 1


class TestAssessMemory:
    """§3.2 读同区域历史研判回注上下文 + §4.3 把本次结论写回共享命名空间；读写失败只降级。"""

    async def test_prior_assessment_recalled_and_new_verdict_written(self) -> None:
        svc = MemoryService(InMemoryAgentMemory())
        await svc.write_shared(
            kind="assessment",
            agent_id="assess.other",
            record_id=new_memory_record_id(),
            content="上一次 3 级 debris_flow 强降雨",
            region_code="540121",
            valid_at=now_iso(),
        )
        a, gw = agent(verdict(3), memory=svc)
        await a.handle(_request())
        context = gw.calls[0]["prompt_vars"]["context"]
        assert "memory 佐证" in context and "上一次 3 级" in context
        rows = await svc.read_shared(kind="assessment", region_code="540121")
        assert len(rows) == 2, "本次结论应写回，与历史同区研判并存"
        assert "3级/debris_flow" in rows[0].content  # 新在前

    async def test_verdict_recorded_even_without_history(self) -> None:
        svc = MemoryService(InMemoryAgentMemory())
        a, _ = agent(verdict(4), memory=svc)
        await a.handle(_request())
        rows = await svc.read_shared(kind="assessment")
        assert len(rows) == 1
        assert rows[0].agent_id == "assess.real01"

    async def test_memory_failure_degrades_without_breaking_assessment(self) -> None:
        class BrokenStore:
            async def write(self, record):
                raise RuntimeError("记忆存储不可用")

            async def search(self, **kw):
                raise RuntimeError("记忆存储不可用")

            async def delete(self, record_id):
                raise RuntimeError("记忆存储不可用")

        svc = MemoryService(BrokenStore())
        a, _ = agent(verdict(3), memory=svc)
        reply = await a.handle(_request())  # 读召回与写回都抛错，但研判照常产出
        assert reply.payload["risk_level"] == 3


class TestBlindBudget:
    """双盲是增强腿：慢模型下要按已观测的真实耗时收腿，而不是把事务拖到撞死在 deadline 上。

    真机实测：深言并发下单次调用 1.3–5.6s，串行 2–3 次把研判推到 19.5s，
    协同成功率因此掉到 0.81——收腿比"永远跑满三条腿"更对得起那个 ≤10s 的事务口径。
    """

    async def test_网关台账是方法也能算出历史p50(self) -> None:
        """真实网关的 usage_records 是方法；按属性迭代会让红/橙研判整段打回规则轨。"""
        a, _ = assess_agent(verdict(4), history_ms=[1000.0, 3000.0])
        assert a._recent_grade_p50_ms() == 2000.0

    async def test_慢首轮把预算吃紧时第二腿不跑(self) -> None:
        gw = SlowGateway(verdict(1), verdict(2), delays=[0.60])
        a = AssessAgent(
            transport=_NullTransport(),
            agent_type=AgentType.ASSESS,
            agent_id="assess.real01",
            capabilities=["risk_assess"],
            llm=gw,
        )  # type: ignore[arg-type]
        # deadline 高于 double_blind_min_deadline_ms(800)，跳过原因必须是"预算不足"而不是"deadline 太紧"
        reply = await a.handle(_request(deadline_ms=1000))
        assert len(gw.calls) == 1, "剩余 ~400ms 不够再跑一次 600ms 量级的调用"
        assert reply.payload["double_blind"] == "skipped_budget"
        assert reply.payload["risk_level"] == 1, "第一条结论照常交付，收的只是增强腿"

    async def test_快模型下双照常跑不被这条改动削弱(self) -> None:
        gw = SlowGateway(verdict(1), verdict(1), delays=[0.001, 0.001])
        a = AssessAgent(
            transport=_NullTransport(),
            agent_type=AgentType.ASSESS,
            agent_id="assess.real01",
            capabilities=["risk_assess"],
            llm=gw,
        )  # type: ignore[arg-type]
        reply = await a.handle(_request(deadline_ms=5000))
        assert len(gw.calls) == 2
        assert reply.payload["double_blind"] == "agreed"
        assert reply.payload["confidence"] > 0.8, "一致时置信度上调照常"

    async def test_分歧但没时间仲裁时取更保守的一档并留痕(self) -> None:
        gw = SlowGateway(verdict(1), verdict(3), delays=[0.05, 0.90])
        a = AssessAgent(
            transport=_NullTransport(),
            agent_type=AgentType.ASSESS,
            agent_id="assess.real01",
            capabilities=["risk_assess"],
            llm=gw,
        )  # type: ignore[arg-type]
        reply = await a.handle(_request(deadline_ms=2000))
        assert len(gw.calls) == 2, "第三腿（仲裁）被预算挡下"
        assert reply.payload["double_blind"] == "arbitrated_skipped_budget"
        assert reply.payload["risk_level"] == 1, "红色(1)与黄色(3)分歧时取更重的等级，不取较轻的那条"
        assert reply.payload.get("disagreement") is True or reply.disagreement is True


class TimingGateway(FakeGateway):
    """按脚本回放并记下每趟调用的起止墙钟：并行与否只能用时间窗判，调用顺序证明不了并发。

    `history_ms` 造的是网关调用台账：并行发车之前没有"上一趟实测"可用，判据只能来自这里。
    """

    def __init__(self, *verdicts: Any, delay: float = 0.05, history_ms: list[float] | None = None) -> None:
        super().__init__(*verdicts)
        self._delay = delay
        self.windows: list[tuple[float, float]] = []
        self._usage = [SimpleNamespace(task="assess", latency_ms=float(ms)) for ms in (history_ms or [])]

    def usage_records(self) -> list[Any]:
        """与 LlmGateway 同形：台账是方法，不是属性。"""
        return list(self._usage)

    async def chat_structured(self, messages, **kw: Any) -> Any:
        started = time.perf_counter()
        await asyncio.sleep(self._delay)
        result = await super().chat_structured(messages, **kw)
        self.windows.append((started, time.perf_counter()))
        return result


def assess_agent(*verdicts: Any, delay: float = 0.05, history_ms: list[float] | None = None) -> tuple[AssessAgent, TimingGateway]:
    gw = TimingGateway(*verdicts, delay=delay, history_ms=history_ms)
    a = AssessAgent(
        transport=_NullTransport(),
        agent_type=AgentType.ASSESS,
        agent_id="assess.real01",
        capabilities=["risk_assess"],
        llm=gw,
    )  # type: ignore[arg-type]
    return a, gw


class TestParallelDoubleBlind:
    """§3.2 的"并行第二评估"：两条腿必须真的同时在飞，而不是排队。

    判据刻意用时间窗的**相对关系**（第二腿在第一腿结束之前就已开始），不用绝对毫秒数——
    本机时钟粒度与并发负载都能把绝对值晃掉，晃不掉的是重叠。
    """

    async def test_规则轨预触发时两条腿同时发车(self) -> None:
        a, gw = assess_agent(verdict(2), verdict(2))
        reply = await a.handle(_request(deadline_ms=3000, rule_level=2))
        assert [c["task"] for c in gw.calls[:2]] == ["assess", "arbitration"]
        assert reply.payload["double_blind"] == "agreed" and reply.payload["double_blind_mode"] == "parallel"
        first, second = gw.windows[0], gw.windows[1]
        assert second[0] < first[1], f"两腿没重叠：第二腿 {second[0]:.4f} 才开始，第一腿 {first[1]:.4f} 就完了"
        assert reply.disagreement is False

    async def test_没有预触发时补跑第二腿并保持串行(self) -> None:
        """覆盖面不能因为并行口径而缩小：模型自己报红/橙时，第二腿照样要跑，只是排队跑。"""
        a, gw = assess_agent(verdict(2), verdict(2))
        reply = await a.handle(_request(deadline_ms=3000))
        assert len(gw.calls) == 2
        assert reply.payload["double_blind_mode"] == "serial"
        first, second = gw.windows[0], gw.windows[1]
        assert second[0] >= first[1], "串行这一程不该重叠：重叠了就说明预触发口径被绕过了"

    async def test_历史耗时说来不及就不并行预发(self) -> None:
        """并行必须在发车前就有数：台账里 assess 的 p50 已经吃掉预算的 1.5 倍，就不该乐观地发两腿。

        判据落在"这一程最终仍是串行跑完双盲"：预触发的乐观并行被预算闸挡下，但覆盖面不缩——
        模型自己报了橙，第二腿照样补跑，只是排队。
        """
        a, gw = assess_agent(verdict(2), verdict(2), history_ms=[2400.0, 2600.0])
        reply = await a.handle(_request(deadline_ms=3000, rule_level=2))
        assert len(gw.calls) == 2
        assert reply.payload["double_blind_mode"] == "serial", "预算不够时预触发必须让位给串行补跑"
        assert reply.payload["double_blind"] == "agreed"

    async def test_预触发落空时不预支第二腿的成本(self) -> None:
        """规则轨与模型都说黄：只发一趟。并行不是"永远发两趟"，§8 的成本对策仍然算数。"""
        a, gw = assess_agent(verdict(4))
        reply = await a.handle(_request(deadline_ms=3000, rule_level=4))
        assert len(gw.calls) == 1
        assert reply.payload["double_blind"] == "not_applicable"
        assert reply.payload["double_blind_mode"] == ""

    async def test_预触发也要过deadline闸(self) -> None:
        """预算紧就整对不开：并行省下的墙钟不能变成"明知来不及还发两趟"。"""
        a, gw = assess_agent(verdict(2))
        reply = await a.handle(_request(deadline_ms=200, rule_level=1))  # 200 < min_deadline(800)
        assert len(gw.calls) == 1, "deadline 紧张时并行预触发不能绕过跳过判据"
        assert reply.payload["double_blind"] == "skipped_deadline"

    async def test_并行时第二腿失败不废掉第一遍(self) -> None:
        """MB-7c 的形状在并行下同样成立：增强腿抛出的异常不许穿出 handle()。"""
        a, gw = assess_agent(verdict(1), RuntimeError("第二腿 503"))
        reply = await a.handle(_request(deadline_ms=3000, rule_level=1))
        assert len(gw.calls) == 2, "第二腿失败后不该再要仲裁"
        assert reply.payload["risk_level"] == 1, "第一遍结论必须活下来"
        assert reply.payload["double_blind"] == "failed_second:RuntimeError"
        assert reply.payload["double_blind_mode"] == "parallel"
        assert reply.disagreement is None, "第二腿没出结论，既不能说一致也不能说分歧"

    async def test_并行分歧仍走第三腿仲裁(self) -> None:
        a, gw = assess_agent(verdict(1), verdict(3), verdict(2))
        reply = await a.handle(_request(deadline_ms=3000, rule_level=1))
        assert [c["task"] for c in gw.calls] == ["assess", "arbitration", "arbitration"]
        assert reply.payload["double_blind"] == "arbitrated"
        assert reply.disagreement is True
        assert reply.payload["risk_level"] == 2, "仲裁那份才是最终结论"
        assert "分歧" in gw.calls[2]["prompt_vars"]["arbitration"], "仲裁轮要真的拿到两份分歧 rationale"
