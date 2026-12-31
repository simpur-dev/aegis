"""读动作：查询、解释、预案问答。

读动作的共同点：不落 `control_actions`、不写审计、不需要确认。它们的价值在于"把平台已有的
事实取出来并说清楚"，所以每个动作的 `execute` 只做一次读取 + 一次确定性叙述，不夹带判断。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from aegis.domain.enums import HAZARD_CN, HazardType
from aegis.domain.messages import WarningRecord, utc_now
from aegis.domain.operator import OperatorRole
from aegis.domain.overview_source import OverviewSource, chain_source
from aegis.domain.task import OPEN_TASK_STATUSES
from aegis.integrations.rain_evidence import EvidenceMismatch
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


class _LedgerParams(_Limit):
    region_code: str | None = Field(default=None, pattern=_REGION)
    hazard_type: HazardType | None = None
    source: OverviewSource | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None

    @model_validator(mode="after")
    def _valid_window(self) -> _LedgerParams:
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("查询开始时间必须早于结束时间")
        return self


class WarningListParams(_LedgerParams):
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


class ChainListParams(_LedgerParams):
    pass


class ChainExplainParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str | None = Field(default=None, pattern=_TRACE_ID)
    event_id: str | None = Field(default=None, pattern=_EVENT_ID)

    @model_validator(mode="after")
    def _need_one(self) -> ChainExplainParams:
        if not self.trace_id and not self.event_id:
            raise ValueError("需要 trace_id 或 event_id 之一")
        return self


class TaskListParams(_LedgerParams):
    limit: int = Field(default=20, ge=1, le=100)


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


_SCOPE_LABEL = {"drill": "演练记录", "field": "现场记录", "replay": "历史回放", "unverified": "来源待核实"}


def _context_label(chain: dict[str, Any] | None) -> str:
    return _SCOPE_LABEL[chain_source(chain)]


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


def _listed(items: list[dict[str, Any]], name: str, total: int | None = None, params: _LedgerParams | None = None) -> ActionResult:
    count = len(items)
    data: dict[str, Any] = {"items": items, "count": count}
    title = f"已列出 {count} {name}" if count else f"没有符合条件的{name[1:]}（0 {name[0]}）"
    if total is not None:
        data["total"] = total
        if total > count:
            title = f"共查到 {total} {name}，显示最近 {count} {name[0]}"
    if params is not None:
        labels = [params.region_code, params.hazard_type.cn if params.hazard_type else None, _SCOPE_LABEL.get(params.source or "")]
        prefix = " · ".join(label for label in labels if label)
        if prefix:
            title = f"{prefix}，{title}"
        if not params.source:
            for key, label in _SCOPE_LABEL.items():
                number = sum(item.get("scope") == key for item in items)
                if number:
                    title += f"，{label} {number} {name[0]}"
    return ActionResult(data=data, summary=title + "。")


class PendingParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=5, ge=1, le=50)
    region_code: str | None = Field(default=None, pattern=_REGION)
    source: OverviewSource | None = None
    risk_level: Literal[1, 2] | None = None


class PendingWarnings(Action):
    """复用总览的分组计数和限量预览。全量统计，只把匹配的前 N 条带入会话。"""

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
        inbox = await self._store.urgent_inbox(
            as_of,
            source=params.source,
            limit=params.limit,
            region_code=params.region_code,
            risk_level=params.risk_level,
        )
        counts = inbox.counts
        items = [
            {
                "warning_id": row["warning_id"],
                "title_zh": (row["title"] or "区域预警")[:144],
                "region_code": row["region_code"],
                "risk_level": row["level"],
                "created_at": row["created_at"].isoformat(),
                "status": row["status"],
                "scope": row["source"],
            }
            for row in inbox.items
        ]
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
                hazard_type=params.hazard_type,
                source=params.source,
                since=params.since,
                until=params.until,
            )
            rows, total = await self._store.search_warnings(filters, limit=params.limit, offset=0)
        else:
            if params.source or params.since or params.until or params.hazard_type:
                raise ActionError("E_ACTION_UNAVAILABLE", "当前预警读视图不支持这些筛选条件。")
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
        if params.source:
            for item in items:
                item["scope"] = params.source
        elif hasattr(self._store, "warning_sources"):
            scopes = await self._store.warning_sources(rows)
            for item in items:
                item["scope"] = scopes.get(item["warning_id"], "unverified")
        else:
            await _attach_scope(self._store, items)
        return _listed(items, "条预警", total, params)


async def _lookup_chain(source: Any, wanted: str, *, event_id: str | None = None) -> dict[str, Any] | None:
    """先查当前链路，进程重启或内存窗口淘汰后按业务号回读持久化台账。"""
    getter = getattr(source, "get_chain", None)
    if callable(getter):
        hit = getter(wanted)
        if hit and event_id and hit.get("event_id") != event_id:
            hit = None
        read = getattr(source, "read_chain_runs", None)
        if read:
            events = [wanted] if wanted.startswith("evt_") else [event_id] if event_id else None
            rows = await read(limit=1, trace_id=wanted if wanted.startswith("trc_") else None, event_ids=events)
            if rows:
                row = rows[0]
                if hit and all(hit.get(field) == row.get(field) for field in ("trace_id", "event_id")):
                    # 热视图有完整阶段产物，台账补充告警自己的演练标志。
                    return {**hit, **{key: row[key] for key in ("source_scope", "drill", "finished_at") if key in row}}
                return dict(row)
        return hit
    for row in source.snapshot():
        data = row.as_dict()
        if wanted in (data.get("trace_id"), data.get("event_id")):
            return data
    return None


class _DutyEvidence(Protocol):
    async def lineage_report(
        self,
        *,
        trace: str | None = None,
        event: str | None = None,
        warning: str | None = None,
        task: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]: ...


async def _lineage(datasets: _DutyEvidence | None, **key: str | None) -> dict[str, Any]:
    """Keep the receipt index stable; the assistant never needs raw request/response samples."""
    if datasets is None:
        return {}
    report = await datasets.lineage_report(
        trace=key.get("trace"),
        event=key.get("event"),
        warning=key.get("warning"),
        task=key.get("task"),
    )
    fields = (
        "dataset_id",
        "version",
        "batch_id",
        "batch_refs",
        "batch_status",
        "record_ids",
        "trace_id",
        "stage",
        "agent",
        "usage",
        "relation",
        "href",
    )
    items = [{field: item.get(field) for field in fields} for item in report["items"]]
    return {"lineage": {**report, "items": items}}


def _drill_label(source: dict[str, Any]) -> str:
    return (
        f"历史资料演练 · {source['event_date']} · {source['record_id']}\n"
        f"依据同灾种案例建议 {source['suggested_level']} 级，需人工复核。仅在演练库登记，未对外投递。"
    )


def _receipt_text(data: dict[str, Any]) -> str:
    if not (report := data.get("lineage")):
        return ""
    result = "\n数据依据 · " + report["summary"]
    if report["state"] == "missing" and len(report["links"]) == 1 and (triggers := report["links"][0].get("recorded_triggers")):
        result += f"\n原链路保留 {len(triggers)} 条规则命中，未留存输入批次关联。"
    labels = {"replay": "回放", "clean": "清洗", "import": "导入", "index": "索引", "ingest": "接入"}
    for batch in report["batches"][:2]:
        result += f"\n{batch['dataset_id']} · 版本 {batch['version']} · {labels.get(batch['operation'], '处理')}批次 {batch['batch_id']}"
    if report["items"] and not report["batches"]:
        result += "。没有可核对的处理批次。"
    return result


def _archive_answer(data: dict[str, Any], *, task: str | None = None) -> ActionResult | None:
    links = data.get("lineage", {}).get("links", [])
    if len(links) != 1 or links[0].get("source_scope") != "replay":
        return None
    link = links[0]
    archive = link.get("archive")
    if not archive or archive.get("published") is not False or not link.get("warning_id"):
        return None
    hazard = {"landslide": "滑坡", "debris_flow": "泥石流"}.get(archive["hazard_type"], "历史事件")
    brief = (
        f"历史回放 · {hazard} · 草稿未发布\n"
        f"{archive['event_date']} · {archive['record_id']} · 案例建议 {archive['suggested_level']} 级，需人工复核\n"
        "仅为情景推演，无实测阈值或当年发布记录。"
    )
    unit = None
    if task:
        if task not in link["task_unit_ids"]:
            return None
        objective = next((t["objective"] for t in archive["tasks"] if t["task_unit_id"] == task), "")
        unit = {
            "task_unit_id": task,
            "objective": objective,
            "scope": "replay",
            "event_id": link["event_id"],
            "region_code": archive["region_code"],
        }
        brief += f"\n回放任务 {task} · {objective or '未留存任务摘要'}"
    facts = brief + f"\n草稿 {link['warning_id']} · {len(link['task_unit_ids'])} 个推演任务" + _receipt_text(data)
    frame = {
        **data,
        **_duty_brief("历史回放", link, data),
        **{k: link[k] for k in ("warning_id", "trace_id", "event_id", "task_unit_ids")},
        "found": True,
        "published": False,
        "scope": "replay",
        "region_code": archive["region_code"],
        "hazard_type": archive["hazard_type"],
        "facts": facts,
        "text": facts,
        "brief": brief + "\n" + data["lineage"]["summary"],
    }
    if unit:
        frame["task"] = unit
    return ActionResult(data=frame, summary=facts)


def _duty_brief(scope: str, chain: dict[str, Any] | None, data: dict[str, Any], warning: dict[str, Any] | None = None) -> dict[str, Any]:
    """The compact answer and expandable stage notes use the same verified receipts."""
    result = evidence_brief(scope, chain, warning)
    report = data.get("lineage")
    if not chain or not result or not report:
        return result
    result["brief"] += "\n数据依据 · " + report["summary"]
    if report["state"] == "missing" and len(report["links"]) == 1:
        original = report["links"][0]
        if original.get("recorded_triggers"):
            result["brief"] += f"。已留存 {len(original['recorded_triggers'])} 条规则命中，缺少输入批次。"
        if original.get("workflow_receipt"):
            result["brief"] += f"\n原工作流实例 {original['workflow_receipt']['instance_id']}"
    link = next(
        (row for row in report["links"] if row["trace_id"] == chain.get("trace_id") and row["event_id"] == chain.get("event_id")), None
    )
    if link:
        if scope == "演练记录" and (source := link.get("drill_source")):
            result["brief"] = _drill_label(source) + "\n" + result["brief"]
        receipts = {step["name"]: step for step in link["stages"]}
        stages = [s for s in chain.get("stages") or [] if s.get("name")]
        for source, display in zip(stages, result["evidence"]["stages"], strict=True):
            step = receipts.get(source["name"])
            if not step or not step["summary"]:
                continue
            datasets = dict.fromkeys(report["items"][index]["dataset_id"] for index in step["receipt_indexes"])
            display["note"] = " · ".join(filter(None, [display["note"], step["summary"], "、".join(datasets)]))
    return result


def _verified_batches(report: dict) -> bool:
    keys = ("dataset_id", "version", "batch_id")
    batches = {tuple(item[key] for key in keys) for item in report.get("batches", []) if all(item.get(k) for k in keys)}
    return (
        report.get("state") == "ready"
        and bool(report.get("items"))
        and all(row.get("batch_status") == "verified" and tuple(row.get(k) for k in keys) in batches for row in report["items"])
    )


async def _check_tasks(store: Any, warning_id: str, chain: dict | None, evidence: dict, scope: str) -> dict:
    """Intersect the exact event's STUs with its warning space. Never scan the global task list."""
    unavailable = {"state": "unavailable", "summary": "缺少可核对的处置空间或事件关联，未结数量未知。"}
    if not chain or not chain.get("event_id") or not chain.get("trace_id") or chain.get("warning_id") != warning_id:
        return unavailable
    ids = chain.get("task_units") if "task_units" in chain else chain.get("task_unit_ids")
    if not isinstance(ids, list) or not all(isinstance(x, str) and x for x in ids) or len(set(ids)) != len(ids):
        return unavailable
    try:
        async with asyncio.timeout(3):
            space = await store.get_space(warning_id)
            if not space or space.get("warning_id") != warning_id or space.get("space_id") != warning_id:
                return unavailable
            rows = await store.list_tasks(space_id=warning_id, limit=200)
    except Exception:
        return {"state": "unavailable", "summary": "任务台账暂不可读，未结数量未知。"}
    buckets: dict[str, list] = {key: [] for key in ids}
    for row in rows:
        if row.get("space_id") == warning_id and row.get("stu_id") in buckets:
            buckets[row["stu_id"]].append(row)
    tasks = []
    closed = 0
    for key, matches in buckets.items():
        if len(matches) != 1:
            continue
        status = matches[0].get("status")
        if status == "closed":
            closed += 1
        elif status in OPEN_TASK_STATUSES:
            tasks.append({"task_unit_id": key, "status": status})
    unknown = len(ids) - len(tasks) - closed
    report = evidence.get("lineage") or {}
    linked = any(all(link.get(k) == chain[k] for k in ("trace_id", "event_id", "warning_id")) for link in report.get("links", []))
    complete = linked and scope in {"field", "drill", "replay"} and _verified_batches(report)
    summary = f"已核实未结 {len(tasks)} 项，已关闭 {closed} 项。"
    if tasks:
        summary += "未结编号：" + "、".join(t["task_unit_id"] for t in tasks[:5]) + "。"
    if unknown:
        summary += f"另有 {unknown} 项状态待核实。"
    if not complete:
        summary += "来源或批次证据不完整。"
    return {
        "state": "ready" if complete and not unknown else "partial",
        "summary": summary,
        "open": len(tasks),
        "closed": closed,
        "unknown": unknown,
        "tasks": tasks,
    }


