"""统一执行器：一次动作请求只走这一条路。

为什么要有它：旧实现把"解析参数、查依赖、判权限、执行、拒绝留痕"散在 `respond()` 的四五个
分支里，新增一个动作要在四处加 if。现在每一步只有一种失败语义、一个错误码（见 `_ERROR_STATUS`），
动作自己只管 `execute()`。

写动作的**确认闸与落库经 `repo`（control_actions）**：执行器负责判断"这个动作现在能不能直接跑"
（`needs_confirm`），有台账时提案/确认/审计都在这条路径上；台账缺席则写动作明确拒绝，
不退回"重启就丢"的内存 pending。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from aegis.domain.messages import parse_iso, utc_now
from aegis.services.access import current_access, scoped_key, visible_action
from aegis.services.assistant.audit import AuditTrail
from aegis.services.assistant.base import (
    Action,
    ActionContext,
    ActionError,
    ActionResult,
    ImpactPreview,
    ResolvedTargets,
)
from aegis.services.assistant.guard import MAX_TARGETS, FailureBreaker
from aegis.services.assistant.review import ReviewPolicy
from aegis.storage.store import SupportsControlActions

#: 错误码 → HTTP 状态。只在这里映射一次，路由层不再各自 if/elif。
ERROR_STATUS: dict[str, int] = {
    "E_ACTION_NOT_FOUND": 404,
    "E_ACTION_NOT_ALLOWED": 403,
    "E_ACTION_PARAM_INVALID": 422,
    "E_ACTION_CONFLICT": 409,
    "E_ACTION_EXPIRED": 410,
    "E_ACTION_REVIEW_FORBIDDEN": 403,
    "E_ACTION_DUPLICATE_REVIEW": 409,
    "E_ACTION_RATE_LIMITED": 429,
    "E_ACTION_TOO_MANY_TARGETS": 422,
    "E_TARGET_NOT_FOUND": 404,
    "E_TARGET_AMBIGUOUS": 409,
    "E_OPERATOR_REQUIRED": 401,
    "E_OPERATOR_INVALID": 403,
    "E_ACTION_EXECUTION_FAILED": 502,
    "E_ACTION_NOT_REVERSIBLE": 409,
    "E_DRILL_UNAVAILABLE": 503,
    "E_ALERTS_UNAVAILABLE": 503,
    "E_ACTION_UNAVAILABLE": 503,
    "E_RULE_LEDGER_UNAVAILABLE": 503,
    "E_DEVICE_UNAVAILABLE": 503,
}


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """一次执行的结果。`status` 只有两种：待确认与已执行，是编排层唯一要分叉的地方。"""

    action: str
    status: str
    targets: ResolvedTargets
    preview: ImpactPreview | None = None
    result: ActionResult | None = None
    latency_ms: float = 0.0
    #: 待确认时后端给出的动作号与有效期；已执行时为空。
    action_id: str | None = None
    expires_in_seconds: int = 0
    #: 幂等键命中：返回的是首次那条记录，副作用没有重复发生。
    replayed: bool = False
    #: 高安全档位下这条提案要几票（0 = 本人一次确认）；前端据此显示复核进度。
    review_required: int = 0
    reviews: tuple[dict[str, Any], ...] = ()


log = logging.getLogger("aegis.services.assistant.executor")


async def _version(arguments: dict) -> str:
    from aegis.agents.hazards.study_kind import classify_study
    from aegis.services.runs.evidence import input_version

    version = await asyncio.to_thread(input_version, classify_study(arguments.get("user_request", "")))
    if not version:
        raise ActionError("E_ACTION_UNAVAILABLE", "尚无可核对的科研输入版本，请先核查资料回执。")
    return version


async def _bound_scope(preview: dict[str, Any], name: str, arguments: dict) -> dict[str, Any]:
    access = current_access()
    if not access:
        return preview
    bound = {**preview, "access": access.binding()}
    if name == "research.start":
        bound["input_version"] = await _version(arguments)
    if not await access.valid():
        raise ActionError("E_ACTION_NOT_ALLOWED", "当前人员或项目权限已变更。")
    return bound


class Executor:
    """八步管线里与"业务无关"的那几步。

    `repo` 是动作台账（`control_actions`）。它缺席时**只有读动作能跑**：写动作必须跨重启存活，
    内存 pending 做不到这一点，所以宁可明确拒绝，也不退回"重启就丢"的老路。
    """

    def __init__(
        self,
        *,
        repo: SupportsControlActions | None = None,
        confirm_ttl_seconds: int = 300,
        review_policy: ReviewPolicy | None = None,
        breaker: FailureBreaker | None = None,
    ) -> None:
        self._repo = repo
        # 下限压到 1 秒：生产默认 300，测试要能在秒级验证"过期确认不生效"
        self._ttl = max(1, int(confirm_ttl_seconds))
        self._reviews = review_policy or ReviewPolicy(enabled=False)
        # 连续失败熔断：按"操作者+动作"记，成功一次即清零（设计 §4.8）
        self._breaker = breaker or FailureBreaker()
        # 审计（第 8 步）：与动作台账同一个 repo——audit_ops 与 control_actions 同库同事务才有意义
        self._audit = AuditTrail(repo)

    async def run(
        self,
        action: Action,
        raw: dict[str, Any],
        ctx: ActionContext,
        *,
        via_chat: bool = False,
    ) -> ExecutionOutcome:
        started = time.perf_counter()
        try:
            # 席位和角色先于业务查询。无权执行时也不应泄露对象是否存在。
            self._authorize(action, ctx)
            params = self._parse(action, raw)
            targets = await action.resolve(params, ctx)
            # 批量上限与熔断都在提案/确认之前判，且放在 try 内：写动作被这两条拦下也要留审计行
            self._enforce_targets(action, targets)
            self._ensure_closed(action, ctx)
        except ActionError as exc:
            # 越权也留一行（§9：越权各一次）；匿名尝试记 operator_id=unknown。
            if action.spec.writes:
                await self._audit.write(
                    self._audit.rejected(action_id=None, action=action, operator=ctx.operator, error=exc, utterance=ctx.utterance)
                )
            raise
        # 自然语言有歧义，连认领任务、单发通知也要先展示目标再确认。
        # 结构化调用者已显式选定动作和参数，继续使用注册表策略。
        if (via_chat and action.spec.writes) or (action.spec.needs_confirm and not ctx.approved):
            preview = await action.preview(targets, params, ctx) if action.spec.previewable else ImpactPreview(targets=targets.items)
            return await self._gate(action, params, targets, preview, ctx, started)
        if action.spec.writes:
            # 无确认闸的写动作（认领/回执/关闭/单发通知）也要过审计闸：没有台账就不执行，
            # 不存在"跑了但没记"的路径——这比 gated 动作的 require_repo 更进一步。
            return await self._run_audited(action, params, targets, ctx, started)
        # 读动作无台账收尾，本体 shield 即可
        result = await self._shielded(self._execute(action, targets, params, ctx))
        return ExecutionOutcome(
            action=action.spec.name,
            status="executed",
            targets=targets,
            result=result,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

    async def _run_audited(
        self,
        action: Action,
        params: Any,
        targets: ResolvedTargets,
        ctx: ActionContext,
        started: float,
    ) -> ExecutionOutcome:
        """直接执行的写动作：intent 在执行前、result 在执行后（含失败），两条共用审计关联键。

        **幂等键在此消费**（API 层 ChatRequest.idempotency_key 的对外承诺：
        "断线重发、双击靠它命中同一行台账，不重复生成提案"）：此前只有 _gate
        （提案路径）把键交给台账去重，notify.lead/task.claim 这类无确认闸的
        直执行写动作重发同一键会**重复落库**（双击一次 = 双倍通知）。修法走
        台账生命周期本身：create_action(proposed, idempotency_key) → confirm
        （proposed→executing，自动确认非人工闸）→ 执行 → mark_executed——
        幂等命中 create_action 直接 replayed=True，不执行。"""
        repo = self._require_repo()
        action_id = self._audit.new_action_id()
        arguments = params.model_dump(mode="json")
        record, replayed = await repo.create_action(
            action_id=action_id,
            operator_id=(ctx.operator.operator_id if ctx.operator else "unknown"),
            action=action.spec.name,
            space_id=ctx.space_id,
            utterance=ctx.utterance[:500],
            resolved_args=arguments,
            impact_scope=await _bound_scope({}, action.spec.name, arguments),
            expires_in_seconds=3600,
            idempotency_key=scoped_key(ctx.idempotency_key),
            # intent 审计行与动作行同事务（对照 _gate 同构）：幂等重放时台账丢弃该行，
            # 不会出现"重放一遍多一行无配对 result 的 intent"破坏 §9 两行口径。
            audit=self._audit.intent(
                action_id=action_id,
                action=action,
                params=params,
                targets=targets,
                ctx=ctx,
            ),
        )
        if replayed:
            self._check_replay(record, action, ctx, arguments)
            if record["status"] != "executed":
                raise ActionError("E_ACTION_CONFLICT", "原操作未成功完成，请查询动作状态。", detail={"action_id": record["action_id"]})
            data = dict(record.get("result") or {})
            summary = str(data.pop("summary", ""))
            return ExecutionOutcome(
                action=action.spec.name,
                status="executed",
                action_id=record["action_id"],
                result=ActionResult(data=data, summary=summary),
                replayed=True,
                targets=targets,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        # proposed → executing（自动确认：直执行写动作没有人工闸；迁移失败 = 行已被处置/过期）
        if await repo.confirm_action(action_id) is None:
            raise ActionError("E_ACTION_CONFLICT", "动作台账状态不允许执行（已处置或过期）")

        return await self._finish_write(action, params, targets, ctx, action_id, started)

    async def resume(self, action: Action, ctx: ActionContext, action_id: str, *, preconfirmed: bool = False) -> ExecutionOutcome:
        """确认后的执行：先把参数/权限/目标核对完，再原子迁移 `proposed → executing`。

        顺序不能反过来：迁移一旦落库，这条动作就不再是 `proposed`——此后任何失败
        （参数在版本升级后不再合法、确认人角色不够、目标已被删）都会把它卡在 `executing`，
        既不能重试也不能撤销，只能等 10 分钟后的卡死回收。所以三步只读核对放在迁移前：
        迁移前失败，动作仍是 `proposed`，换个人还能再来；迁移后失败一律标记 `failed`。

        `preconfirmed=True` 用于双人复核的第二票：那一票已经在台账里把状态迁到 `executing`，
        这里不能再调一次 `confirm_action`（命中 0 行会被误报成"已过期"）。
        """
        started = time.perf_counter()
        repo = self._require_repo()
        record = await repo.get_action(action_id)
        if record is None or not visible_action(record):
            raise ActionError("E_ACTION_CONFLICT", "动作不存在或已被清理，本次确认没有生效")
        status = str(record.get("status") or "")
        if preconfirmed:
            if status != "executing":
                raise ActionError("E_ACTION_CONFLICT", "第二票已落库但动作不在 executing，结果未知")
        elif status == "expired":
            raise ActionError("E_ACTION_EXPIRED", "动作已过期，确认没有生效")
        elif status != "proposed":
            raise ActionError("E_ACTION_CONFLICT", "动作已被处置、已过期或不存在，本次确认没有生效")

        try:
            params = self._parse(action, dict(record.get("resolved_args") or {}))
            self._authorize(action, ctx)
            self._ensure_closed(action, ctx)
            targets = await action.resolve(params, ctx)
            self._enforce_targets(action, targets)
            self._check_preview_targets(record, targets)
            access = current_access()
            if access:
                if not await access.valid():
                    raise ActionError("E_ACTION_NOT_ALLOWED", "访问范围已变更，请重新核实授权。")
                if access.project_id and record["impact_scope"].get("input_version") != await _version(params.model_dump()):
                    raise ActionError("E_ACTION_CONFLICT", "研究输入已更改，请重新发起并核实提案。")
        except ActionError as exc:
            # 越权/参数/目标失败也要留痕：有台账时 intent 行已随提案落库，这里补一行 rejected 凑成对。
            await self._audit.write(
                self._audit.rejected(
                    action_id=action_id,
                    action=action,
                    operator=ctx.operator,
                    error=exc,
                    utterance=str(record.get("utterance") or ""),
                    space_id=record.get("space_id"),
                    resolved_args=dict(record.get("resolved_args") or {}),
                )
            )
            if preconfirmed:
                # 第二票已经把状态迁到 executing：不落终态就再也收不了尾
                await repo.mark_action_failed(action_id, {"code": exc.code, "message": exc.message})
            raise

        # 原子抢占仍在台账里：两个人同时确认，只有一个能从 proposed 迁走
        if not preconfirmed and await repo.confirm_action(action_id) is None:
            raise ActionError("E_ACTION_CONFLICT", "动作已被处置、已过期或不存在，本次确认没有生效")

        return await self._finish_write(action, params, targets, ctx, action_id, started)

    async def _finish_write(
        self,
        action: Action,
        params: Any,
        targets: ResolvedTargets,
        ctx: ActionContext,
        action_id: str,
        started: float,
    ) -> ExecutionOutcome:
        """确认和直调共用同一事务写回结果与审计。断连不取消已确认的操作或收尾。"""
        repo = self._require_repo()

        async def _execute_and_finalize() -> ActionResult:
            try:
                access = current_access()
                if access and not await access.valid():
                    raise ActionError("E_ACTION_NOT_ALLOWED", "访问权限已发生变化。")
                result = await self._execute(action, targets, params, ctx)
            except ActionError as exc:
                await repo.mark_action_failed(
                    action_id,
                    {"code": exc.code, "message": exc.message},
                    audit=self._audit.result(
                        action_id=action_id,
                        action=action,
                        params=params,
                        targets=targets,
                        ctx=ctx,
                        after={"rejected": exc.code, "message": exc.message[:200]},
                    ),
                )
                raise
            await repo.mark_action_executed(
                action_id,
                {"summary": result.summary, **result.data},
                audit=self._audit.result(
                    action_id=action_id,
                    action=action,
                    params=params,
                    targets=targets,
                    ctx=ctx,
                    after={"summary": result.summary, **result.data},
                ),
            )
            return result

        result = await self._shielded(_execute_and_finalize())
        return ExecutionOutcome(
            action=action.spec.name,
            status="executed",
            targets=targets,
            result=result,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            action_id=action_id,
        )

    async def _gate(
        self,
        action: Action,
        params: Any,
        targets: ResolvedTargets,
        preview: ImpactPreview,
        ctx: ActionContext,
        started: float,
    ) -> ExecutionOutcome:
        repo = self._require_repo()
        operator = ctx.operator
        if operator is None:
            raise ActionError("E_OPERATOR_REQUIRED", f"「{action.spec.title}」需要有效席位（X-Aegis-Operator）")
        action_id = self._audit.new_action_id()
        arguments = params.model_dump(mode="json")
        record, replayed = await repo.create_action(
            action_id=action_id,
            operator_id=operator.operator_id,
            action=action.spec.name,
            space_id=ctx.space_id,
            utterance=ctx.utterance,
            resolved_args=arguments,
            impact_scope=await _bound_scope(preview.as_dict(), action.spec.name, arguments),
            expires_in_seconds=self._ttl,
            idempotency_key=scoped_key(ctx.idempotency_key),
            review_required=self._reviews.votes_required(action.spec),
            # intent 审计行与 proposed 落库同事务；幂等重放时台账会丢弃这一行（首次已记）
            audit=self._audit.intent(
                action_id=action_id,
                action=action,
                params=params,
                targets=targets,
                ctx=ctx,
            ),
        )
        expires_in = self._ttl
        if replayed:
            self._check_replay(record, action, ctx, arguments)
            if record["status"] != "proposed":
                raise ActionError("E_ACTION_CONFLICT", "这项提案已经处理，请在动作台账查看结果")
            self._check_preview_targets(record, targets)
            if (expires_at := record.get("expires_at")) is not None:
                expires_in = math.ceil((parse_iso(expires_at) - utc_now()).total_seconds())
                if expires_in <= 0:
                    raise ActionError("E_ACTION_EXPIRED", "这项提案已过期，请重新提交")
        return ExecutionOutcome(
            action=action.spec.name,
            status="needs_confirm",
            targets=targets,
            preview=preview,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            action_id=str(record["action_id"]),
            expires_in_seconds=expires_in,
            replayed=replayed,
            review_required=int(record.get("review_required") or 0),
            reviews=tuple(record.get("reviewers") or ()),
        )

    @staticmethod
    def _check_replay(record: dict[str, Any], action: Action, ctx: ActionContext, arguments: dict[str, Any]) -> None:
        if (
            not visible_action(record)
            or ctx.operator is None
            or (record["operator_id"], record["action"], record.get("space_id"), record["resolved_args"])
            != (
                ctx.operator.operator_id,
                action.spec.name,
                ctx.space_id,
                arguments,
            )
        ):
            raise ActionError("E_ACTION_CONFLICT", "请求标识已用于另一项操作，请重新提交。")

    @staticmethod
    def _check_preview_targets(record: dict[str, Any], targets: ResolvedTargets) -> None:
        """例如值班长换岗后，不能向与提案预览不同的席位发送通知。"""
        preview = (record.get("impact_scope") or {}).get("targets")
        if preview and tuple(item["id"] for item in preview) != targets.ids:
            raise ActionError("E_TARGET_AMBIGUOUS", "处置对象与提案预览不一致，请取消原提案，重新核对后提交。")

    def _require_repo(self) -> SupportsControlActions:
        if self._repo is None:
            raise ActionError(
                "E_ACTION_UNAVAILABLE",
                "当前形态没有动作台账（control_actions）：写动作需要持久层，内存形态下不可用",
            )
        return self._repo

    @staticmethod
    def _parse(action: Action, raw: dict[str, Any]) -> Any:
        try:
            return action.spec.params.model_validate(raw)
        except ValidationError as exc:
            raise ActionError(
                "E_ACTION_PARAM_INVALID",
                f"「{action.spec.title}」参数不合法",
                detail={"errors": exc.errors(include_url=False, include_context=False, include_input=False)[:6]},
            ) from exc

    @staticmethod
    def _authorize(action: Action, ctx: ActionContext) -> None:
        spec = action.spec
        access = current_access()
        if access and (not access.allows(spec.name) or not ctx.operator or ctx.operator.operator_id != access.operator_id):
            raise ActionError("E_ACTION_NOT_ALLOWED", "此操作不属于当前授权范围。请切换到获授权的值班或科研身份。")
        if access and access.project_id and ctx.space_id:
            raise ActionError("E_ACTION_NOT_ALLOWED", "科研提案不能绑定值班处置空间。")
        if spec.allows(ctx.operator.role if ctx.operator else None):
            return
        if ctx.operator is None:
            raise ActionError("E_OPERATOR_REQUIRED", f"请先选择值班席位，再使用「{spec.title}」。")
        roles = {"duty": "值班员", "lead": "值班长", "admin": "管理员"}
        raise ActionError(
            "E_ACTION_NOT_ALLOWED",
            f"当前席位是{roles[ctx.operator.role.value]}。"
            f"「{spec.title}」需要{roles[spec.required_role.value]}（{spec.required_role.value}）或更高权限。",
        )

    @staticmethod
    def _enforce_targets(action: Action, targets: ResolvedTargets) -> None:
        if len(targets.items) > MAX_TARGETS:
            raise ActionError(
                "E_ACTION_TOO_MANY_TARGETS",
                f"「{action.spec.title}」一次解析出 {len(targets.items)} 个对象，超过 {MAX_TARGETS} 个上限：请拆分后重试",
            )

    @staticmethod
    def _breaker_key(action: Action, ctx: ActionContext) -> str:
        """熔断按操作者隔离：同一动作，不同操作者各有独立熔断桶，互不误伤。"""
        access = current_access()
        if access:
            return f"scope:{access.scope_id}:{action.spec.name}"
        actor = "anonymous" if ctx.operator is None else ctx.operator.operator_id
        return f"{actor}:{action.spec.name}"

    def _ensure_closed(self, action: Action, ctx: ActionContext) -> None:
        remaining = self._breaker.remaining(self._breaker_key(action, ctx))
        if remaining > 0:
            raise ActionError(
                "E_ACTION_RATE_LIMITED",
                f"「{action.spec.title}」连续失败，已暂停该操作。约 {max(1, round(remaining))} 秒后可重试，其他操作仍可用。",
            )

    async def _shielded(self, coro) -> Any:
        """shield 本体：等待方被取消（SSE 断连/客户端超时）时，本体协程继续跑完
        （含台账/审计收尾），然后取消照常生效——shield 后丢掉的只是"送出去的帧"。

        注意：**收尾（mark_* / result 审计）必须与执行本体一起进被 shield 的协程**——
        只 shield 执行会把收尾留在可被取消的外层（动作跑完了、台账停在 executing）。"""
        task = asyncio.ensure_future(coro)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _execute(self, action: Action, targets: ResolvedTargets, params: Any, ctx: ActionContext) -> ActionResult:
        breaker_key = self._breaker_key(action, ctx)
        try:
            result = await action.execute(targets, params, ctx)
        except ActionError:
            # 业务拒绝是确定性的（目标不存在、参数不合法），不参与熔断——否则重试永远开不了门
            raise
        except Exception as exc:
            self._breaker.record_failure(breaker_key)
            # 非预期异常必须留栈：这是"平台自己的 bug"信号，只留一行文本没法定位
            log.exception("动作执行非预期异常 action=%s", action.spec.name)
            raise ActionError(
                "E_ACTION_EXECUTION_FAILED",
                f"「{action.spec.title}」处理失败，请稍后重试。",
            ) from exc
        self._breaker.record_success(breaker_key)
        return result
