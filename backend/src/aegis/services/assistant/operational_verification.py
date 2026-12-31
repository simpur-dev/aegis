"""Read-only duty and precipitation decisions. A plan lives for exactly one authorised turn."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from aegis.config import Settings
from aegis.domain.chain import STAGE_ORDER
from aegis.integrations.dataset_catalog import digest
from aegis.integrations.dataset_lineage import OUTCOMES
from aegis.integrations.rain_evidence import RainWindow
from aegis.services.assistant.dependencies import inspect_receipts
from aegis.services.assistant.query_scope import ledger_label, ledger_region
from aegis.services.assistant.verification import Decision, stop

_BJ = ZoneInfo("Asia/Shanghai")
_IDS = {
    "wrn": ("warning.explain", "warning_id"),
    "trc": ("chain.explain", "trace_id"),
    "evt": ("chain.explain", "event_id"),
    "stu": ("task.get", "task_unit_id"),
}
_PERIOD = re.compile(r"(?<!\d)(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})(?!\d)日?(?:[ T]*(\d{1,2})(?::00|时|点)(?!\d))?")
_GRID = re.compile(r"第?\s*(\d{1,3})\s*行\s*第?\s*(\d{1,3})\s*列")
_HINT = (
    "请指定一个地区和明确的降水时段，例如「降水查证 八宿县 2022-09-01 日累计」或「降水查证 定结县 2026-11-19 08:00 小时累计 北京时间」。"
)


@dataclass(frozen=True)
class Request:
    action: str
    args: dict
    window: RainWindow | None = None
    clarify: str = ""
    usage: bool = False
    place: str = ""


def parse_request(text: str, region_code: str | None, settings: Settings) -> Request | None:
    if not re.search("查证|核查|核对|查验|溯源", text):
        return None
    ids = re.findall(r"(?<![a-zA-Z0-9_])(?:wrn|trc|evt|stu)_[a-zA-Z0-9_-]+", text)
    if ids or "值班查证" in text:
        if len(ids) != 1 or not re.fullmatch(r"(?:wrn_[0-9a-f]{6,24}|(?:trc|stu)_[0-9a-f]{16}|evt_[0-9a-f]{12})", ids[0]):
            return Request("", {}, clarify="请提供一条完整的预警、链路、事件或任务编号。")
        if re.search(r"并查询|并查证|并执行|同时查询|run_|降水查证|科研查证", text):
            return Request("", {}, clarify="请分开查证每条业务记录，本轮未执行其他操作。")
        action, key = _IDS[ids[0][:3]]
        return Request(action, {key: ids[0]})
    if not re.search("雨量|降水|降雨", text):
        return None
    try:
        window = parse_window(text, region_code, settings)
    except (ValueError, OverflowError) as exc:
        return Request("", {}, clarify=_HINT if not isinstance(exc, ScopeError) else str(exc))
    return Request(
        "station.list",
        {"region_code": window.region},
        window,
        usage=bool(re.search("智能体|用过|使用|回放链路", text)),
        place=ledger_label(window.region, settings),
    )


class ScopeError(ValueError):
    pass


def parse_window(text: str, default: str | None, settings: Settings) -> RainWindow:
    hourly = bool(re.search("小时|逐时", text))
    grid = _GRID.findall(text)
    matches = list(_PERIOD.finditer(text))
    if not 1 <= len(matches) <= 2 or len(grid) > 1 or (hourly and (grid or re.search("日累计|逐日|日雨量", text))):
        raise ScopeError(_HINT)
    if len(matches) == 2 and not re.fullmatch(r"\s*(?:到|至|~|—|～)\s*", text[matches[0].end() : matches[1].start()]):
        raise ScopeError("请用「至」连接同一口径的起止日期或整点。")
    if re.search("UTC", text, re.I) and (not hourly or "北京" in text or re.search(r"UTC\s*[+-]", text, re.I)):
        raise ScopeError("日降水按北京时间 20 时截止，小时降水请指定北京时间或 UTC。")
    if any(bool(m[4]) != hourly for m in matches) or re.search(r"[:：]\d{2}(?!\d)", _PERIOD.sub("", text)):
        raise ScopeError(_HINT)
    zulu = re.search(r":00Z\b|:00Z(?=[\u4e00-\u9fff])", text, re.I)
    if zulu and "北京" in text:
        raise ScopeError(_HINT)
    zone = UTC if "UTC" in text.upper() or zulu else _BJ
    ends = [datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 20), tzinfo=zone).astimezone(UTC) for m in matches]
    span = int((ends[-1] - ends[0]).total_seconds() / (3600 if hourly else 86400)) + 1
    remainder = _GRID.sub("", _PERIOD.sub("", text))
    codes = re.findall(r"(?<!\d)\d{6}(?!\d)", remainder)
    if len(codes) > 1 or re.search(
        r"\d|最近|今天|昨天|同时|另外|其他|排除|科研|预警|任务|和|以及|或者|并查", re.sub(r"\d{6}", "", remainder)
    ):
        raise ScopeError(_HINT)
    if grid or "吉隆" in remainder or "格网" in remainder:
        if not grid or (codes and codes != ["540234"]) or not ("吉隆" in remainder or codes) or re.search("八宿|定结|巴宜|波密", remainder):
            raise ScopeError("吉隆日降水格网须明确格点，例如「降水查证 吉隆 2024-01-01 第1行第1列」，行列从 1 开始。")
        return RainWindow(dataset="precip-grid", region="540234", end=ends[-1], count=span, row=int(grid[0][0]), column=int(grid[0][1]))
    try:
        region = ledger_region(remainder, codes[0] if codes else None, default, settings)
    except ValueError as exc:
        raise ScopeError(str(exc)) from exc
    if not region:
        raise ScopeError(_HINT)
    return RainWindow(dataset="precip-hourly" if hourly else "precip-daily", region=region, end=ends[-1], count=span)


def rain_decision(window: RainWindow, frame: dict, place: str = "") -> Decision:
    rain = frame["rain"]
    if rain["dataset_id"] != window.dataset:
        raise ValueError
    if rain["state"] == "not_imported":
        return stop("not_imported", "所选降水档案尚无可查询的入库版本，无法核实读数。")
    if rain["window"] != window.model_dump(mode="json") or rain["fingerprint"] != digest(
        {k: v for k, v in rain.items() if k != "fingerprint"}
    ):
        raise ValueError
    zone = UTC if window.hourly else _BJ
    fmt = "%Y-%m-%d %H:%M"
    end = window.end.astimezone(zone)
    start = end - window.interval * window.count
    interval = "小时" if window.hourly else "日"
    location = f"吉隆格网第 {window.row} 行第 {window.column} 列" if window.row else f"{place or window.region}代表点"
    text = f"{location} · {interval}累计 · {'UTC' if window.hourly else '北京时间'}\n{start:{fmt}} 至 {end:{fmt}}"
    if window.hourly:
        text += f"\n北京时间 {start.astimezone(_BJ):{fmt}} 至 {end.astimezone(_BJ):{fmt}}"
    state = rain["state"]
    if state == "empty":
        return stop("empty", text + "。该时段没有对应记录，不能判断是否降水。")
    if state in ("missing", "gap"):
        note = f"有效 {rain['valid']} 条，缺测 {rain['missing']} 条，无记录 {rain['absent']} 个时段。无法给出完整累计量。"
    elif state == "ok" and rain["unit"] == "mm" and rain["valid"] == window.count:
        note = f"累计 {rain['value']:g} mm" + ("，无降水。" if rain["value"] == 0 else "。")
    else:
        raise ValueError
    source = "Open-Meteo" if window.hourly else "CHM_PRE V2"
    return Decision(
        state if state != "ok" else "zero" if rain["value"] == 0 else "rain",
        ("quality", "batch") if state != "ok" else ("batch",),
        "verified" if state == "ok" else "partial",
        f"{text}\n{note}\n{source} 历史资料，非现场实时读数。",
    )


def origin(frame: dict) -> tuple[dict, str]:
    report = frame.get("lineage") or {}
    if report.get("state") == "unavailable":
        return {}, "unavailable"
    if frame.get("found") is False or (frame["action"] == "task.get" and not frame.get("task")):
        return {}, "absent"
    if len(report.get("links", [])) != 1:
        return {}, "unverified"
    link = report["links"][0]
    task = frame.get("task") or {}
    scope = frame.get("scope") or task.get("scope")
    if (
        scope not in {"drill", "field", "replay"}
        or link.get("source_scope") != scope
        or not link.get("event_id")
        or not link.get("trace_id")
    ):
        return {}, "unverified"
    if task and (task["task_unit_id"] not in link["task_unit_ids"] or task.get("event_id") != link["event_id"]):
        raise ValueError
    if not task and (
        any(frame.get(k) != link.get(k) for k in ("warning_id", "event_id", "trace_id"))
        or set(frame.get("task_unit_ids", [])) != set(link["task_unit_ids"])
    ):
        raise ValueError
    return link, scope


def duties(frame: dict, link: dict, scope: str) -> Decision:
    receipts, _ = inspect_receipts(frame, None)
    report = frame["lineage"]
    if scope == "replay" and (archive := link.get("archive")):
        if archive.get("published") is not False or not link.get("warning_id"):
            raise ValueError
        return Decision(
            "draft",
            ("archive",),
            "verified",
            f"历史回放 · {archive['event_date']} · {archive['record_id']}\n"
            f"草稿未发布。{len(link['task_unit_ids'])} 项是推演任务，未据此派单。",
            tuple(receipts),
        )
    if scope == "replay":
        return Decision("replay", ("batch",), "verified", "历史数据回放，仅核对已登记的处理批次，不推断现场派单。", tuple(receipts))
    if scope == "drill" and not link.get("drill_source"):
        return stop("source_gap", "演练已登记，历史原件或处理批次尚未核实，不能认定为现场记录。")
    stages = link["stages"]
    if tuple(s["name"] for s in stages) != tuple(STAGE_ORDER):
        raise ValueError
    labels = []
    for stage, name in zip(stages, ("感知", "研判", "计划", "执行", "反馈"), strict=True):
        indexes = stage["receipt_indexes"]
        if not stage["recorded"] or not stage["ok"] or not indexes:
            return stop("stage_gap", f"{name}环节缺少成功回执，不能确认五段全部完成。")
        usages = set()
        for index in indexes:
            row = report["items"][index]
            if index < 0 or row["stage"] != stage["name"] or row["usage"] in ("failed", "unverified"):
                raise ValueError
            usages.add(OUTCOMES[row["usage"]])
        labels.append(name + " · " + "、".join(sorted(usages)))
    check = frame.get("duty_check") or {}
    if check.get("state") != "ready" or check["open"] + check["closed"] != len(link["task_unit_ids"]) or check["unknown"]:
        return stop("tasks_gap", check.get("summary") or "未结任务台账暂不可核实。")
    if len(check["tasks"]) != check["open"] or not all(t["task_unit_id"] in link["task_unit_ids"] for t in check["tasks"]):
        raise ValueError
    detail = "现场记录"
    if scope == "drill":
        source = link["drill_source"]
        batch = next(b for b in receipts if b["batch_id"] == source["batch_id"])
        if batch["operation"] != "clean" or batch["version"] != source["version"]:
            raise ValueError
        tool = next(s["tool"] for s in batch["steps"] if s["id"] == "transform")
        batch["origin_warning"] = link["warning_id"]
        batch["focus"] = "transform"
        receipts.remove(batch)
        receipts.insert(0, batch)
        detail = (
            f"历史资料演练 · {source['event_date']} · {source['record_id']}，未对外发布。\n"
            f"原件第 {source['csv_record']} 条，清洗函数 {tool}。"
        )
    return Decision(
        "drill" if scope == "drill" else "field",
        ("tasks", "stages", "batch"),
        "verified",
        f"{detail}\n未结 {check['open']} 项，已关闭 {check['closed']} 项。\n" + "，".join(labels) + "。",
        tuple(receipts),
    )


@dataclass
class OperationalPlan:
    request: Request
    scope_id: str
    started: float = field(default_factory=time.monotonic)
    attempts: int = 0
    step: int = 0
    _anchor: str = ""
    _rain: dict | None = None
    _readout: str = ""
    _pending: Request | None = None
    _used: bool = False
    _closed: bool = False

    def take(self, scope: str) -> Request:
        if scope != self.scope_id or self._closed or self._used or self.step >= 3 or self.request.clarify:
            raise ValueError("stale plan")
        self.step += 1
        self._used = True
        self._pending = self._pending or self.request
        return self._pending

    def resolve(self, scope: str, frame: dict) -> Decision:
        if self._closed or not self._used or not self._pending or scope != self.scope_id:
            raise ValueError("stale result")
        request = self._pending
        self._closed = True
        try:
            if frame["action"] != request.action:
                raise ValueError
            if request.window:
                decision = rain_decision(request.window, frame, request.place)
                if not request.usage or decision.state != "verified":
                    return decision
                refs = frame.pop("rain_refs", [])
                if len(refs) != 1:
                    note = "有多个关联回放，请指定链路编号。" if refs else "没有可唯一核实的感知回执。"
                    return Decision("no_replay", ("stop",), "partial", decision.text + "\n" + note)
                ref = refs[0]
                if not re.fullmatch("trc_[a-f0-9]{16}", ref["trace_id"]) or not re.fullmatch("evt_[a-f0-9]{12}", ref["event_id"]):
                    raise ValueError
                self._readout = decision.text
                self._rain = frame["rain"]
                self._pending = Request("chain.explain", {k: ref[k] for k in ("trace_id", "event_id")})
                self._closed = self._used = False
                return Decision("sample_bound", ("rain_chain",), text=decision.text)
            link, source = origin(frame)
            if not link:
                if source == "absent":
                    return stop("absent", "没有查到指定记录，请核对编号。")
                if source == "unavailable":
                    return stop("unavailable", "原始回执台账暂不可查，请稍后重试。")
                return stop("unverified", "来源待核实。已停止查证，不能判断是否派单或触达。")
            for key, value in request.args.items():
                if (frame.get("task") or {}).get(key, link.get(key)) != value:
                    raise ValueError
            if self._rain is not None:
                sample = self._rain["samples"][0]
                if source != "replay" or link.get("archive"):
                    raise ValueError
                receipts, _ = inspect_receipts(frame, None)
                [match] = [
                    r
                    for r in frame["lineage"]["items"]
                    if r["dataset_id"] == self._rain["dataset_id"]
                    and r["version"] == self._rain["version"]
                    and r["record_ids"] == [sample["record_id"]]
                    and r["stage"] == "perceive"
                    and self._rain["batch_id"] in r["batch_refs"]
                    and r["usage"] == "answered"
                    and r["agent"]
                ]
                if not any(r["operation"] == "replay" and r["batch_id"] == match["batch_id"] for r in receipts):
                    raise ValueError
                return Decision(
                    "rain_chain",
                    ("batch",),
                    "verified",
                    self._readout + f"\n历史回放的感知智能体 {match['agent']} 已答复。其他环节以各自回执为准。",
                    tuple(receipts),
                )
            # Bind the three business IDs, task set and exact provenance; an event ID alone is insufficient.
            anchor = digest(
                [
                    source,
                    link["trace_id"],
                    link["event_id"],
                    link.get("warning_id"),
                    sorted(link["task_unit_ids"]),
                    link.get("drill_source"),
                    sorted((b["dataset_id"], b["version"], b["batch_id"]) for b in frame["lineage"]["batches"]),
                ]
            )
            if self._anchor and anchor != self._anchor:
                raise ValueError
            self._anchor = anchor
            if source == "replay" or self.step == 3 or (request.action == "warning.explain" and self.step > 1):
                return duties(frame, link, source)
            if not link.get("warning_id"):
                return stop("no_warning", "链路没有关联的在案预警，不能据此判断派单。")
            if source == "drill" and not link.get("drill_source"):
                return stop("source_gap", "仅能确认演练，历史原件或版本尚未核实。")
            if request.action == "chain.explain":
                self._pending = Request("warning.explain", {"warning_id": link["warning_id"]})
                decision = Decision("chain_bound", ("tasks",))
            else:
                self._pending = Request("chain.explain", {k: link[k] for k in ("trace_id", "event_id")})
                decision = Decision("source_bound", ("chain",))
            self._closed = False
            self._used = False
            return decision
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, StopIteration):
            return stop("mismatch", "记录标识、数据版本或回执不完整，已停止关联。")
