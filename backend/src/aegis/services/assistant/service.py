"""对话编排：把一句话组织成一串可解释的帧。

这一层只做四件事：开会话、判意图、调执行器、把结果说成人话。它不实现任何动作，也不碰业务表
（演练/上报由动作自己调既有服务）。写动作的"待确认 → 执行"落 `control_actions`：
执行器负责状态迁移，这一层只负责把它翻译成帧与回执。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field, replace
from typing import Any

from aegis.config import Settings, get_settings
from aegis.domain.enums import HAZARD_CN
from aegis.domain.operator import Operator, OperatorRole, role_at_least
from aegis.integrations.rain_evidence import RainWindow
from aegis.observability.tracer import Tracer
from aegis.services.access import current_access, visible_action
from aegis.services.assistant import operational_verification as operational
from aegis.services.assistant import verification
from aegis.services.assistant.audit import AuditTrail
from aegis.services.assistant.base import Action, ActionContext, ActionError, ResolvedTargets
from aegis.services.assistant.dependencies import inspect_receipts, linked, resolve
from aegis.services.assistant.executor import Executor
from aegis.services.assistant.guard import WriteRateLimiter
from aegis.services.assistant.handoff import portable_read, read_plan
from aegis.services.assistant.intent import (
    Intent,
    IntentClassifier,
    bulk_scope_without_target,
    message_region,
    out_of_scope_action,
    region_reply,
    report_observation,
    resolve_followup,
)
from aegis.services.assistant.narrate import narrate_result
from aegis.services.assistant.registry import ActionRegistry
from aegis.services.assistant.review import DualReview, ReviewPolicy
from aegis.services.assistant.selector import Evidence, Focus, Selector, split_priority
from aegis.services.interpret.text_guard import invented_numbers
from aegis.services.llm.decision_budget import Denied
from aegis.services.llm.prompt_guard import fence_untrusted
from aegis.services.operator_auth import OperatorKeyError
from aegis.storage.store import AuditRecord, SupportsControlActions

_MAX_SESSIONS = 200
_MAX_TURNS = 20
_ANSWER_LIMIT = 4_000


def _proposal_summary(title: str, intent: Intent, body: str) -> str:
    """首行展示实际参数，避免把指令前缀和操作名称重复拼接。"""
    region = str(intent.args.get("region_code") or "")
    if intent.action == "report.submit":
        observation = report_observation(body, region)
        excerpt = observation if len(observation) <= 120 else observation[:119] + "…"
        return f"{title}：{region} · {excerpt}"
    if intent.action == "drill.start":
        scenario = "正常背景" if intent.args["scenario"] == "normal" else "雨强激增"
        scope = f"{region} · " if region else ""
        return f"{title}：{scope}{scenario} · {intent.args['ticks']} 轮"
    return f"{title}：{body[:120]}" if body and body != title else title


@dataclass(frozen=True, slots=True)
class AssistantEvent:
    """一帧 SSE 事件。`type` 是前端渲染的分支键，`data` 里只放可直接外显的事实。"""

    type: str
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, **self.data}


#: 中文灾种名 → 平台 hazard value：历史画像（数据集聚合）用中文记录主导灾种，
#: 而动作参数要平台口径。映射只覆盖平台枚举里存在的灾种，其余原样交给下游校验。
_HAZARD_CN_TO_VALUE: dict[str, str] = {
    **{label: code for code, label in HAZARD_CN.items()},
    "泥石流": "debris_flow",
    "滑坡": "landslide",
    "崩塌": "rockfall",
    "冰湖溃决": "lake_outburst",
    "雪崩": "avalanche",
    "地震": "quake_triggered",
}


@dataclass(slots=True)
class AssistantSession:
    session_id: str
    trace_id: str
    updated_at: float
    owner: tuple[str | None, str]
    history: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=_MAX_TURNS * 2))
    #: 最近一轮实际涉及的灾种（平台口径 hazard value）。多轮承接用：
    #: "那今年该重点防什么"里的"那"指的是上一轮的历史画像——不承接就会退化成
    #: 通用预案（hazard_type=unknown），值班员得自己重复一遍灾种。
    last_hazard: str = ""
    #: 该灾种来自哪个区域。承接必须区域一致：540121 的"以泥石流为主"不能变成
    #: 540221 那次省略式追问的灾种（跨区串味，复检实测过）。
    last_region: str = ""
    # 引用来源只用实际返回的记录标识，不从聊天正文截取，也不跨席位复用。
    last_action: str = ""
    refs: tuple[str, ...] = ()
    related: dict[str, tuple[str, ...]] = field(default_factory=dict)
    listing: dict[str, tuple[str, ...]] = field(default_factory=dict)
    proposal_id: str = ""
    query_filters: dict[str, Any] = field(default_factory=dict)
    pending_report: str = ""
    active: bool = False

    def clear_subject(self, *, keep_listing: bool = False) -> None:
        self.last_action = self.last_region = self.last_hazard = self.proposal_id = ""
        self.pending_report = ""
        self.query_filters.clear()
        self.refs = ()
        self.related = {}
        if not keep_listing:
            self.listing = {}

    def remember(self, intent: Intent, data: dict[str, Any]) -> None:
        self.last_action = intent.action or ""
        self.last_region = str(data.get("region_code") or intent.args.get("region_code") or "")
        self.query_filters = {
            key: value
            for key, value in intent.args.items()
            if key in {"limit", "released", "status", "risk_level", "source", "hazard_type", "since", "until"}
        }
        hinted = data.get("hazard_type") or (data.get("history") or {}).get("history_dominant_hazard")
        if self.last_action == "task.get" and data.get("task"):
            hinted = data["task"].get("hazard_type")
        if isinstance(hinted, str) and hinted and hinted != "unknown":
            hazard = _HAZARD_CN_TO_VALUE.get(hinted, hinted)
            self.last_hazard = hazard if hazard in HAZARD_CN and hazard != "unknown" else ""
        rows: list[dict[str, Any]] = []
        if self.last_action in {"warning.list", "warning.pending", "chain.list", "task.list"}:
            rows = [row if isinstance(row, dict) else {} for row in data.get("items") or []]
        elif self.last_action in {"warning.explain", "chain.explain"} and data.get("found"):
            rows = [data]
        elif self.last_action == "task.get" and data.get("task"):
            rows = [data["task"]]
            self.last_region = str(data["task"].get("region_code") or self.last_region)
        elif self.last_action == "action.status":
            self.proposal_id = str(intent.args.get("action_id") or "")
        if rows:
            # 每行分开保存关联编号，处置链带 warning_id 时其主键仍应是 trace_id。
            self.related = {
                "warning": tuple(str(row.get("warning_id") or "") for row in rows),
                "chain": tuple(str(row.get("trace_id") or row.get("event_id") or "") for row in rows),
                "task": tuple(str(row.get("task_unit_id") or "") for row in rows),
            }
            self.refs = self.related[self.last_action.partition(".")[0]]
            if self.last_action.endswith(".list") or self.last_action == "warning.pending":
                self.listing = {**self.related, "primary": self.refs}


class AssistantService:
    """语义交互服务本体：纯 asyncio，所有外部能力经注册表里的动作注入。"""

    def __init__(
        self,
        *,
        registry: ActionRegistry,
        llm: Any | None = None,
        settings: Settings | None = None,
        tracer: Tracer | None = None,
        control_actions: SupportsControlActions | None = None,
        control_actions_persistent: bool = False,
        operator_auth: Any | None = None,
        selector: Selector | None = None,
    ) -> None:
        self._registry = registry
        self._selector = selector
        self._llm = llm
        self._settings = settings or get_settings()
        self._classifier = IntentClassifier(registry, llm=llm, settings=self._settings)
        self._ttl = float(self._settings.assistant_session_ttl_seconds)
        self._repo = control_actions
        self._persistent = control_actions_persistent
        # 双人复核是配置档位：默认关。打开时执行器按 spec 决定提案要几票，
        # 确认路由按同一份 policy 校验投票资格——两份清单不各写一遍。
        self._review_policy = ReviewPolicy(enabled=self._settings.assistant_dual_review_enabled)
        self._dual_review = DualReview(control_actions, self._review_policy) if control_actions is not None else None
        # P4 二次认证（设计 §14.1.3）：与双人复核正交的另一道门——同一席位再出示一次令牌。
        # 默认关（`assistant_step_up_auth_enabled`），关着时 D5「指令即执行」逐字不变。
        self._step_up_enabled = bool(getattr(self._settings, "assistant_step_up_auth_enabled", False))
        self._operator_auth = operator_auth
        # 审计（第 8 步）与动作台账同一个 repo；confirm/撤销的审计行也从这条出口走
        self._audit = AuditTrail(control_actions)
        # 动作台账缺席时只有读动作能跑：写动作必须跨重启存活，内存 pending 做不到
        self._executor = Executor(
            repo=control_actions,
            confirm_ttl_seconds=int(self._settings.assistant_confirm_ttl_seconds),
            review_policy=self._review_policy,
        )
        # 单会话写动作频控（设计 §4.8）：读动作不占额度，写动作 10 次/分钟
        self._writes = WriteRateLimiter()
        self._tracer = tracer or Tracer()
        self._sessions: dict[str, AssistantSession] = {}
        # 顺序队列不设 maxlen：有界 deque 满员静默丢最左 sid，那个会话还活在 _sessions
        # 里却不在队列上——按队列淘汰会误杀较新的活跃会话（其 id 复用时 history 静默清零）。
        self._order: deque[str] = deque()
        self.rejections: deque[dict[str, Any]] = deque(maxlen=200)
        self._polish_cache: OrderedDict[str, str] = OrderedDict()
        self.replies = 0

    # ---------- 对外面 ----------

    @property
    def llm_available(self) -> bool:
        return self._classifier.llm_available

    def capabilities(self, role: Any | None = None) -> dict[str, Any]:
        actions = self._registry.capabilities(role)
        scope = current_access()
        if scope:
            actions = [row for row in actions if scope.allows(row["action"])]
        for row in actions:
            if self._registry.require(row["action"]).spec.writes:
                row["needs_confirm"] = True
        return {
            "llm_configured": self.llm_available,
            "actions": actions,
            "session_ttl_seconds": self._ttl,
            "confirm_ttl_seconds": int(self._settings.assistant_confirm_ttl_seconds),
            # 内存形态也能跑写动作，但重启即失：如实标注，前端据此提示"演示形态"
            "control_actions_persistent": self._persistent,
            # 配置面只报"开没开"，不报"谁能复核"：动作清单里每项自带 dual_review 标记，
            # 两处合起来才是完整事实，前端不需要再抄一份角色表。
            "dual_review_enabled": self._review_policy.enabled,
        }

    async def respond(
        self,
        text: str,
        *,
        session_id: str | None = None,
        operator: Operator | None = None,
        reporter: str | None = None,
        region_code: str | None = None,
        idempotency_key: str | None = None,
        identity_kind: str = "declared",
        progressive: bool = False,
        handoff: bool = False,
    ) -> AsyncGenerator[AssistantEvent, None]:
        started = time.perf_counter()
        body = str(text or "").strip()[:2_000]
        previous = self._sessions.get(session_id) if session_id else None
        access = current_access()
        owner = (operator.operator_id if operator else None, identity_kind + (":" + access.scope_id if access else ""))
        session = self._touch(session_id, owner)
        meta = AssistantEvent(
            "meta",
            {
                "session_id": session.session_id,
                "llm_configured": self.llm_available,
                "operator_id": None if operator is None else operator.operator_id,
                "actions": [name for name in self._registry.names if not access or access.allows(name)],
                "stream_version": 1,
                "context_reset": session_id is not None and session is not previous,
            },
        )
        if session.active:
            yield meta
            yield AssistantEvent("error", {"code": "E_ASSISTANT_BUSY", "message": "这个会话还有一条回复在处理，请稍后重试。"})
            yield self._done(session, started)
            return

        session.active = True
        try:
            yield meta
            goal = None
            operation = None
            primary, prioritize = split_priority(body) if not handoff else (body, False)
            if progressive and getattr(self._settings, "assistant_research_verification_enabled", False):
                goal = verification.parse_goal(primary, region_code)
            if progressive and not handoff and getattr(self._settings, "assistant_duty_verification_enabled", False):
                operation = operational.parse_request(primary, region_code, self._settings)
            if operation:
                session.clear_subject()
                response = self._verify_operation(session, operation, operator=operator, identity_kind=identity_kind)
            elif goal and (not handoff or (access and access.project_id and goal.handoff() == body)):
                session.clear_subject()
                response = self._verify_research(session, goal, operator=operator, identity_kind=identity_kind)
            elif handoff:
                plan = read_plan(self._classifier, body, bool(access and access.project_id)) if access else []
                if not plan or not access or not await access.valid():
                    yield AssistantEvent("error", {"code": "E_HANDOFF_INVALID", "message": "无法核实接续查询，请返回原工作区。"})
                    yield self._done(session, started)
                    return
                response = self._read_steps(
                    session, plan, operator=operator, identity_kind=identity_kind, region_code=None, progressive=progressive
                )
            else:
                response = self._respond_turn(
                    session,
                    body,
                    progressive=progressive,
                    operator=operator,
                    reporter=reporter,
                    region_code=region_code,
                    idempotency_key=idempotency_key,
                    identity_kind=identity_kind,
                )
            verified: list[dict] = []
            async with contextlib.aclosing(response) as events:
                async for event in events:
                    if prioritize and (operation or goal) and access:
                        if event.type == "result":
                            verified.append(event.data)
                        if event.type == "answer" and verified:
                            event = await self._priority(event, verified, body, identity_kind, idempotency_key, started)
                    yield event
        finally:
            session.active = False
            session.updated_at = time.monotonic()
        elapsed = (time.perf_counter() - started) * 1000.0
        self.replies += 1
        self._tracer.record("assistant_reply_ms", max(elapsed, 0.0), trace_id=session.trace_id)
        yield self._done(session, started)

    async def _priority(
        self, event: AssistantEvent, results: list[dict], question: str, identity: str, key: str | None, started: float
    ) -> AssistantEvent:
        access = current_access()
        if not access or not await access.valid():
            return AssistantEvent("error", {"code": "E_ACCESS_CHANGED", "message": "工作范围已变化，请重新查询。"})
        try:
            bound = Evidence.bind(results, event.data.get("verification", {}).get("state", ""))
            if not bound or not bound.options:
                return event
            remaining = 28 - (time.perf_counter() - started)
            if self._selector and remaining > 0:
                focus = await self._selector.choose(bound, access, identity, question, key, timeout=min(6, remaining))
            else:
                first = bound.options[0]
                focus = Focus(first, bound.project(first), "local")
            if not await access.valid():
                raise Denied("revoked")
        except Denied:
            return AssistantEvent("error", {"code": "E_ACCESS_CHANGED", "message": "授权或依据已变化，请重新查证。"})
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, StopIteration):
            return AssistantEvent(
                "answer", {**event.data, "completed_steps": 0, "text": event.data["text"] + "\n无法核实优先项，请查看原始回执。"}
            )
        return AssistantEvent("answer", {**event.data, "focus": focus.public(), "text": focus.text + "\n" + event.data["text"]})

    def _done(self, session: AssistantSession, started: float) -> AssistantEvent:
        return AssistantEvent(
            "done",
            {
                "session_id": session.session_id,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 3),
                "rejected_count": len(self.rejections),
            },
        )

    async def _respond_turn(
        self,
        session: AssistantSession,
        body: str,
        *,
        progressive: bool,
        operator: Operator | None,
        reporter: str | None,
        region_code: str | None,
        idempotency_key: str | None,
        identity_kind: str,
    ) -> AsyncGenerator[AssistantEvent, None]:
        if not body:
            yield AssistantEvent("error", {"message": "消息为空"})
            return

        # 越权闸：两种指令都不能进入意图解析——① 动作还没开放；② 动作已开放，但这句话要的是
        # 整体作用域的批量操作，而助手只做操作者本来能做的**单条**处置，不放大权限。
        violation = out_of_scope_action(body)
        if violation is not None:
            action_name, verb = violation
            unregistered = self._registry.get(action_name) is None
            bulk = bulk_scope_without_target(body)
            if unregistered or bulk:
                session.clear_subject()
                reason = (
                    f"指令要求「{verb}」，该动作当前未开放"
                    if unregistered
                    else f"指令要求「{verb}」作用于整体范围，超出单条处置能力；请点名具体编号"
                )
                code = "E_ACTION_NOT_OPEN" if unregistered else "E_ACTION_BULK_SCOPE"
                self._reject(session, action=action_name, reason=reason, detail={"code": code})
                # 聊天级拒绝也要落 audit_ops：内存 deque 重启即失，越权尝试不能只活在进程里。
                if self._audit.available:
                    await self._audit.write(
                        self._audit.rejected(
                            action_id=None,
                            action=self._registry.get(action_name) or action_name,
                            operator=operator,
                            error=ActionError(code, reason),
                            utterance=body,
                        )
                    )
                yield AssistantEvent(
                    "rejected",
                    {
                        "instruction": verb,
                        "action": action_name,
                        "reason": (
                            "该操作暂未开放，请从工具列表选择可用操作。" if unregistered else "暂不支持批量处置，请指定一条记录的编号。"
                        ),
                        "session_id": session.session_id,
                    },
                )
                yield AssistantEvent(
                    "answer",
                    {
                        "text": (
                            "该指令涉及的动作尚未开放，已留痕。"
                            if unregistered
                            else "该指令要整体批量操作，助手只能按编号逐条处置，已留痕。"
                        )
                    },
                )
                return

        steps = self._classifier.read_steps(body, region_code=region_code)
        if steps:
            session.clear_subject()
            async with contextlib.aclosing(
                self._read_steps(
                    session, steps, operator=operator, identity_kind=identity_kind, region_code=region_code, progressive=progressive
                )
            ) as events:
                async for event in events:
                    if event.type == "answer":
                        session.history.extend(
                            ({"role": "user", "text": body[:500]}, {"role": "assistant", "text": event.data["text"][:500]})
                        )
                    yield event
            return

        # 切换区划后，上一轮的编号不再适用，查询类型仍可用于“那 540221 呢”。
        reply_code = region_reply(body)
        region = message_region(body, region_code)
        changed_region = bool(region and region != session.last_region)
        effective_text, clarification = resolve_followup(
            body,
            refs=() if changed_region else session.refs,
            proposal_id="" if changed_region else session.proposal_id,
            previous_action=session.last_action,
            related={} if changed_region else session.related,
            listing={} if changed_region else session.listing,
        )
        if reply_code and session.last_action in {
            "history.query",
            "warning.list",
            "warning.pending",
            "task.list",
            "chain.list",
            "station.list",
        }:
            intent = Intent(
                action=session.last_action,
                args={**session.query_filters, "region_code": reply_code},
                note="沿用上一轮查询条件",
            )
        elif reply_code and session.pending_report:
            # 补齐区划只进入提案，不确认、不执行。让卡片和审计都看得见完整上报内容。
            body = f"{session.pending_report} {reply_code}"
            intent = await self._classifier.classify_async(body, region_code=reply_code, reporter=reporter)
        elif clarification:
            intent = Intent(action=None, note=clarification)
        else:
            intent = await self._classifier.classify_async(effective_text, region_code=region_code, reporter=reporter)
        # 承接在发 intent 帧**之前**：客户端看到的意图必须与真正执行的一致
        # （此前先发帧后承接，客户端看到 hazard_type=None、实际却用了上文灾种）。
        intent = self._carry_hazard(session, intent, region_code=region_code)
        if not clarification or changed_region:
            # 点进详情后仍能问“第二条”。仅保留来自同一份列表的只读追问，换区、写操作或换话题即清除。
            keep_listing = (
                not changed_region
                and intent.action in {"warning.explain", "chain.explain", "task.get"}
                and any(value and value in ids for value in intent.args.values() for ids in session.listing.values())
            )
            # 一个预警可覆盖多个区划，沿用筛选区划时仍须由实际记录核验。
            if intent.action == "warning.explain":
                region_code = region or (session.last_region if keep_listing else None)
            session.clear_subject(keep_listing=keep_listing)
        selected = self._registry.get(intent.action) if intent.action else None
        yield AssistantEvent("intent", {**intent.as_dict(), "requires_confirmation": bool(selected and selected.spec.writes)})
        answer_parts: list[str] = []
        async for event in self._run_intent(
            session,
            intent,
            body=body,
            operator=operator,
            reporter=reporter,
            region_code=region_code,
            idempotency_key=idempotency_key,
            identity_kind=identity_kind,
        ):
            if event.type == "answer":
                answer_parts.append(str(event.data.get("text", "")))
            yield event

        session.history.extend(
            (
                {"role": "user", "text": body[:500]},
                {"role": "assistant", "text": " ".join(answer_parts)[:500]},
            )
        )

    async def _verify_operation(
        self, session: AssistantSession, request: operational.Request, *, operator: Operator | None, identity_kind: str
    ) -> AsyncGenerator[AssistantEvent, None]:
        """Read only server-bound candidates. Intermediate results stay private until revalidated."""
        access = current_access()
        plan = operational.OperationalPlan(request, access.scope_id if access else "")
        turn = secrets.token_hex(8)
        denied = verification.stop("denied", "请先切换到有权限的值班身份，再重新查证。", "denied")

        def audit(choice: verification.Decision) -> None:
            verification.record(choice, mode="duty", turn=turn, step=plan.step, attempts=plan.attempts, started=plan.started)

        def finish(choice: verification.Decision) -> AssistantEvent:
            audit(choice)
            return AssistantEvent(
                "answer",
                {
                    "text": choice.text,
                    "verification": choice.public(),
                    "requested_steps": 1,
                    "completed_steps": int(choice.state == "verified"),
                },
            )

        async def allowed() -> bool:
            return bool(
                access and not access.project_id and access is current_access() and access.allows(request.action) and await access.valid()
            )

        if request.clarify:
            yield finish(verification.stop("scope", request.clarify, "clarify"))
            return
        if not await allowed():
            yield finish(denied)
            return
        assert access
        while True:
            step = plan.take(access.scope_id)
            intent = Intent(action=step.action, args=step.args)
            clause = "核查未结任务" if step.action == "warning.explain" and plan.step > 1 else "只读查证来源"
            remaining = 28 - (time.monotonic() - plan.started)
            try:
                async with (
                    asyncio.timeout(remaining),
                    contextlib.aclosing(
                        self._read_steps(
                            session,
                            [(clause, intent)],
                            operator=operator,
                            identity_kind=identity_kind,
                            region_code=None,
                            progressive=False,
                            verification_plan=plan,
                        )
                    ) as stream,
                ):
                    frames = [f async for f in stream]
            except TimeoutError:
                yield finish(verification.stop("timeout", "本轮查证已超时，未核实的项目保持未知。"))
                return
            if not await allowed():
                yield finish(denied)
                return
            result = next((f.data for f in frames if f.type == "result"), None)
            if result is None:
                if any(f.data.get("read_error") == "timeout" for f in frames):
                    yield finish(verification.stop("timeout", "读取超时或连接异常，已重试一次，结果未知。"))
                elif any(f.data.get("code") == "E_RAIN_MISMATCH" for f in frames):
                    yield finish(verification.stop("mismatch", "降水记录、格点或处理版本未通过核验。"))
                else:
                    yield finish(verification.stop("unavailable", "台账读取失败，暂时无法给出查证结论。"))
                return
            choice = plan.resolve(access.scope_id, result)
            result.pop("rain_refs", None)
            if choice.state == "reading":
                audit(choice)
                if choice.choice == "rain_chain":
                    yield AssistantEvent(
                        "result", {**result, "brief": choice.text, "step_status": "completed", "step_index": 1, "step_count": 3}
                    )
                    if not await allowed():
                        yield finish(denied)
                        return
                    yield AssistantEvent("status", {"text": "已定位原始降水记录，正在核对感知智能体回执。"})
                    continue
                yield AssistantEvent(
                    "status", {"text": "已锁定事件，正在核对处置链。" if choice.choice == "chain" else "正在核对同一预警下的未结任务。"}
                )
                continue
            if choice.state == "verified" or choice.reason in {"gap", "missing", "no_replay"}:
                position = 2 if choice.reason == "rain_chain" else 1
                count = position + int(bool(choice.receipts))
                marker = {
                    "step_index": position,
                    "step_count": count,
                    "step_status": "completed" if choice.state == "verified" else "incomplete",
                }
                if position > 1:
                    marker["depends_on"] = position - 1
                yield AssistantEvent("intent", {**intent.as_dict(), **marker, "requires_confirmation": False})
                if not await allowed():
                    yield finish(denied)
                    return
                yield AssistantEvent("result", {**result, **marker, "brief": choice.text, "verification": choice.public()})
                if choice.receipts:
                    if not await allowed():
                        yield finish(denied)
                        return
                    yield AssistantEvent(
                        "result",
                        {
                            "action": "evidence.inspect",
                            "receipts": list(choice.receipts),
                            "summary": f"已核对 {len(choice.receipts)} 个原批次。",
                            "step_index": count,
                            "step_count": count,
                            "depends_on": position,
                            "step_status": "completed",
                        },
                    )
            yield finish(choice if await allowed() else denied)
            return

    async def _verify_research(
        self, session: AssistantSession, goal: verification.Goal, *, operator: Operator | None, identity_kind: str
    ) -> AsyncGenerator[AssistantEvent, None]:
        """Server-enabled, progressive, read-only. Each adaptive read uses the fixed executor."""
        access = current_access()
        turn = secrets.token_hex(8)
        plan = verification.Verification(goal, access.scope_id if access else "")
        denied = verification.stop("denied", "请先选择有权限的科研项目，再重新查证。", "denied")

        def audit(decision: verification.Decision) -> None:
            verification.record(decision, mode="verification", turn=turn, step=plan.step, attempts=plan.attempts, started=plan.started)

        def answer(decision: verification.Decision) -> AssistantEvent:
            audit(decision)
            text = decision.text
            if goal.supplement and decision.reason in {"single", "empty", "evidence_gap"}:
                text += " 先补齐同一范围的报告与历史输入回执。拟用版本待核实，本次未发起研究。"
            if decision.state == "denied":
                text = "1. 未完成 · " + text
            return AssistantEvent(
                "answer",
                {
                    "text": text,
                    "verification": decision.public(),
                    "requested_steps": 1,
                    "completed_steps": int(decision.state == "verified"),
                },
            )

        async def allowed() -> bool:
            return bool(access and access is current_access() and access.allows("research.query") and await access.valid())

        if goal.clarify:
            yield answer(verification.stop("scope", goal.clarify, "clarify"))
            return
        if not await allowed():
            if access and not access.project_id and (question := goal.handoff()) and await access.valid():
                yield AssistantEvent(
                    "intent",
                    {
                        **Intent(action="research.query").as_dict(),
                        "requires_confirmation": False,
                        "step_status": "incomplete",
                        "step_index": 1,
                        "step_count": 1,
                        "handoff": {"scope": "project", "question": question, "steps": 1},
                    },
                )
            yield answer(denied)
            return
        assert access is not None
        while True:
            args = plan.next_args(access.scope_id)
            intent = Intent(action="research.query", args=args)
            async with contextlib.aclosing(
                self._read_steps(
                    session,
                    [("只读科研查证", intent)],
                    operator=operator,
                    identity_kind=identity_kind,
                    region_code=None,
                    progressive=False,
                    verification_plan=plan,
                )
            ) as stream:
                frames = [frame async for frame in stream]
            if not await allowed():
                yield answer(denied)
                return
            result = next((f.data for f in frames if f.type == "result"), None)
            if not result:
                timed_out = any(f.data.get("read_error") == "timeout" for f in frames)
                if timed_out:
                    yield answer(verification.stop("timeout", "读取超时或连接异常，已重试一次，未能核实差异。"))
                else:
                    yield answer(verification.stop("unavailable", "当前无法安全读取所选研究，未能核实差异。"))
                return
            decision = plan.resolve(access.scope_id, result)
            if decision.reason in {"invalid", "unavailable"}:
                yield answer(decision)
                return
            if decision.state == "reading":
                audit(decision)
                row = result["research_runs"][0]
                yield AssistantEvent(
                    "status", {"step_index": 1, "text": f"已定位{row['region']}两项{row['hazard_label']}研究，正在核对原始输入和报告。"}
                )
                continue
            # The list and its pinned comparison form one visible card. Number the
            # separate receipt projection only after we know that it is needed.
            marker = {
                "step_index": 1,
                "step_count": 1 + int(bool(decision.receipts)),
                "step_status": "completed" if decision.state == "verified" else "incomplete",
            }
            yield AssistantEvent("intent", {**intent.as_dict(), **marker, "requires_confirmation": False})
            if not await allowed():
                yield answer(denied)
                return
            if comparison := result.get("comparison"):
                for run in comparison.get("runs", ()):
                    run.pop("sources", None)
            yield AssistantEvent("result", {**result, **marker, "verification": decision.public()})
            if decision.receipts:
                if not await allowed():
                    yield answer(denied)
                    return
                yield AssistantEvent(
                    "result",
                    {
                        "action": "evidence.inspect",
                        "receipts": list(decision.receipts),
                        "summary": f"已定位 {len(decision.receipts)} 份历史输入回执。",
                        "step_index": 2,
                        "step_count": 2,
                        "depends_on": 1,
                        "step_status": "completed",
                    },
                )
            yield answer(decision if await allowed() else denied)
            return

    async def _read_steps(
        self,
        session: AssistantSession,
        steps: list[tuple[str, Intent]],
        *,
        operator: Operator | None,
        identity_kind: str,
        region_code: str | None,
        progressive: bool,
        verification_plan: verification.Verification | operational.OperationalPlan | None = None,
    ) -> AsyncGenerator[AssistantEvent, None]:
        """Bounded fan-out, one parent per dependent step. No write or model fallback."""
        total = len(steps)
        tasks: list[asyncio.Task[tuple[int, list[AssistantEvent], str, bool]]] = []
        summaries = [""] * total
        completed = 0

        async def read(index: int, clause: str, intent: Intent) -> tuple[int, list[AssistantEvent], str, bool]:
            def blocked(reason: str) -> tuple[int, list[AssistantEvent], str, bool]:
                stopped = Intent(action=None, note=reason)
                return index, [AssistantEvent("intent", {**stopped.as_dict(), "requires_confirmation": False})], reason, False

            dependency = intent.dependency
            position = intent.warning_position
            parent: dict = {}
            if position is not None or dependency:
                _, previous, _, ok = await tasks[index - 2]
                parent = next((e.data for e in previous if e.type == "result"), {}) if ok else {}
                if not parent:
                    return blocked("上一步未完成，已停止本项，未改查其他记录。")
                access = current_access()
                if access and (not access.allows(parent["action"]) or not await access.valid()):
                    return blocked("访问资格已变化，请重新选择身份。")
            if dependency:
                try:
                    if dependency.kind == "receipts":
                        receipts, note = inspect_receipts(parent, dependency.operation)
                        # A local projection, not another tool invocation or external request.
                        projected = Intent(action="evidence.inspect", decided_by="rule", note="核对上一步的原始处理回执。")
                        return (
                            index,
                            [
                                AssistantEvent("intent", {**projected.as_dict(), "requires_confirmation": False}),
                                AssistantEvent("result", {"action": projected.action, "receipts": receipts, "summary": note}),
                            ],
                            note,
                            True,
                        )
                    name, args = resolve(dependency, parent)
                    intent = Intent(action=name, args=args)
                except ValueError as exc:
                    return blocked(str(exc))
                except (KeyError, IndexError, TypeError, AttributeError):
                    return blocked("上一步的回执结构不完整，无法继续关联。")
            if position is not None:
                items = parent.get("items") or []
                if (
                    parent.get("action") in ("warning.list", "warning.pending")
                    and (position or len(items) == 1)
                    and (position or 1) <= len(items)
                ):
                    row = items[(position or 1) - 1]
                    if isinstance(row, dict) and row.get("warning_id"):
                        intent = Intent(action="warning.explain", args={"warning_id": row["warning_id"]})
                if intent.action is None:
                    intent = Intent(action=None, note="上一项无法唯一确定这条预警，请核对序号或提供预警编号。")
            action = self._registry.get(intent.action) if intent.action else None
            if action and (action.spec.writes or action.spec.needs_confirm):
                intent = Intent(action=None, note="组合查询仅支持读取。")
            start = AssistantEvent("intent", {**intent.as_dict(), "requires_confirmation": False})
            for attempt in range(2):
                access = current_access()
                if verification_plan:
                    if (
                        not access
                        or access.scope_id != verification_plan.scope_id
                        or not access.allows(intent.action or "")
                        or not await access.valid()
                    ):
                        return blocked("访问资格已变化，请重新选择身份。")
                    if verification_plan.attempts >= 6:
                        return blocked("查证已达到读取上限。")
                    verification_plan.attempts += 1
                if attempt and access and not await access.valid():
                    return index, [], "访问资格已变化，请重新选择身份。", False
                scope = AssistantSession(session.session_id, session.trace_id, session.updated_at, session.owner)
                frames = [start]
                summary = ""
                success = False
                try:
                    async with (
                        asyncio.timeout(6 if verification_plan else 8),
                        contextlib.aclosing(
                            self._run_intent(
                                scope,
                                intent,
                                body=clause,
                                operator=operator,
                                reporter=None,
                                region_code=region_code,
                                idempotency_key=None,
                                identity_kind=identity_kind,
                                parallel_read=True,
                                verify_research=isinstance(verification_plan, verification.Verification),
                                rain_window=verification_plan.request.window
                                if isinstance(verification_plan, operational.OperationalPlan) and intent.action == "station.list"
                                else None,
                                rain_usage=isinstance(verification_plan, operational.OperationalPlan) and verification_plan.request.usage,
                            )
                        ) as stream,
                    ):
                        async for event in stream:
                            if event.type == "answer":
                                summary = str(event.data["text"])
                            elif event.type == "error":
                                if access and event.data.get("code") == "E_ACTION_NOT_ALLOWED" and not access.allows(intent.action or ""):
                                    next_read = portable_read(steps, index - 1)
                                    if next_read:
                                        question, size = next_read
                                        target = "duty" if access.project_id else "project"
                                        start.data["handoff"] = {"scope": target, "question": question, "steps": size}
                                        if target == "project" and size == 1:
                                            start.data["project_question"] = question
                                frames.append(AssistantEvent("status", {"text": event.data["message"], "code": event.data["code"]}))
                            else:
                                if event.type == "result":
                                    data = event.data
                                    if intent.evidence_requested:
                                        event = AssistantEvent("result", {**data, "evidence_requested": True})
                                    success = (
                                        (intent.action not in {"warning.explain", "chain.explain"} or data.get("found") is not False)
                                        and (data.get("lineage") or {}).get("state") != "unavailable"
                                        and (intent.action != "task.get" or bool(data.get("task")))
                                        and (data.get("comparison") or {}).get("state") != "incomplete"
                                        and (data.get("duty_check") or {}).get("state") not in ("partial", "unavailable")
                                    )
                                    if success and dependency and not linked(dependency, parent, data):
                                        return blocked("读取结果与上一步的标识不一致，已停止关联。")
                                frames.append(event)
                    if intent.evidence_requested and success and any(f.type == "result" and f.data.get("items") for f in frames):
                        summary += " 每条记录可点「数据溯源」核对依据。"
                    return index, frames, summary, success
                except (TimeoutError, ConnectionError):
                    if not attempt:
                        continue
                    break
                except Exception:
                    return index, [start], "查询失败，请单独重试此项。", False
            if verification_plan:
                start.data["read_error"] = "timeout"
            return index, [start], "读取超时或连接异常，已重试一次。", False

        try:
            for i, (clause, intent) in enumerate(steps, 1):
                tasks.append(asyncio.create_task(read(i, clause, intent)))
            if progressive:
                yield AssistantEvent("status", {"text": f"正在核对 {total} 项查询", "step_count": total})
            for future in asyncio.as_completed(tasks) if progressive else tasks:
                index, frames, summary, success = await future
                marker = {"step_index": index, "step_count": total, "step_status": "completed" if success else "incomplete"}
                if steps[index - 1][1].warning_position is not None or steps[index - 1][1].dependency:
                    marker["depends_on"] = index - 1
                for frame in frames:
                    yield AssistantEvent(frame.type, {**frame.data, **marker})
                completed += int(success)
                if not success:
                    summary = f"未完成 · {summary or '没有收到查询结果，请重试。'}"
                budget = _ANSWER_LIMIT // total - 6
                summaries[index - 1] = f"{index}. " + (summary[: budget - 1] + "…" if len(summary) > budget else summary)
            yield AssistantEvent("answer", {"text": "\n".join(summaries), "requested_steps": total, "completed_steps": completed})
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def confirm(
        self,
        *,
        action_id: str,
        actor: str | None = None,
        operator: Operator | None = None,
        operator_key: str | None = None,
    ) -> dict[str, Any]:
        """确认执行：台账里 `proposed → executing → executed/failed`，并发下只能成功一次。

        双人复核打开时多一条支路：第一票只记票、不执行；第二票把状态迁到 `executing`
        后才走同一份执行器。两条支路共用下面这唯一的 `resume`，不复制执行逻辑。

        P4 二次认证（设计 §14.1.3）：高危动作（`spec.dual_review=True` 那 10 个）在
        `step_up_auth_enabled` 打开时要**本人再出示一次令牌**。它与双人复核正交——
        复核是"两个不同席位各投一票"（横向），二次认证是"本人再亮一次钥匙"（纵向）。
        校验**先于复核票**：认证没过就落票，同一个人第二次带对令牌来时会被判"已经投过"，
        第二票更是会把状态直接迁到 `executing` 再卡住——失败不消耗复核票的前提是票还没落。
        """
        if self._repo is None:
            return {"status": "rejected", "reason": "当前形态没有动作台账（control_actions），写动作不可用", "action_id": action_id}
        record = await self._repo.get_action(action_id)
        if record is None or not visible_action(record):
            self._reject(None, action=action_id, reason="动作不存在或已过期")
            return {"status": "rejected", "reason": "动作不存在或已过期", "action_id": action_id}
        action = self._registry.get(str(record["action"]))
        if action is None:
            return {"status": "rejected", "reason": f"动作 {record['action']} 不在注册表内", "action_id": action_id}
        ctx = ActionContext(
            session_id="",
            utterance=str(record.get("utterance") or ""),
            operator=operator,
            space_id=record.get("space_id"),
            approved=True,
            input_version=str((record.get("impact_scope") or {}).get("input_version") or ""),
        )
        # 二次认证先于记票：认证失败时不落票、不迁状态，否则同一个人再也点不动第二次。
        step_up = await self._step_up(action, operator, operator_key, record)
        if step_up is not None:
            return step_up
        preconfirmed = await self._vote_if_required(action_id, action, record, operator)
        if isinstance(preconfirmed, dict):
            return preconfirmed
        try:
            outcome = await self._executor.resume(action, ctx, action_id, preconfirmed=preconfirmed)
        except ActionError as exc:
            self._reject(None, action=action.spec.name, reason=exc.message, detail={"code": exc.code})
            # 只有"没抢到迁移"（或明确过期）才需要读回当前态分辨 expired/rejected。
            # 参数不合法、角色不够、目标不存在都是执行前就被拒：动作仍是 proposed，
            # 报成 expired 会让值班员以为"窗口过了"，其实换个人/修好参数还能再来。
            status = await self._conflict_status(action_id) if exc.code in {"E_ACTION_CONFLICT", "E_ACTION_EXPIRED"} else "rejected"
            return {"status": status, "action_id": action_id, "action": action.spec.name, "reason": exc.message, "result": None}
        data = {} if outcome.result is None else dict(outcome.result.data)
        access = current_access()
        return {
            "status": "executed",
            "action_id": action_id,
            "action": action.spec.name,
            "actor": access.operator_id if access else actor,
            "result": data,
        }

    async def _step_up(
        self,
        action: Action,
        operator: Operator | None,
        operator_key: str | None,
        record: dict[str, Any],
    ) -> dict[str, Any] | None:
        """高危动作的二次认证。返回 `None` 表示通过（可以执行），返回 dict 表示就地回执。

        只在"开关打开 + 该动作是高危"时才拦：默认关时 D5「指令即执行」逐字不变。
        回执与审计都带真实 `action_id`：认证失败是"这条动作没通过认证"，不是一条无主事件。
        """
        if self._operator_auth is None or not self._step_up_enabled:
            return None
        if not action.spec.dual_review:
            return None
        action_id = str(record.get("action_id") or "")
        if operator is None:
            return {
                "status": "rejected",
                "action_id": action_id,
                "action": action.spec.name,
                "reason": "高危动作需要二次认证：先选席位再带上 X-Aegis-Operator-Key",
                "result": None,
            }
        try:
            await self._operator_auth.step_up(raw_key=operator_key, operator_id=operator.operator_id)
        except OperatorKeyError as exc:
            # 认证失败也留一行审计（"想做但没通过"也要有账，与 §4.9 的三段结局一致）。
            if self._audit.available:
                await self._audit.write(
                    self._audit.rejected(
                        action_id=action_id,
                        action=action,
                        operator=operator,
                        error=exc,
                        utterance=str(record.get("utterance") or ""),
                        space_id=record.get("space_id"),
                        resolved_args=dict(record.get("resolved_args") or {}),
                    )
                )
            return {
                "status": "rejected",
                "action_id": action_id,
                "action": action.spec.name,
                "reason": exc.message,
                "result": None,
            }
        return None

    async def _vote_if_required(
        self,
        action_id: str,
        action: Action,
        record: dict[str, Any],
        operator: Operator | None,
    ) -> bool | dict[str, Any]:
        """复核支路。返回 `bool` 表示走执行器（是否第二票已预迁移），返回 dict 表示就地回执。

        资格/重复票的失败刻意往上抛 `ActionError`：那不是"确认没成功"的业务回执，
        而是 401/403/409 的 HTTP 事实，由 API 层的 `_http_error` 统一翻译。
        """
        required = int(record.get("review_required") or 0)
        if required < 2 or str(record.get("status")) != "proposed":
            return False
        if self._dual_review is None or not self._dual_review.enabled:
            # 台账是跨重启的：动作创建时开着双人复核，重启后配置关了，不能悄悄降成单票。
            return {
                "status": "rejected",
                "action_id": action_id,
                "action": action.spec.name,
                "reason": "该提案要求双人复核，但当前实例未开启该配置项；不降级成单票执行",
                "result": None,
            }
        try:
            outcome = await self._dual_review.vote(action_id, operator, action.spec)
        except ActionError as exc:
            # 复核资格被拒（duty 点复核 / 同人二票）是 §9 的"越权"一行：intent 已随提案在库
            if self._audit.available:
                await self._audit.write(
                    self._audit.rejected(
                        action_id=action_id,
                        action=action,
                        operator=operator,
                        error=exc,
                        utterance=str(record.get("utterance") or ""),
                        space_id=record.get("space_id"),
                        resolved_args=dict(record.get("resolved_args") or {}),
                    )
                )
            self._reject(None, action=action.spec.name, reason=exc.message, detail={"code": exc.code})
            raise
        if outcome.ready:
            return True
        reviews = list(outcome.record.get("reviewers") or [])
        return {
            "status": "awaiting_review",
            "action_id": action_id,
            "action": action.spec.name,
            "review_required": required,
            "reviews": reviews,
            "reason": (
                f"已收 {len(reviews)}/{required} 票，还需另一名"
                f"{self._review_policy.minimum_role(action.spec).value} 及以上席位复核（不能是同一人）"
            ),
            "result": None,
        }

    async def _conflict_status(self, action_id: str) -> str:
        """确认失败时读回当前态：已过期与已处置是两句不同的话。"""
        if self._repo is None:
            return "rejected"
        current = await self._repo.get_action(action_id)
        if current is None:
            return "rejected"
        status = str(current["status"])
        # 仍是 proposed 却没抢到原子 UPDATE：只可能是 expires_at 已过（那条 UPDATE 带了这个条件）
        return "expired" if status in {"expired", "proposed"} else "rejected"

    async def create_action(
        self,
        action_name: str,
        params: dict[str, Any],
        *,
        operator: Operator | None,
        space_id: str | None = None,
        idempotency_key: str | None = None,
        utterance: str = "",
    ) -> dict[str, Any]:
        """不经对话直接创建动作（供 UI 按钮与多步执行）。读动作会直接执行，写动作落 `proposed`。"""
        action = self._registry.require(action_name)
        # 写频控与对话路径同一口径（此前直建路径绕过 `_writes`，UI 按钮可以无限建提案）：
        # 匿名写动作不占频控（执行器处会以 E_OPERATOR_REQUIRED 拒绝），与对话路径一致。
        if action.spec.writes and operator is not None and not self._writes.allow(operator.operator_id):
            return {"status": "rate_limited", "action_id": None, "action": action_name, "result": {}}
        ctx = ActionContext(
            session_id="",
            utterance=utterance,
            operator=operator,
            space_id=space_id,
            idempotency_key=idempotency_key,
        )
        outcome = await self._executor.run(action, params, ctx)
        if outcome.status == "needs_confirm":
            return {
                "status": "proposed",
                "action_id": outcome.action_id,
                "action": action_name,
                "expires_in_seconds": outcome.expires_in_seconds,
                "replayed": outcome.replayed,
                "preview": None if outcome.preview is None else outcome.preview.as_dict(),
                "review_required": outcome.review_required,
                "reviews": list(outcome.reviews),
            }
        data = {} if outcome.result is None else dict(outcome.result.data)
        return {
            "status": outcome.status,
            "action_id": outcome.action_id,
            "action": action_name,
            "replayed": outcome.replayed,
            "result": data,
        }

    async def action_status(self, action_id: str) -> dict[str, Any] | None:
        if self._repo is None:
            return None
        record = await self._repo.get_action(action_id)
        return record if visible_action(record) else None

    async def maintenance(self) -> dict[str, int]:
        """周期收尾动作台账：`proposed` 过期置 `expired`，卡死的 `executing` 置 `failed`。

        与启动时 `container._recover_control_actions` 同一套判据。只在那时收一次不够：
        长跑进程里卡住的 `executing` 与过期的提案谁也等不到下一次重启，
        确认时只能得到一句"已被处置"，而台账上它永远是执行中。
        """
        if self._repo is None:
            return {"expired": 0, "failed": 0}
        return {
            "expired": await self._repo.expire_actions(),
            "failed": await self._repo.recover_stuck_actions(),
        }

    async def revoke_action(self, *, action_id: str, operator: Operator | None = None) -> dict[str, Any]:
        """60 秒撤销窗口：先认人、再认动作，最后才动台账。

        撤销不是"删掉一条提案"：已执行的动作已经在业务侧落了副作用，必须调
        `action.revoke()` 做补偿（发布 → 标记 revoked；改级 → 改回原等级）。
        责任落在发起人身上：本人只能撤自己的，值班长及以上可以替别人收尾。
        """
        if self._repo is None:
            raise ActionError("E_ACTION_UNAVAILABLE", "当前形态没有动作台账（control_actions），撤销不可用")
        if operator is None:
            raise ActionError("E_OPERATOR_REQUIRED", "撤销动作需要有效席位（X-Aegis-Operator）")
        record = await self._repo.get_action(action_id)
        if record is None or not visible_action(record):
            raise ActionError("E_ACTION_NOT_FOUND", f"动作不存在：{action_id}")
        access = current_access()
        if access and (access.operator_id != operator.operator_id or not await access.valid()):
            raise ActionError("E_ACTION_NOT_ALLOWED", "当前授权已变化，请重新核对身份。")
        action = self._registry.get(str(record["action"]))
        if action is None:
            raise ActionError("E_ACTION_NOT_FOUND", f"动作 {record['action']} 不在注册表内")
        if not action.spec.reversible:
            raise ActionError(
                "E_ACTION_NOT_REVERSIBLE",
                f"「{action.spec.title}」不可撤销：只有声明可逆的动作提供撤销",
            )
        if operator.operator_id != str(record["operator_id"]) and not role_at_least(operator.role, OperatorRole.LEAD):
            raise ActionError(
                "E_ACTION_NOT_ALLOWED",
                f"撤销别人的动作需要 {OperatorRole.LEAD.value} 及以上角色；本人只能撤销自己发起的动作",
            )
        status = str(record.get("status") or "")
        if status not in {"proposed", "executed"}:
            raise ActionError("E_ACTION_CONFLICT", f"动作当前是 {status}，不能撤销")
        revoked = await self._repo.revoke_action(action_id)
        if revoked is None:
            raise ActionError("E_ACTION_CONFLICT", "超出撤销窗口（执行后 60 秒内），或动作已被处置；请走正式撤回流程")

        compensation: dict[str, Any] | None = None
        compensation_error: str | None = None
        if status == "executed":
            # 提案还没执行：撤掉它只是撤掉一次授权，业务侧什么都没发生，不需要补偿
            try:
                outcome = await action.revoke(
                    record,
                    ActionContext(
                        session_id="",
                        operator=operator,
                        utterance=str(record.get("utterance") or ""),
                        space_id=record.get("space_id"),
                    ),
                )
                compensation = {"summary": outcome.summary, **outcome.data}
            except ActionError as exc:
                compensation_error = f"{exc.code}: {exc.message}"
            except Exception as exc:
                compensation_error = f"{type(exc).__name__}: {exc}"

        after: dict[str, Any] = {"revoked": True}
        if compensation is not None:
            after["compensation"] = compensation
        if compensation_error is not None:
            after["compensation_error"] = compensation_error
        if self._audit.available:
            await self._audit.write(
                self._audit.result(
                    action_id=action_id,
                    action=action,
                    params=dict(record.get("resolved_args") or {}),
                    targets=ResolvedTargets(),
                    ctx=ActionContext(
                        session_id="", operator=operator, utterance=str(record.get("utterance") or ""), space_id=record.get("space_id")
                    ),
                    after=after,
                )
            )
        result: dict[str, Any] = {"status": "revoked", "action_id": action_id, "action": action.spec.name, "was": status}
        if compensation_error is not None:
            result["compensation_error"] = compensation_error
        elif compensation is not None:
            result["compensation"] = compensation
        return result

    async def cancel_proposal(self, *, action_id: str, operator: Operator | None, identity_kind: str = "declared") -> dict[str, str]:
        """提案阶段取消授权，状态与审计同事务提交。"""
        if self._repo is None:
            raise ActionError("E_ACTION_UNAVAILABLE", "当前形态没有动作台账")
        if operator is None:
            raise ActionError("E_OPERATOR_REQUIRED", "取消提案需要有效席位")
        record = await self._repo.get_action(action_id)
        if record is None or not visible_action(record):
            raise ActionError("E_ACTION_NOT_FOUND", "提案不存在")
        access = current_access()
        if access and (access.operator_id != operator.operator_id or not await access.valid()):
            raise ActionError("E_ACTION_NOT_ALLOWED", "当前授权已变化，请重新核对身份。")
        if operator.operator_id != record["operator_id"] and not role_at_least(operator.role, OperatorRole.LEAD):
            raise ActionError("E_ACTION_NOT_ALLOWED", "取消其他席位的提案需要值班长权限")
        if record["status"] != "revoked":
            audit = AuditRecord(
                phase="result",
                action_id=action_id,
                operator_id=operator.operator_id,
                role=operator.role.value,
                action=record["action"],
                space_id=record.get("space_id"),
                resolved_args={**(record.get("resolved_args") or {}), **({"_access": access.binding()} if access else {})},
                after={"cancelled": True, "was": "proposed"},
                identity_kind=identity_kind,
            )
            if await self._repo.cancel_proposal(action_id, audit=audit) is None:
                current = await self._repo.get_action(action_id)
                if current is None or current["status"] != "revoked":
                    raise ActionError("E_ACTION_CONFLICT", "提案已过期或已进入处置，无法取消")
        return {"action_id": action_id, "status": "revoked"}

    # ---------- 编排 ----------

    @staticmethod
    def _carry_hazard(session: AssistantSession, intent: Intent, *, region_code: str | None) -> Intent:
        """省略灾种的 plan.ask 承接上文灾种（只补省略值；区域不一致不承接）。

        Intent 是冻结的（意图不可变）：派生新意图，不改原对象。
        跨区不承接：540121 的"以泥石流为主"不能替 540221 的追问作答。
        """
        if intent.action != "plan.ask" or intent.guidance or intent.args.get("hazard_type") or not session.last_hazard:
            return intent
        region = intent.args.get("region_code") or region_code
        if region and region != session.last_region:
            return intent
        args = {**intent.args, "hazard_type": session.last_hazard}
        if session.last_region:
            args["region_code"] = session.last_region
        return replace(
            intent,
            args=args,
            note=(f"{intent.note}；" if intent.note else "") + f"承接上文灾种 {session.last_hazard}",
        )

    async def _run_intent(
        self,
        session: AssistantSession,
        intent: Intent,
        *,
        body: str,
        operator: Operator | None,
        reporter: str | None,
        region_code: str | None,
        idempotency_key: str | None,
        identity_kind: str,
        parallel_read: bool = False,
        verify_research: bool = False,
        rain_window: RainWindow | None = None,
        rain_usage: bool = False,
    ) -> AsyncGenerator[AssistantEvent, None]:
        if intent.rejected:
            self._reject(session, action=intent.rejected, reason="建议的动作不在注册表内")
            if self._audit.available:
                reason = f"LLM 建议的动作 {intent.rejected} 不在注册表内，已拒绝"
                await self._audit.write(
                    self._audit.rejected(
                        action_id=None,
                        action=intent.rejected,
                        operator=operator,
                        error=ActionError("E_ACTION_NOT_OPEN", reason),
                        utterance=body[:500],
                    )
                )
        if intent.action is None:
            yield AssistantEvent("answer", {"text": self._capability_hint(intent.note)})
            return
        if intent.guidance:
            yield AssistantEvent("answer", {"text": intent.guidance})
            return
        if intent.action == "report.submit" and not intent.args.get("region_code"):
            session.pending_report = body
            yield AssistantEvent("answer", {"text": "上报需要区划码。请直接回复 6 位区划码，补全后将生成提案供你核对。"})
            return
        action = self._registry.require(intent.action)
        # 承接已在 respond 里做完（发 intent 帧之前）——这里只取一个 str 局部量：
        # `intent` 可能被 replace 过，其 `action` 的类型收窄在重新赋值后失效。
        action_name = action.spec.name
        # 强身份闸（设计 §14.1.1）：强认证开启后，写动作必须带有效令牌（identity_kind='key'），
        # 仅声明身份在此拒绝、不进频控也不落提案；读动作不会走到这里。
        if action.spec.writes and self._strong_identity_required(identity_kind):
            reason = "已开启强认证。请先验证当前席位的个人令牌，再提交操作。"
            self._reject(session, action=action_name, reason=reason, detail={"code": "E_OPERATOR_KEY_REQUIRED"})
            if self._audit.available:
                await self._audit.write(
                    self._audit.rejected(
                        action_id=None,
                        action=action,
                        operator=operator,
                        error=ActionError("E_OPERATOR_KEY_REQUIRED", reason),
                        utterance=body[:500],
                    )
                )
            yield AssistantEvent("error", {"code": "E_OPERATOR_KEY_REQUIRED", "message": reason})
            yield AssistantEvent("answer", {"text": reason})
            return
        # 写动作频控（按操作者）：提示等待而不是静默排队，读动作不占额度。
        # 匿名写动作不占频控（它会在执行器处被 E_OPERATOR_REQUIRED 拒绝）。
        # 拒绝也要落 audit_ops——频控是"这次不执行"的决定，必须可查。
        if action.spec.writes and operator is not None and not self._writes.allow(operator.operator_id):
            reason = "当前席位一分钟内已提交 10 次操作，请稍后再试。查询仍可使用。"
            self._reject(session, action=action_name, reason=reason, detail={"code": "E_ACTION_RATE_LIMITED"})
            if self._audit.available:
                await self._audit.write(
                    self._audit.rejected(
                        action_id=None,
                        action=action,
                        operator=operator,
                        error=ActionError("E_ACTION_RATE_LIMITED", reason),
                        utterance=body[:500],
                    )
                )
            yield AssistantEvent("error", {"code": "E_ACTION_RATE_LIMITED", "message": reason})
            yield AssistantEvent("answer", {"text": reason})
            return
        ctx = ActionContext(
            session_id=session.session_id,
            utterance=body[:500],
            operator=operator,
            approved=False,
            idempotency_key=idempotency_key,
            verify_research=verify_research,
            rain_window=rain_window,
            rain_usage=rain_usage,
        )
        read_started = time.monotonic()
        verb = "准备" if action.spec.writes else "正在处理"
        yield AssistantEvent("status", {"text": f"{verb}「{action.spec.title}」"})
        try:
            outcome = await self._executor.run(action, dict(intent.args), ctx, via_chat=True)
        except ActionError as exc:
            if parallel_read and exc.code == "E_ACTION_EXECUTION_FAILED" and isinstance(exc.__cause__, (ConnectionError, TimeoutError)):
                raise exc.__cause__ from None
            self._reject(session, action=action_name, reason=exc.message, detail={"code": exc.code})
            yield AssistantEvent("error", {"code": exc.code, "message": exc.message})
            yield AssistantEvent("answer", {"text": exc.message})
            return

        if outcome.status == "needs_confirm":
            session.proposal_id = outcome.action_id or ""
            session.last_region = str(intent.args.get("region_code") or region_code or "")
            preview = {} if outcome.preview is None else outcome.preview.as_dict()
            yield AssistantEvent(
                "proposal",
                {
                    "action_id": outcome.action_id,
                    "action": action_name,
                    "summary": _proposal_summary(action.spec.title, intent, body),
                    "args": dict(intent.args),
                    "status": "proposed",
                    "expires_in_seconds": outcome.expires_in_seconds,
                    "replayed": outcome.replayed,
                    "preview": preview,
                    "review_required": outcome.review_required,
                    "reviews": list(outcome.reviews),
                    "session_id": session.session_id,
                },
            )
            review_note = "需两名不同人员复核。" if outcome.review_required >= 2 else ""
            seconds = outcome.expires_in_seconds
            expires = f"{seconds // 60} 分钟" if seconds % 60 == 0 else f"{seconds} 秒"
            yield AssistantEvent(
                "answer",
                {"text": f"「{action.spec.title}」尚未执行。{review_note}请在 {expires}内核对并确认。"},
            )
            return

        result = outcome.result
        data = {} if result is None else dict(result.data)
        if action_name == "warning.explain" and region_code and region_code in (data.get("region_codes") or []):
            data["region_code"] = region_code
        session.remember(intent, data)
        if not data.get("region_codes"):
            session.last_region = session.last_region or region_code or ""
        # 业务台账里的 action 是对象，SSE 的 action 永远是动作名。
        frame_data = data
        if action_name == "action.status" and isinstance(data.get("action"), dict):
            # 对话只展示进度，不回显其他消息的原话、幂等键或设备控制参数。
            fields = ("action_id", "action", "status", "updated_at", "created_at", "expires_at", "review_required")
            frame_data = {"record": {key: data["action"][key] for key in fields if key in data["action"]}}
        if action_name == "research.query" and not verify_research and isinstance(data.get("comparison"), dict):
            verification.observe(data["comparison"], session.trace_id, read_started)
        yield AssistantEvent("result", {**frame_data, "action": action_name})
        text = "" if result is None else result.summary
        if not text:
            text = narrate_result(action_name, data)
        # 简短的数量、状态、无命中结论和预案原文直接返回，避免等模型再说一遍。
        if (
            not parallel_read
            and action_name in {"warning.explain", "chain.explain"}
            and data.get("found")
            and "evidence" not in data
            and "lineage" not in data
            and "duty_check" not in data
        ):
            text = await self._polish(text, session)
        if action_name == "action.status" and "record" in frame_data:
            record = frame_data["record"]
            op = self._registry.get(str(record.get("action", "")))
            states = {
                "proposed": "待确认",
                "executing": "执行中",
                "executed": "已执行",
                "failed": "执行失败",
                "expired": "已过期",
                "revoked": "已撤销",
            }
            status = states.get(record.get("status"), "状态待核实")
            text = f"「{op.spec.title if op else '操作'}」{status}。动作编号 {record.get('action_id', '')}"
        yield AssistantEvent("answer", {"text": text[:_ANSWER_LIMIT]})

    def _strong_identity_required(self, identity_kind: str) -> bool:
        """强认证开启后，写动作必须 identity_kind='key'；口径与 API 层 `_require_strong_identity` 一致。"""
        return bool(self._settings.operator_key_auth_enabled) and identity_kind != "key"

    def _capability_hint(self, note: str) -> str:
        if note not in {"", "未能识别意图", "帮助"}:
            return note
        examples = [
            f"「{action.spec.example}」"
            for key in ("warning.list", "agent.list", "history.query")
            if (action := self._registry.get(key)) is not None and action.spec.example
        ]
        if not examples:
            return "暂时没理解这条消息，请从工具列表选择一项操作。"
        lead = "你好，我可以查询预警、解读处置记录和查找预案。" if note == "帮助" else "可以做的事包括查询和解读平台记录。"
        return lead + "试试发送" + "、".join(examples) + "。"

    # ---------- 措辞层（LLM 只改措辞，不新增数字） ----------

    #: 润色缓存上限：同一份事实（值班员反复看同一条预警）不该重复等 1.2s 的装饰性重写。
    #: 只缓存**已通过数字闸**的结果（同一个 facts 键 → 同一批数字，闸的结论不会变）；
    #: 界面上的"为什么"类问答天然高频重复，这是纯收益。有界，防无界增长。
    _POLISH_CACHE_SIZE = 256

    async def _polish(self, facts: str, session: AssistantSession | None) -> str:
        if not self.llm_available or not facts:
            return facts[:_ANSWER_LIMIT]
        llm = self._llm
        if llm is None:
            return facts[:_ANSWER_LIMIT]
        # 键用**完整 facts 的摘要**：前缀键会让"只有尾部不同"的两份事实共用缓存
        # （第二份直接拿到第一份尾部才有的数字）。命中路径仍要过数字闸——
        # 护栏不能在缓存旁路上失效。
        cache_key = hashlib.sha256(facts.encode("utf-8")).hexdigest()
        cached = self._polish_cache.get(cache_key)
        if cached is not None:
            self._polish_cache.move_to_end(cache_key)
            if invented_numbers(cached, facts):
                # 摘要相同而闸不过，只可能是缓存被污染：弃用并让本次走模型
                self._polish_cache.pop(cache_key, None)
            else:
                return cached
        # 润色是可有可无的一层：慢模型不许把 answer 帧（已拿到的事实）扣在手里。
        # 超时就直出，reason 里留一行降级，排查时能分清"模型慢"与"模型编数"。
        timeout = float(self._settings.assistant_polish_timeout_seconds)
        try:
            polished = await asyncio.wait_for(
                llm.chat(
                    [
                        {
                            "role": "system",
                            "content": "用简洁中文分行复述事实。保留所有编号、数字、时间、等级和状态，不得添加结论。",
                        },
                        {"role": "user", "content": fence_untrusted("平台查询结果", facts[:2_000])},
                    ],
                    temperature=0.2,
                ),
                timeout=timeout,
            )
        except TimeoutError:
            self._reject(session, action="llm.polish", reason=f"措辞润色超时（>{timeout:.1f}s），按事实直出")
            return facts[:_ANSWER_LIMIT]
        except Exception as exc:
            self._reject(session, action="llm.polish", reason=f"措辞润色降级 {type(exc).__name__}")
            return facts[:_ANSWER_LIMIT]
        if not isinstance(polished, str) or not polished.strip():
            return facts[:_ANSWER_LIMIT]
        invented = invented_numbers(polished, facts)
        if invented:
            self._reject(session, action="llm.polish", reason="润色引入新数字，整段弃用", detail={"invented": sorted(invented)[:8]})
            return facts[:_ANSWER_LIMIT]
        protected = (
            "演练",
            "来源待核实",
            "历史回放",
            "现场记录",
            "降级",
            "失败",
            "已撤销",
            "尚未发布",
            "建议人工核签",
            "待生成",
            "模拟",
            "ms",
        )
        if (
            invented_numbers(facts, polished)
            or len(polished) > _ANSWER_LIMIT
            or any(facts.count(token) != polished.count(token) for token in protected)
        ):
            return facts[:_ANSWER_LIMIT]
        text = polished.strip()
        # 只缓存过了数字闸的文本（闸已按同一 facts 判过，复用时结论不变）
        self._polish_cache[cache_key] = text
        while len(self._polish_cache) > self._POLISH_CACHE_SIZE:
            self._polish_cache.popitem(last=False)
        return text

    # ---------- 会话与留痕 ----------

    def _touch(self, session_id: str | None, owner: tuple[str | None, str]) -> AssistantSession:
        now = time.monotonic()
        self._evict_expired(now)
        if session_id and (existing := self._sessions.get(session_id)):
            if existing.owner == owner:
                existing.updated_at = now
                return existing
            session_id = None
        sid = session_id or f"as_{secrets.token_hex(6)}"
        session = AssistantSession(session_id=sid, trace_id=f"trc_{secrets.token_hex(8)}", updated_at=now, owner=owner)
        self._sessions[sid] = session
        self._order.append(sid)
        while len(self._sessions) > _MAX_SESSIONS:
            # 淘汰判据 = updated_at 最旧（与 TTL 同源）：此前按 _order 创建序 FIFO，
            # "最早创建"可能正是聊得最久的活跃会话（history 静默清零失忆）。
            candidates = [key for key, row in self._sessions.items() if not row.active and key != sid]
            if not candidates:
                # 过载时本轮仍可结束，但不给未登记的会话冒充可延续的上下文。
                self._sessions.pop(sid)
                self._order.remove(sid)
                break
            oldest = min(candidates, key=lambda key: self._sessions[key].updated_at)
            self._sessions.pop(oldest, None)
            with contextlib.suppress(ValueError):
                self._order.remove(oldest)
        return session

    def _evict_expired(self, now: float) -> None:
        stale = [sid for sid, session in self._sessions.items() if not session.active and now - session.updated_at > self._ttl]
        for sid in stale:
            self._sessions.pop(sid, None)
        if stale:
            # TTL 淘汰要同步清队列：否则 _order 只增不减（长跑进程的台账面），
            # 后续按队列淘汰会先撞上一串死 id。
            self._order = deque(sid for sid in self._order if sid in self._sessions)

    def _reject(self, session: AssistantSession | None, *, action: str, reason: str, detail: dict[str, Any] | None = None) -> None:
        row: dict[str, Any] = {"action": action, "reason": reason, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if detail:
            row["detail"] = detail
        self.rejections.append(row)
        if session is not None:
            session.history.append({"role": "system", "text": f"rejected {action}: {reason}"[:500]})