class WarningExplain(Action):
    spec = ActionSpec(
        name="warning.explain",
        title="解释一条预警（认知镜像）",
        domain=ActionDomain.WARNING,
        required_role=OperatorRole.DUTY,
        params=WarningExplainParams,
        example="解释 wrn_0123456789abcdef0123 为什么定这个等级",
    )

    def __init__(self, warnings: Any, store: Any, datasets: _DutyEvidence | None = None) -> None:
        self._warnings = warnings
        self._store = store  # 用 get_chain（旁路索引），不再全量扫 chains
        self._datasets = datasets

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
        try:
            async with asyncio.timeout(4):
                evidence = await _lineage(self._datasets, warning=params.warning_id)
        except Exception:
            evidence = {"lineage": {"state": "unavailable", "summary": "数据回执暂不可查。", "items": [], "links": [], "batches": []}}
        check = any(term in ctx.utterance for term in ("任务", "未结", "未完成", "待办"))
        if record is None:
            if (replay := _archive_answer(evidence)) and replay.data.get("warning_id") == params.warning_id:
                if check:
                    count = len(replay.data["task_unit_ids"])
                    verified = _verified_batches(evidence["lineage"])
                    replay.data["duty_check"] = {
                        "state": "replay" if verified else "partial",
                        "summary": f"这份草稿有 {count} 个推演任务，尚未发布，不计入现场未结任务。"
                        + ("" if verified else "部分处理批次无法核实。"),
                    }
                    return ActionResult(data=replay.data, summary=replay.summary + "\n" + replay.data["duty_check"]["summary"])
                return replay
            if evidence.get("lineage", {}).get("state") == "unavailable":
                return ActionResult(
                    data={**evidence, "warning_id": params.warning_id, "found": False},
                    summary="未查到在案预警，历史回放台账暂不可查，请稍后重试。",
                )
            return ActionResult(data={"warning_id": params.warning_id, "found": False, "note": "未查到该预警，请核对编号"})
        dumped = record.model_dump(mode="json")
        chain = None
        trace_id = str(dumped.get("trace_id") or "")
        if trace_id:
            chain = await _lookup_chain(self._store, trace_id, event_id=dumped.get("event_id"))
        if chain and (
            chain.get("trace_id") != trace_id
            or chain.get("event_id") != dumped.get("event_id")
            or chain.get("warning_id") not in (None, params.warning_id)
        ):
            chain = None
        links = evidence.get("lineage", {}).get("links") or []
        if links and (
            len(links) != 1
            or links[0].get("trace_id") != trace_id
            or links[0].get("event_id") != dumped.get("event_id")
            or links[0].get("warning_id") != params.warning_id
        ):
            evidence = {
                "lineage": {
                    "state": "unavailable",
                    "summary": "预警与事件关联不一致，未采用这份回执。",
                    "items": [],
                    "links": [],
                    "batches": [],
                }
            }
        scope = chain_source(chain)
        if hasattr(self._store, "warning_sources"):
            scope = (await self._store.warning_sources([record])).get(params.warning_id, "unverified")
        facts = f"{_SCOPE_LABEL[scope]} · {narrate_warning(dumped, chain, drill=scope == 'drill')}" + _receipt_text(evidence)
        if scope == "drill" and len(links) == 1 and evidence.get("lineage", {}).get("links") and links[0].get("drill_source"):
            facts = _drill_label(links[0]["drill_source"]) + "\n" + facts
        if check:
            verification = await _check_tasks(self._store, params.warning_id, chain, evidence, scope)
            evidence["duty_check"] = verification
            facts += "\n" + verification["summary"]
        regions = dumped.get("region_codes") or []
        return ActionResult(
            # hazard_type 带出来：会话级灾种承接要从这一轮实际涉及的对象取
            # （此前只回 warning_id/facts，复检实测"先解释预警再问那该怎么办"承接不到）。
            data={
                "warning_id": params.warning_id,
                **evidence,
                **_duty_brief(_SCOPE_LABEL[scope], chain, evidence, dumped),
                "trace_id": trace_id,
                "event_id": dumped.get("event_id"),
                "task_unit_ids": (chain or {}).get("task_units") or (chain or {}).get("task_unit_ids") or [],
                "scope": scope,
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
        attributes = [attribute for attribute in profile.attributes if attribute.key.startswith("history_")]
        history = {attribute.key: attribute.value for attribute in attributes}
        if not history:
            return ActionResult(data={"region_code": wanted, "found": False, "note": "该区域画像不含历史统计"})
        sources = {attr.key: getattr(attr, "source", "unknown") for attr in attributes}
        # build_region_profiles.load_census_stats 的事件总数只统计已识别灾种。
        # 年、月各自按全部已发生记录聚合，不能把两者拼成一次事件日期。
        peak_keys = {"history_peak_year", "history_peak_month"}.intersection(history)
        total_key = "history_total_events_10y"
        zero_classified = history.get(total_key) in (0, "0", "0.0")
        labels = {
            "history_dominant_hazard": ("已识别灾种中最常见的是", ""),
            total_key: ("普查期内灾种明确的已发生事件共", "起"),
            "history_peak_month": ("记录最多的月份为", ""),
            "history_peak_year": ("记录最多的年份为", ""),
            "history_potential_sites_10y": ("另有隐患点", "处"),
            "history_glc_landslides": ("NASA 全球滑坡目录另收录", "起"),
            **{f"history_{key}_events_10y": (name, "起") for key, name in HAZARD_CN.items()},
        }
        phrases = []
        for key, (label, unit) in labels.items():
            if zero_classified and (key in peak_keys or key == "history_dominant_hazard"):
                continue
            value = history.get(key)
            if key in history and (value is None or (isinstance(value, str) and not value.strip())):
                phrases.append(f"{label}缺测")
            elif value is not None:
                rendered = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
                phrases.append(f"{label}{rendered}{unit}")
        facts = "，".join(phrases) or "暂无可解读的统计项"
        note = "公路沿线台账仅覆盖普查路段，历史统计仅供参考，不据此抬升风险等级。"
        if peak_keys and all(sources.get(key) == "sciencedb-road-census" for key in peak_keys | {total_key}):
            note = "年份和月份统计包含灾种未明确的已发生记录。" + note
            if zero_classified:
                note = "已识别事件为 0 起，不能据此断定没有发生灾害或推断时间规律。" + note
        elif peak_keys and zero_classified:
            note = "原始画像有年月峰值，统计口径待核实，暂不推断时间规律。" + note
        return ActionResult(
            data={
                "region_code": wanted,
                "found": True,
                "history": history,
                "history_sources": sources,
                "note": note,
                "facts": facts,
            },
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
        read = getattr(self._store, "read_chain_runs", None)
        if read:
            items = await read(**params.model_dump(exclude_none=True))
        else:
            if params.source or params.since or params.until or params.hazard_type:
                raise ActionError("E_ACTION_UNAVAILABLE", "当前链路读视图不支持这些筛选条件。")
            rows = self._chains.snapshot() if params.region_code else self._chains.latest(params.limit)
            items = []
            for entry in reversed(rows):
                row = entry.as_dict()
                if params.region_code and (row.get("risk") or {}).get("region_code") != params.region_code:
                    continue
                items.append(row)
                if len(items) == params.limit:
                    break
        # 仅传列表所需字段，不把原始模型凭证和整套阶段产物写进浏览器历史。
        summary = [
            {
                **{key: row.get(key) for key in ("trace_id", "event_id", "ok", "acted", "warning_id", "finished_at", "degradations")},
                "scope": chain_source(row),
                "risk": {key: (row.get("risk") or {}).get(key) for key in ("hazard_type", "region_code", "risk_level")},
            }
            for row in items
        ]
        return _listed(summary, "条链路", params=params)


class ChainExplain(Action):
    spec = ActionSpec(
        name="chain.explain",
        title="解释一条链路（认知镜像）",
        domain=ActionDomain.QUERY,
        required_role=OperatorRole.DUTY,
        params=ChainExplainParams,
        example="链路追踪 trc_0123456789abcdef 每段耗时",
    )

    def __init__(self, store: Any, datasets: _DutyEvidence | None = None) -> None:
        self._store = store
        self._datasets = datasets

    async def resolve(self, params: BaseModel, ctx: ActionContext) -> ResolvedTargets:
        assert isinstance(params, ChainExplainParams)
        wanted = str(params.trace_id or params.event_id)
        return ResolvedTargets(items=(TargetRef("chain", wanted),))

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, ChainExplainParams)
        wanted = str(params.trace_id or params.event_id)
        chain = await _lookup_chain(self._store, wanted, event_id=params.event_id)
        evidence = await _lineage(self._datasets, trace=params.trace_id, event=params.event_id)
        links = evidence.get("lineage", {}).get("links", [])
        if len(links) > 1:
            return ActionResult(
                data={"trace_id": wanted, "found": False, "note": "该标识匹配多条记录，请同时指定链路和事件编号。", **evidence},
            )
        if chain is None and links and links[0]["source_scope"] == "replay":
            if replay := _archive_answer(evidence):
                return replay
            chain = links[0]
        if chain is None:
            if evidence.get("lineage", {}).get("state") == "unavailable":
                return ActionResult(data=evidence, summary="处置链未命中，历史回放台账暂不可查，请稍后重试。")
            return ActionResult(data={"trace_id": wanted, "found": False, "note": "未查到该处置链，请核对链路或事件编号"})
        facts = f"{_context_label(chain)} · " + (narrate_chain(chain) or "该链路未登记阶段详情") + _receipt_text(evidence)
        risk = chain.get("risk") or {}
        return ActionResult(
            data={
                "trace_id": chain.get("trace_id") or wanted,
                "event_id": chain.get("event_id"),
                "warning_id": chain.get("warning_id"),
                "task_unit_ids": chain.get("task_units") or chain.get("task_unit_ids") or [],
                **evidence,
                "scope": chain_source(chain),
                "hazard_type": risk.get("hazard_type"),
                "region_code": risk.get("region_code"),
                "found": True,
                "facts": facts,
                "text": facts,
                **_duty_brief(_context_label(chain), chain, evidence),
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
        scoped = getattr(self._store, "load_scoped_tasks", None)
        scopes = {}
        if scoped:
            pairs = await scoped(**params.model_dump(exclude_none=True))
            rows = [unit for unit, _ in pairs]
            scopes = {unit.task_unit_id: scope for unit, scope in pairs}
        else:
            if params.source or params.since or params.until or params.hazard_type:
                raise ActionError("E_ACTION_UNAVAILABLE", "当前任务读视图不支持这些筛选条件。")
            read = getattr(self._store, "load_task_units", None)
            rows = (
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
        if scoped:
            for item in items:
                item["scope"] = scopes.get(item["task_unit_id"], "unverified")
        else:
            await _attach_scope(self._store, items)
        return _listed(items, "个任务单元", params=params)


class TaskGet(Action):
    spec = ActionSpec(
        name="task.get",
        title="查看任务单元详情",
        domain=ActionDomain.TASK,
        required_role=OperatorRole.DUTY,
        params=TaskGetParams,
        example="查看任务单元 stu_0123456789abcdef 的详情",
    )

    def __init__(self, tasks: Any, store: Any = None, datasets: _DutyEvidence | None = None) -> None:
        self._tasks = tasks
        self._store = store
        self._datasets = datasets

    async def resolve(self, params: BaseModel, ctx: ActionContext) -> ResolvedTargets:
        assert isinstance(params, TaskGetParams)
        return ResolvedTargets(items=(TargetRef("task", params.task_unit_id),))

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, TaskGetParams)
        unit = self._tasks.get(params.task_unit_id)
        scoped = getattr(self._store, "load_scoped_tasks", None)
        if scoped:
            pairs = await scoped(task_id=params.task_unit_id, limit=1)
            if pairs:
                unit = pairs[0][0]
        elif unit is None and hasattr(self._store, "load_task_units"):
            units = await self._store.load_task_units(task_id=params.task_unit_id, limit=1)
            unit = units[0] if units else None
        dumped = None if unit is None else unit.model_dump(mode="json")
        if dumped and scoped and pairs:
            dumped["scope"] = pairs[0][1]
        elif dumped:
            await _attach_scope(self._store, [dumped])
        evidence = await _lineage(self._datasets, task=params.task_unit_id)
        if dumped is None:
            if replay := _archive_answer(evidence, task=params.task_unit_id):
                return replay
            if evidence.get("lineage", {}).get("state") == "unavailable":
                return ActionResult(data=evidence, summary="未查到在案任务，历史回放台账暂不可查，请稍后重试。")
        return ActionResult(
            data={"task": dumped, **evidence},
            summary="未找到该任务单元" if dumped is None else str(dumped.get("objective", "")) + _receipt_text(evidence),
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

    def __init__(
        self,
        stations: Any,
        references: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None,
        directory: Callable[..., Awaitable[tuple[list[dict], list[dict]] | None]] | None = None,
        rain_reader: Callable[..., Awaitable[dict]] | None = None,
    ) -> None:
        self._stations = stations
        self._references = references
        self._directory = directory
        self._rain_reader = rain_reader

    async def execute(self, targets: ResolvedTargets, params: BaseModel, ctx: ActionContext) -> ActionResult:
        assert isinstance(params, StationListParams)
        if window := ctx.rain_window:
            if not self._rain_reader or params.region_code != window.region:
                raise ActionError("E_RAIN_UNAVAILABLE", "无法核实该区划的降水档案。")
            try:
                rain = await self._rain_reader(window, usage=ctx.rain_usage)
            except EvidenceMismatch as exc:
                raise ActionError("E_RAIN_MISMATCH", "降水记录、时间或批次不匹配。") from exc
            return ActionResult(data={"rain": rain, "rain_refs": rain.pop("refs", [])}, summary="已读取县域历史降水档案。")
        combined = await self._directory(region=params.region_code, limit=params.limit) if self._directory else None
        if combined is not None:
            rows, references = combined
        else:
            rows = await self._stations.list_stations(region_code=params.region_code, limit=params.limit)
            references = await self._references(region=params.region_code, limit=params.limit) if not rows and self._references else []
        items = [dict(row) for row in rows]
        if not items and references:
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
        samples = [m for name, m in metrics.items() if name != "collaboration" and isinstance(m, dict) and m.get("count")]
        measured = [m for m in samples if m.get("breaches") is not None]
        if not samples:
            summary = "尚无时延样本，暂时无法判断是否达标。"
        elif not measured:
            summary = "当前指标没有超时统计，暂时无法判断是否达标。"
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
