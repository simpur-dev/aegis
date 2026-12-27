"""读动作：查询、解释、预案问答。

读动作的共同点：不落 `control_actions`、不写审计、不需要确认。它们的价值在于"把平台已有的
事实取出来并说清楚"，所以每个动作的 `execute` 只做一次读取 + 一次确定性叙述，不夹带判断。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextlib import aclosing
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from aegis.domain.enums import HAZARD_CN, HazardType
from aegis.domain.messages import StandardizedTaskUnit, WarningRecord, utc_now
from aegis.domain.operator import OperatorRole
from aegis.domain.overview_source import OVERVIEW_SOURCES, OverviewSource, chain_source
from aegis.services.assistant.base import (
    Action,
    ActionContext,
    ActionDomain,
    ActionError,
    ActionResult,
    ActionSpec,
    ResolvedTargets,
    TargetRef,
)
from aegis.services.assistant.narrate import evidence_brief, narrate_chain, narrate_plan, narrate_warning, trim_metrics
from aegis.services.response.task_parser import PLAYBOOKS
from aegis.storage.store import StoreProtocol, WarningFilter

_WARNING_ID = r"^wrn_[0-9a-f]{6,24}$"
_TRACE_ID = r"^trc_[0-9a-f]{16}$"
_EVENT_ID = r"^evt_[0-9a-f]{12}$"
_TASK_ID = r"^stu_[0-9a-f]{16}$"
_REGION = r"^[0-9A-Z]{6,24}$"


class AgentDirectory(Protocol):
    """`AgentRegistry` 的只读面：动作只需要"在线几个、都有谁"。"""

    @property
    def online_count(self) -> int: ...

    def snapshot(self) -> list[dict[str, Any]]: ...


class GatewayCounters(Protocol):
    @property
    def counters(self) -> Mapping[str, int]: ...


class _Limit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=10, ge=1, le=50)


class EmptyParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WarningListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=10, ge=1, le=50)
    region_code: str | None = Field(default=None, pattern=_REGION)
    risk_level: int | None = Field(default=None, ge=1, le=4)
    released: bool | None = Field(default=None, description="true=只看已发布，false=只看未发布，null=全部")
    status: Literal["draft", "released", "delivered", "partial", "failed", "revoked"] | None = Field(
        default=None, description="按派生状态过滤；revoked=已人工撤销"
    )


class WarningExplainParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    warning_id: str = Field(pattern=_WARNING_ID)


class HistoryQueryParams(BaseModel):
    """区域历史灾害画像查询：区域码可选（请求/会话未带区域时如实回"需要区域码"，
    不做跨区域汇总——不同县的口径不可加总）。"""

    model_config = ConfigDict(extra="forbid")

    region_code: str | None = Field(default=None, pattern=_REGION)


class ChainListParams(_Limit):
    region_code: str | None = Field(default=None, pattern=_REGION)


class ChainExplainParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str | None = Field(default=None, pattern=_TRACE_ID)
    event_id: str | None = Field(default=None, pattern=_EVENT_ID)

    @model_validator(mode="after")
    def _need_one(self) -> ChainExplainParams:
        if not self.trace_id and not self.event_id:
            raise ValueError("需要 trace_id 或 event_id 之一")
        return self


class TaskListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=20, ge=1, le=100)
    region_code: str | None = Field(default=None, pattern=_REGION)


class TaskGetParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_unit_id: str = Field(pattern=_TASK_ID)


class StationListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=20, ge=1, le=200)
    region_code: str | None = Field(default=None, pattern=_REGION)


class PlanAskParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hazard_type: str | None = Field(default=None, max_length=32)
    query: str = Field(default="", max_length=500)
    region_code: str | None = Field(default=None, pattern=_REGION)


def _context_label(chain: dict[str, Any] | None) -> str:
    return {"drill": "演练记录", "field": "现场记录", "replay": "历史回放", "unverified": "来源待核实"}[chain_source(chain)]


async def _attach_scope(store: Any, items: list[dict[str, Any]]) -> None:
    """按一页去重后的事件号批量补来源，避免每条都去查库。"""
    ids = list(dict.fromkeys(str(item["event_id"]) for item in items if item.get("event_id")))
    if not ids:
        return
    chains: dict[str, dict[str, Any]] = {}
    read = getattr(store, "read_chain_runs", None)
    if read:
        for row in await read(limit=len(ids), event_ids=ids):
            chains.setdefault(row["event_id"], row)
    for item in items:
        event_id = str(item.get("event_id") or "")
        chain = chains.get(event_id)
        if chain is None and hasattr(store, "get_chain"):
            chain = store.get_chain(event_id)
        if chain and item.get("trace_id") and chain.get("trace_id") != item["trace_id"]:
            chain = None
        item["scope"] = chain_source(chain)


def _listed(items: list[dict[str, Any]], name: str, total: int | None = None) -> ActionResult:
    count = len(items)
    data: dict[str, Any] = {"items": items, "count": count}
    title = f"已列出 {count} {name}" if count else f"没有符合条件的{name[1:]}"
    if total is not None:
        data["total"] = total
        if total > count:
            title = f"共查到 {total} {name}，显示最近 {count} {name[0]}"
    drills = sum(item.get("scope") == "drill" for item in items)
    if drills:
        title += f"，其中 {drills} {name[0]}为演练记录"
    return ActionResult(data=data, summary=title + "。")


class PendingParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=5, ge=1, le=50)
    region_code: str | None = Field(default=None, pattern=_REGION)
    source: OverviewSource | None = None
    risk_level: Literal[1, 2] | None = None


class PendingWarnings(Action):
    """复用总览的有序台账流。全量统计，只把匹配的前 N 条带入会话。"""

    spec = ActionSpec(
        name="warning.pending",
        title="待确认告警",
        domain=ActionDomain.WARNING,
        required_role=OperatorRole.DUTY,
        params=PendingParams,
        example="有哪些待确认的红橙告警",
    )

    def __init__(self, store: StoreProtocol) -> None:
        self._store = store

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, PendingParams)
        as_of = utc_now()
        counts = dict.fromkeys(OVERVIEW_SOURCES, 0)
        items: list[dict[str, Any]] = []
        async with aclosing(self._store.overview_urgent_alerts(as_of)) as rows:
            async for row in rows:
                if params.region_code and row["region_code"] != params.region_code:
                    continue
                if params.risk_level and row["level"] != params.risk_level:
                    continue
                source = row["source"]
                if params.source and source != params.source:
                    continue
                counts[source] += 1
                if len(items) < params.limit:
                    items.append(
                        {
                            "warning_id": row["warning_id"],
                            "title_zh": (row["title"] or "区域预警")[:144],
                            "region_code": row["region_code"],
                            "risk_level": row["level"],
                            "created_at": row["created_at"].isoformat(),
                            "status": row["status"],
                            "scope": source,
                        }
                    )
        total = sum(counts.values())
        labels = {"field": "现场", "drill": "演练", "replay": "回放", "unverified": "来源待核实"}
        breakdown = "、".join(
            f"{labels[key]} {count} 条"
            for key, count in counts.items()
            if (key == params.source if params.source else count or key in ("field", "drill"))
        )
        levels = {1: "红色", 2: "橙色"}.get(params.risk_level or 0, "红橙")
        summary = f"{params.region_code or '全平台'}待确认{levels}告警共 {total} 条，{breakdown}。"
        if len(items) < total:
            summary += f"下方显示最近 {len(items)} 条。"
        return ActionResult(
            data={"as_of": as_of.isoformat(), "items": items, "count": len(items), "total": total, "source_counts": counts},
            summary=summary,
        )


class WarningList(Action):
    spec = ActionSpec(
        name="warning.list",
        title="查询预警",
        domain=ActionDomain.WARNING,
        required_role=OperatorRole.DUTY,
        params=WarningListParams,
        example="最近发布了哪些预警",
    )

    def __init__(self, warnings: Any, store: Any = None) -> None:
        self._warnings = warnings
        self._store = store

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, WarningListParams)
        total = None
        rows: list[WarningRecord]
        if self._store is not None:
            filters = WarningFilter(
                region_code=params.region_code,
                released=params.released,
                status=params.status,
                risk_level=params.risk_level,
            )
            rows, total = await self._store.search_warnings(filters, limit=params.limit, offset=0)
        else:
            rows = self._warnings.list(
                limit=getattr(self._warnings, "size", params.limit) if params.risk_level else params.limit,
                region_code=params.region_code,
                released=params.released,
                status=params.status,
            )[::-1]
            if params.risk_level:
                rows = [row for row in rows if row.model_dump(mode="json").get("risk_level") == params.risk_level][: params.limit]
        # 列表不下发受众文案、通道凭据和正文；点开预警后再按编号读取证据。
        fields = (
            "warning_id",
            "event_id",
            "trace_id",
            "hazard_type",
            "region_codes",
            "title_zh",
            "risk_level",
            "generated_at",
            "released_at",
            "revoked_at",
            "channels",
            "translation_pending",
        )
        items = []
        for row in rows:
            data = row.model_dump(mode="json")
            items.append({**{key: data[key] for key in fields if key in data}, "status": getattr(row, "status", None)})
        await _attach_scope(self._store, items)
        return _listed(items, "条预警", total)


async def _lookup_chain(source: Any, wanted: str, *, event_id: str | None = None) -> dict[str, Any] | None:
    """先查当前链路，进程重启或内存窗口淘汰后按业务号回读持久化台账。"""
    getter = getattr(source, "get_chain", None)
    if callable(getter):
        hit = getter(wanted)
        if hit and (not event_id or hit.get("event_id") == event_id):
            return hit
        read = getattr(source, "read_chain_runs", None)
        if read:
            events = [wanted] if wanted.startswith("evt_") else [event_id] if event_id else None
            rows = await read(limit=1, trace_id=wanted if wanted.startswith("trc_") else None, event_ids=events)
            if rows:
                return dict(rows[0])
        return None
    for row in source.snapshot():
        data = row.as_dict()
        if wanted in (data.get("trace_id"), data.get("event_id")):
            return data
    return None


class WarningExplain(Action):
    spec = ActionSpec(
        name="warning.explain",
        title="解释一条预警（认知镜像）",
        domain=ActionDomain.WARNING,
        required_role=OperatorRole.DUTY,
        params=WarningExplainParams,
        example="解释 wrn_0123456789abcdef0123 为什么定这个等级",
    )

    def __init__(self, warnings: Any, store: Any) -> None:
        self._warnings = warnings
        self._store = store  # 用 get_chain（旁路索引），不再全量扫 chains

    async def resolve(self, params: BaseModel, ctx: ActionContext) -> ResolvedTargets:
        assert isinstance(params, WarningExplainParams)
        record = self._warnings.get(params.warning_id)
        # 读视图行的契约是 model_dump/as_dict（test 替身 _Row 注释钉住），label 从 dump 取
        label = params.warning_id
        if record is not None:
            label = str(record.model_dump(mode="json").get("title_zh") or params.warning_id)
        return ResolvedTargets(items=(TargetRef("warning", params.warning_id, label),))

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, WarningExplainParams)
        record = self._warnings.get(params.warning_id)
        if record is None and hasattr(self._store, "load_warning"):
            record = await self._store.load_warning(params.warning_id)
        if record is None:
            return ActionResult(data={"warning_id": params.warning_id, "found": False, "note": "未查到该预警，请核对编号"})
        dumped = record.model_dump(mode="json")
        chain = None
        trace_id = str(dumped.get("trace_id") or "")
        if trace_id:
            chain = await _lookup_chain(self._store, trace_id, event_id=dumped.get("event_id"))
        facts = f"{_context_label(chain)} · {narrate_warning(dumped, chain)}"
        regions = dumped.get("region_codes") or []
        return ActionResult(
            # hazard_type 带出来：会话级灾种承接要从这一轮实际涉及的对象取
            # （此前只回 warning_id/facts，复检实测"先解释预警再问那该怎么办"承接不到）。
            data={
                "warning_id": params.warning_id,
                **evidence_brief(_context_label(chain), chain, dumped),
                "trace_id": trace_id,
                "scope": chain_source(chain),
                "found": True,
                "hazard_type": str(dumped.get("hazard_type") or ""),
                "region_codes": regions,
                "region_code": regions[0] if len(regions) == 1 else "",
                "facts": facts,
                "text": facts,
            },
            summary=facts,
        )


class HistoryQuery(Action):
    """区域历史灾害画像（外部公开数据集聚合）——问答侧复用研判同一份先验。

    数据来自 `scripts/build_region_profiles.py` 聚合的 10 年公路台账统计（CC BY-NC，
    运行态目录），与研判证据包里的 `history_*` 观测同源：值班员问"这个县近十年什么
    灾害最多"时，助手给的是**同一份事实**，不是模型记忆。普查是公路沿线台账，
    不是全县面普查——summary 里如实带这句限定。
    """

    spec = ActionSpec(
        name="history.query",
        title="查询区域历史灾害画像",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=HistoryQueryParams,
        example="540121 近十年哪种灾害最多",
    )

    def __init__(self, store: Any) -> None:
        self._store = store

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, HistoryQueryParams)
        wanted = params.region_code
        if wanted is None:
            return ActionResult(data={"found": False, "note": "需要区域码才能查历史画像（如 540121）"})
        profile = await self._store.get_site_profile(wanted) if hasattr(self._store, "get_site_profile") else None
        if profile is None:
            return ActionResult(data={"region_code": wanted, "found": False, "note": "该区域没有历史画像（未聚合或数据集未覆盖）"})
        history = {attribute.key: attribute.value for attribute in profile.attributes if attribute.key.startswith("history_")}
        if not history:
            return ActionResult(data={"region_code": wanted, "found": False, "note": "该区域画像不含历史统计"})
        labels = {
            "history_dominant_hazard": ("最常见灾种为", ""),
            "history_total_events_10y": ("普查期内累计", "起"),
            "history_peak_month": ("高发月份为", ""),
            "history_peak_year": ("高发年份为", ""),
            "history_potential_sites_10y": ("另有隐患点", "处"),
            "history_glc_landslides": ("NASA 全球滑坡目录另收录", "起"),
            **{f"history_{key}_events_10y": (name, "起") for key, name in HAZARD_CN.items()},
        }
        phrases = []
        for key, (label, unit) in labels.items():
            value = history.get(key)
            if value is not None:
                rendered = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
                phrases.append(f"{label}{rendered}{unit}")
        facts = "，".join(phrases) or "暂无可解读的统计项"
        note = "公路沿线台账仅覆盖普查路段，历史统计仅供参考，不据此抬升风险等级。"
        return ActionResult(
            data={"region_code": wanted, "found": True, "history": history, "note": note, "facts": facts},
            summary=f"{wanted} 历史灾害画像\n{facts}。\n{note}",
        )


class ChainList(Action):
    spec = ActionSpec(
        name="chain.list",
        title="查询最近链路",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=ChainListParams,
        example="最近的事件列表",
    )

    def __init__(self, chains: Any, store: Any = None) -> None:
        self._chains = chains
        self._store = store

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, ChainListParams)
        rows = self._chains.snapshot() if params.region_code else self._chains.latest(params.limit)
        current = (row.as_dict() for row in reversed(rows))
        items: list[dict[str, Any]] = []
        for row in current:
            if params.region_code and (row.get("risk") or {}).get("region_code") != params.region_code:
                continue
            items.append(row)
            if len(items) == params.limit:
                break
        read = getattr(self._store, "read_chain_runs", None)
        if read and len(items) < params.limit:
            saved = await read(limit=params.limit, region_code=params.region_code)
            seen = {(item["trace_id"], item["event_id"]) for item in items}
            items.extend(row for row in saved if (row["trace_id"], row["event_id"]) not in seen)
            items = items[: params.limit]
        # 仅传列表所需字段，不把原始模型凭证和整套阶段产物写进浏览器历史。
        summary = [
            {
                **{key: row.get(key) for key in ("trace_id", "event_id", "ok", "acted", "warning_id", "finished_at", "degradations")},
                "scope": chain_source(row),
                "risk": {key: (row.get("risk") or {}).get(key) for key in ("hazard_type", "region_code", "risk_level")},
            }
            for row in items
        ]
        return _listed(summary, "条链路")


class ChainExplain(Action):
    spec = ActionSpec(
        name="chain.explain",
        title="解释一条链路（认知镜像）",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=ChainExplainParams,
        example="链路追踪 trc_0123456789abcdef 每段耗时",
    )

    def __init__(self, store: Any) -> None:
        self._store = store

    async def resolve(self, params: BaseModel, ctx: ActionContext) -> ResolvedTargets:
        assert isinstance(params, ChainExplainParams)
        wanted = str(params.trace_id or params.event_id)
        return ResolvedTargets(items=(TargetRef("chain", wanted),))

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, ChainExplainParams)
        wanted = str(params.trace_id or params.event_id)
        chain = await _lookup_chain(self._store, wanted, event_id=params.event_id)
        if chain is None:
            return ActionResult(data={"trace_id": wanted, "found": False, "note": "未查到该处置链，请核对链路或事件编号"})
        facts = f"{_context_label(chain)} · " + (narrate_chain(chain) or "该链路未登记阶段详情")
        risk = chain.get("risk") or {}
        return ActionResult(
            data={
                "trace_id": chain.get("trace_id") or wanted,
                "event_id": chain.get("event_id"),
                "warning_id": chain.get("warning_id"),
                "scope": chain_source(chain),
                "hazard_type": risk.get("hazard_type"),
                "region_code": risk.get("region_code"),
                "found": True,
                "facts": facts,
                "text": facts,
                **evidence_brief(_context_label(chain), chain),
            },
            summary=facts,
        )


class TaskList(Action):
    spec = ActionSpec(
        name="task.list",
        title="查询任务单元",
        domain=ActionDomain.TASK,
        required_role=OperatorRole.DUTY,
        params=TaskListParams,
        example="任务单元清单",
    )

    def __init__(self, tasks: Any, store: Any = None) -> None:
        self._tasks = tasks
        self._store = store

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, TaskListParams)
        read = getattr(self._store, "load_task_units", None)
        rows: list[StandardizedTaskUnit] = (
            await read(limit=params.limit, region_code=params.region_code)
            if read
            else self._tasks.list(limit=params.limit, region_code=params.region_code)[::-1]
        )
        fields = (
            "task_unit_id",
            "event_id",
            "hazard_type",
            "region_code",
            "task_type",
            "objective",
            "priority",
            "sla_seconds",
            "owner_role",
            "created_at",
            "status",
        )
        items = [{key: data[key] for key in fields if key in data} for data in (row.model_dump(mode="json") for row in rows)]
        await _attach_scope(self._store, items)
        return _listed(items, "个任务单元")


class TaskGet(Action):
    spec = ActionSpec(
        name="task.get",
        title="查看任务单元详情",
        domain=ActionDomain.TASK,
        required_role=OperatorRole.DUTY,
        params=TaskGetParams,
        example="查看任务单元 stu_0123456789abcdef 的详情",
    )

    def __init__(self, tasks: Any, store: Any = None) -> None:
        self._tasks = tasks
        self._store = store

    async def resolve(self, params: BaseModel, ctx: ActionContext) -> ResolvedTargets:
        assert isinstance(params, TaskGetParams)
        return ResolvedTargets(items=(TargetRef("task", params.task_unit_id),))

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, TaskGetParams)
        unit = self._tasks.get(params.task_unit_id)
        if unit is None and hasattr(self._store, "load_task_units"):
            units = await self._store.load_task_units(task_id=params.task_unit_id, limit=1)
            unit = units[0] if units else None
        dumped = None if unit is None else unit.model_dump(mode="json")
        if dumped:
            await _attach_scope(self._store, [dumped])
        return ActionResult(
            data={"task": dumped},
            summary="未找到该任务单元" if dumped is None else str(dumped.get("objective", "")),
        )


class StationList(Action):
    spec = ActionSpec(
        name="station.list",
        title="查询站点台账",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=StationListParams,
        example="站点台账里有哪些站",
    )

    def __init__(self, stations: Any, references: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None) -> None:
        self._stations = stations
        self._references = references

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, StationListParams)
        rows = await self._stations.list_stations(region_code=params.region_code, limit=params.limit)
        items = [dict(row) for row in rows]
        if not items and self._references:
            references = await self._references(region=params.region_code, limit=params.limit)
            if references:
                return ActionResult(
                    data={"items": [], "count": 0, "references": references},
                    summary=f"未查到已登记的监测站。数据工作台另有以下 {len(references)} 个降水代理点，仅用于历史分析。",
                )
        return _listed(items, "个站点")


class AgentList(Action):
    spec = ActionSpec(
        name="agent.list",
        title="查询在线智能体",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=EmptyParams,
        example="现在有哪些在线智能体",
    )

    def __init__(self, registry: AgentDirectory, gateway: GatewayCounters) -> None:
        self._registry = registry
        self._gateway = gateway

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        items = self._registry.snapshot()
        agents = {"online": self._registry.online_count, "items": items, "gateway_counters": dict(self._gateway.counters)}
        return ActionResult(data={"agents": agents}, summary=f"在线智能体 {agents['online']} 个")


class MetricReport(Action):
    spec = ActionSpec(
        name="metric.report",
        title="查询指标量测",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=EmptyParams,
        example="p95 时延达标吗",
    )

    def __init__(self, report: Callable[[], dict[str, Any]]) -> None:
        self._report = report

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        metrics = trim_metrics(self._report())
        samples = [m for m in metrics.values() if isinstance(m, dict) and m.get("count")]
        measured = [m for m in samples if m.get("breaches") is not None]
        if not samples:
            summary = "尚无时延样本，暂时无法判断是否达标。"
        elif not measured:
            summary = "当前指标没有超时统计，可查看各项 P95 时延。"
        else:
            summary = f"{len(measured)} 项时延有超时统计，累计超时 {sum(m['breaches'] for m in measured)} 次。"
        return ActionResult(data={"metrics": metrics}, summary=summary)


class PlanAsk(Action):
    spec = ActionSpec(
        name="plan.ask",
        title="预案问答",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=PlanAskParams,
        example="这个沟道泥位抬升要不要转移群众",
    )

    def __init__(self, recall: Callable[..., Awaitable[list[dict[str, Any]]]] | None) -> None:
        self._recall = recall

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, PlanAskParams)
        try:
            hazard = HazardType(params.hazard_type) if params.hazard_type else HazardType.UNKNOWN
        except ValueError as exc:
            # 非法灾种是调用方错误（确定性拒绝）：翻译成 ActionError，别让 executor 按
            # 非确定性异常记熔断（3 次错拼灾种就把 plan.ask 断 60 秒，口径自相矛盾）。
            raise ActionError("E_ACTION_PARAM_INVALID", f"未知灾种 {params.hazard_type!r}") from exc
        steps = [
            {
                "task_type": step.task_type.value,
                "objective": step.objective,
                "owner_role": step.owner_role.value,
                "sla_seconds": step.sla_seconds,
                "capability": step.capability,
            }
            for step in PLAYBOOKS.get(hazard, PLAYBOOKS[HazardType.UNKNOWN])
        ]
        recalled: list[dict[str, Any]] = []
        degraded: str | None = None
        if self._recall is not None:
            try:
                recalled = list(await self._recall(query=params.query or hazard.cn, hazard_type=params.hazard_type, limit=3))
            except Exception as exc:  # 知识腿故障不阻断预案要点：如实标注降级，继续给主结论
                degraded = f"{type(exc).__name__}"
                recalled = [{"degraded": True, "reason": degraded}]
        facts = narrate_plan(hazard, steps, [case for case in recalled if not case.get("degraded")])
        return ActionResult(
            data={
                "hazard_type": hazard.value,
                "steps": steps,
                "cases": recalled,
                "degraded": degraded,
                "text": facts,
            },
            summary=facts,
        )
