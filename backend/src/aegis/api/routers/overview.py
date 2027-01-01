"""Bounded, independently recoverable read sections for the duty overview."""

from __future__ import annotations

import asyncio
import heapq
import logging
import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Generic, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field

from aegis.api.deps import get_container
from aegis.api.routers.operators import OperatorHeader, require_operator
from aegis.container import PlatformContainer
from aegis.domain.enums import HazardType, RiskLevel
from aegis.domain.messages import DELIVERED_STATUSES, DeliveryAttempt, TelemetryReading, WarningRecord, parse_iso, utc_now
from aegis.domain.operator import OperatorRole
from aegis.domain.overview_source import OVERVIEW_SOURCES, OverviewSource, WaitingRef, chain_source
from aegis.services.alerting.service import AlertUnavailableError
from aegis.services.overview_brief import RegionBrief, UnknownRegionError, region_brief
from aegis.services.overview_regions import RegionDirectory, region_directory

_RISK_WINDOW = 20
_STATION_LIMIT = 20
_WARNING_LIMIT = 8
_WARNING_REGION_LIMIT = 20
_FEATURE_LIMIT = 200
_METRIC_LIMIT = 20
_INBOX_PREVIEW_LIMIT = 5
_SOURCE_TIMEOUT_SECONDS = 3
_T = TypeVar("_T")
_REGION_CODE = re.compile(r"[0-9A-Z]{6,24}")
log = logging.getLogger(__name__)


class Section(BaseModel, Generic[_T]):
    status: Literal["ready", "empty", "unavailable"]
    as_of: datetime | None
    data: _T | None
    reason: str | None = None


class Scope(BaseModel):
    region_code: str | None
    station_id: str | None
    metric: str | None
    risk_window: int = _RISK_WINDOW


class AlertSummary(BaseModel):
    urgent_count: int
    urgent_drill_count: int
    source_counts: dict[OverviewSource, int]
    field_level: RiskLevel | None


class WorkflowSummary(BaseModel):
    waiting_count: int
    source_counts: dict[OverviewSource, int]


class InboxItem(BaseModel):
    id: str
    title: str
    source: OverviewSource
    created_at: datetime
    status: str
    region_code: str | None = None
    level: RiskLevel | None = None
    workflow_id: str | None = None


class InboxPreview(BaseModel):
    total: int
    items: list[InboxItem]


class Assignment(BaseModel):
    warning_id: str
    title: str
    source: OverviewSource
    amount: int
    updated_at: datetime


class AssignmentSummary(BaseModel):
    operator_id: str
    source_counts: dict[OverviewSource, int]
    items: list[Assignment]


class InboxSummary(BaseModel):
    alerts: Section[AlertSummary]
    workflows: Section[WorkflowSummary]
    assignments: Section[AssignmentSummary] | None = None


class RegionRisk(BaseModel):
    region_code: str
    hazard_type: HazardType
    risk_level: RiskLevel
    confidence: float
    assessed_at: str
    is_mock: bool
    disclaimer: str
    degraded: bool
    trace_id: str
    warning_id: str | None
    rationale: str = ""


class RiskSummary(BaseModel):
    items: list[RegionRisk]
    drill_items: list[RegionRisk]
    field_regions_assessed: int
    unverified_regions: int
    selected: RegionRisk | None = None


class StationSummary(BaseModel):
    station_id: str
    name_zh: str | None = None
    region_code: str | None = None
    hazard_focus: list[str] = Field(default_factory=list)
    elevation_m: float | None = None
    lon: float | None = None
    lat: float | None = None
    geom: str | None = None

    @property
    def located(self) -> bool:
        return (
            self.lon is not None
            and self.lat is not None
            and -180 <= self.lon <= 180
            and -90 <= self.lat <= 90
            and (self.lon != 0 or self.lat != 0)
        )


class OverviewReading(BaseModel):
    station_id: str
    region_code: str
    metric: str
    value: float | None
    unit: str
    observed_at: datetime
    ingested_at: datetime | None
    source: str
    quality_flag: str

    @classmethod
    def from_reading(cls, reading: TelemetryReading) -> OverviewReading:
        observed_at = _moment(reading.observed_at)
        if observed_at is None:
            raise ValueError("观测时间无效")
        return cls(
            station_id=reading.station_id,
            region_code=reading.region_code,
            metric=reading.metric,
            value=None if reading.quality_flag == "missing" else reading.value,
            unit=_text(reading.unit, 32),
            observed_at=observed_at,
            ingested_at=_moment(reading.ingested_at),
            source=_text(reading.source, 80),
            quality_flag=reading.quality_flag,
        )


class MonitorSummary(BaseModel):
    stations: list[StationSummary]
    readings: list[OverviewReading]
    unlocated_count: int
    stations_truncated: bool
    metrics: list[str]
    selected_station_status: Literal["outside_scope", "not_found", "selected"] | None


class ReachSummary(BaseModel):
    attempts: int
    delivered: int
    failed: int
    pending: int
    audience_count: int = Field(serialization_alias="audienceCount")
    delivered_channels: list[str] = Field(serialization_alias="deliveredChannels")
    degraded: bool


class WarningPreview(BaseModel):
    warning_id: str
    event_id: str
    trace_id: str
    hazard_type: str
    region_codes: list[str]
    risk_level: RiskLevel
    title_zh: str
    body_zh: str
    audiences: list[str]
    channels: list[str]
    translation_pending: bool
    generated_at: str
    released_at: str | None
    deliveries: list[DeliveryAttempt]
    deliveries_truncated: bool
    reach_summary: ReachSummary
    status: str
    source_scope: OverviewSource = "unverified"
    revoked_at: str | None = None


class WarningSummary(BaseModel):
    items: list[WarningPreview]
    truncated: bool
    selected_status: Literal["outside_scope", "not_found", "selected"] | None = None


class MapFeature(BaseModel):
    kind: Literal["station", "region", "warning"]
    id: str
    region_code: str | None
    lon: float | None = None
    lat: float | None = None


class MapSummary(BaseModel):
    features: list[MapFeature]
    feature_limit: int = _FEATURE_LIMIT
    truncated: bool
    warnings: Section[WarningSummary]


class OverviewSnapshot(BaseModel):
    scope: Scope
    generated_at: datetime
    inbox: Section[InboxSummary] | None
    risk: Section[RiskSummary]
    monitoring: Section[MonitorSummary]
    map: Section[MapSummary]


def _text(value: str, byte_limit: int) -> str:
    output: list[str] = []
    size = 0
    for char in value[:byte_limit]:
        char = char if char.isprintable() else " "
        size += 2 if char in {'"', "\\"} else len(char.encode("utf-8"))
        if size > byte_limit:
            break
        output.append(char)
    return "".join(output)


def _identifier(value: str, byte_limit: int = 128) -> bool:
    return bool(value) and len(value) <= byte_limit and _text(value, byte_limit) == value


def _moment(value: str) -> datetime | None:
    try:
        moment = parse_iso(value)
    except (ValueError, TypeError):
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


async def _section(name: str, as_of: datetime, source: Callable[[], Awaitable[tuple[_T, bool]]]) -> Section[_T]:
    try:
        async with asyncio.timeout(_SOURCE_TIMEOUT_SECONDS):
            result, has_data = await source()
        return Section[_T](status="ready" if has_data else "empty", as_of=as_of, data=result)
    except AlertUnavailableError:
        reason = "告警台账未装配"
    except TimeoutError:
        reason = "数据源响应超时"
        log.warning("态势总览数据源超时", extra={"source": name})
    except Exception:
        reason = "数据源暂不可读取"
        log.exception("态势总览数据源读取失败", extra={"source": name})
    return Section[_T](status="unavailable", as_of=None, data=None, reason=reason)


def _source_counts() -> dict[OverviewSource, int]:
    return dict.fromkeys(OVERVIEW_SOURCES, 0)


async def _alert_inbox(
    ctn: PlatformContainer,
    as_of: datetime,
    source: OverviewSource | None = None,
) -> tuple[AlertSummary, list[InboxItem]]:
    if ctn.alerts is None:
        raise AlertUnavailableError("告警台账未装配")
    summary = await ctn.store.urgent_inbox(as_of, source=source, limit=_INBOX_PREVIEW_LIMIT if source else 0)
    counts = summary.counts
    items = [
        InboxItem(
            id=row["warning_id"],
            title=_text(row["title"], 144) or f"区划 {row['region_code']} 告警",
            source=row["source"],
            created_at=row["created_at"],
            level=row["level"],
            region_code=row["region_code"],
            status=row["status"],
        )
        for row in summary.items
    ]
    return AlertSummary(
        urgent_count=sum(counts.values()),
        urgent_drill_count=counts["drill"],
        source_counts=counts,
        field_level=RiskLevel(summary.field_level) if summary.field_level is not None else None,
    ), items


async def _alerts(ctn: PlatformContainer, as_of: datetime) -> tuple[AlertSummary, bool]:
    summary, _ = await _alert_inbox(ctn, as_of)
    return summary, summary.urgent_count > 0


async def _workflow_inbox(
    ctn: PlatformContainer,
    source: OverviewSource | None = None,
) -> tuple[dict[OverviewSource, int], list[InboxItem]]:
    rows = ctn.workflow.waiting_overview()
    if source is None:
        return await ctn.store.waiting_counts(Counter(WaitingRef.from_row(row) for row in rows)), []
    chains = await ctn.store.overview_chains(list(dict.fromkeys(row["trace_id"] for row in rows)))
    counts = _source_counts()
    items: list[InboxItem] = []
    matches = []
    for row in rows:
        item_source = WaitingRef.from_row(row).source(chains)
        counts[item_source] += 1
        if source == item_source:
            matches.append(row)
    for row in heapq.nlargest(_INBOX_PREVIEW_LIMIT, matches, key=lambda item: (item["created_at"], item["instance_id"])):
        payload = row["payload"]
        note = str(payload.get("note") or "").removeprefix("【演练】").strip()
        region = str(payload.get("region_code") or "")
        items.append(
            InboxItem(
                id=row["instance_id"],
                workflow_id=row["workflow_id"],
                title=_text(note or ctn.workflow.waiting_title(row["instance_id"]), 144),
                source=source,
                created_at=row["created_at"],
                status="waiting",
                region_code=region if _REGION_CODE.fullmatch(region) else None,
            )
        )
    return counts, items


async def _workflows(ctn: PlatformContainer) -> tuple[WorkflowSummary, bool]:
    counts, _ = await _workflow_inbox(ctn)
    count = sum(counts.values())
    return WorkflowSummary(waiting_count=count, source_counts=counts), count > 0


async def _assigned(ctn: PlatformContainer, as_of: datetime, seat: str | None) -> Section[AssignmentSummary] | None:
    if not seat:
        return None

    async def read() -> tuple[AssignmentSummary, bool]:
        if not ctn.operators or not ctn.operators.available:
            raise RuntimeError("席位台账不可用")
        operator = await require_operator(ctn.operators, seat, role=OperatorRole.DUTY)
        rows = await ctn.store.overview_assignments(operator.operator_id, _INBOX_PREVIEW_LIMIT)
        counts = _source_counts()
        items = []
        for row in rows:
            source = row["scope"]
            counts[source] = row["total"]
            items.append(
                Assignment(
                    warning_id=row["warning_id"],
                    source=source,
                    amount=row["amount"],
                    updated_at=row["updated_at"],
                    title=_text(row["title"] or row["warning_id"], 128),
                )
            )
        return AssignmentSummary(operator_id=operator.operator_id, source_counts=counts, items=items), bool(items)

    return await _section("assignments", as_of, read)


async def _inbox(ctn: PlatformContainer, as_of: datetime, include: bool, seat: str | None = None) -> Section[InboxSummary] | None:
    if not include:
        return None
    alerts, workflows, assigned = await asyncio.gather(
        _section("alerts", as_of, lambda: _alerts(ctn, as_of)),
        _section("workflows", as_of, lambda: _workflows(ctn)),
        _assigned(ctn, as_of, seat),
    )
    status: Literal["ready", "empty", "unavailable"] = "empty"
    if alerts.status == "ready" or workflows.status == "ready" or (assigned and assigned.status == "ready"):
        status = "ready"
    if alerts.status == "unavailable" and workflows.status == "unavailable" and (not assigned or assigned.status == "unavailable"):
        status = "unavailable"
    return Section[InboxSummary](
        status=status,
        as_of=as_of if status != "unavailable" else None,
        data=InboxSummary(alerts=alerts, workflows=workflows, assignments=assigned),
    )


async def _risk(ctn: PlatformContainer, region_code: str | None) -> tuple[RiskSummary, bool]:
    latest: dict[str, dict[str, RegionRisk]] = {"field": {}, "drill": {}}
    unverified: set[str] = set()
    for run in await ctn.store.recent_risks(region_code=region_code, limit=_RISK_WINDOW):
        verdict = run["risk"]
        region = str(verdict.get("region_code") or "")
        trace = run["trace_id"]
        scope = run["scope"]
        if not _REGION_CODE.fullmatch(region) or not _identifier(trace):
            continue
        if scope == "unverified":
            unverified.add(region)
            continue
        if region in latest[scope]:
            continue
        warning = run["warning_id"]
        latest[scope][region] = RegionRisk(
            region_code=region,
            hazard_type=verdict["hazard_type"],
            risk_level=verdict["risk_level"],
            confidence=round(verdict["confidence"], 4),
            assessed_at=_text(verdict["assessed_at"], 48),
            is_mock=scope == "drill",
            disclaimer=_text((verdict.get("data_provenance") or {}).get("disclaimer", ""), 180),
            degraded=bool(run["degradations"]),
            trace_id=trace,
            warning_id=warning if warning and _identifier(warning) else None,
            rationale=_text(str(verdict.get("rationale") or ""), 160),
        )
    items, drill_items = (
        sorted(
            (item for item in scope.values() if item.risk_level < RiskLevel.NONE),
            key=lambda item: (item.risk_level, -item.confidence, item.region_code),
        )
        for scope in latest.values()
    )
    return RiskSummary(
        items=items,
        drill_items=drill_items,
        field_regions_assessed=len(latest["field"]),
        unverified_regions=len(unverified),
        selected=latest["field"].get(region_code) if region_code else None,
    ), bool(latest["field"] or latest["drill"] or unverified)


def _station_preview(row: dict[str, object]) -> StationSummary | None:
    station = StationSummary.model_validate(row)
    if not _identifier(station.station_id):
        return None
    if station.region_code and not _REGION_CODE.fullmatch(station.region_code):
        station.region_code = None
    if not station.located:
        station.lon = station.lat = station.geom = None
    elif station.geom:
        station.geom = _text(station.geom, 100)
    if station.elevation_m is not None and not math.isfinite(station.elevation_m):
        station.elevation_m = None
    station.name_zh = _text(station.name_zh, 100) if station.name_zh else None
    station.hazard_focus = [_text(focus, 32) for focus in station.hazard_focus[:4]]
    return station


async def _monitor(ctn: PlatformContainer, scope: Scope) -> tuple[MonitorSummary, bool]:
    rows = await ctn.store.list_stations(region_code=scope.region_code, limit=_STATION_LIMIT + 1)
    stations_truncated = len(rows) > _STATION_LIMIT
    stations = [station for row in rows[:_STATION_LIMIT] if (station := _station_preview(row)) is not None]
    selected_status: Literal["outside_scope", "not_found", "selected"] | None = None
    if scope.station_id:
        selected_rows = await ctn.store.list_stations(station_id=scope.station_id, limit=1)
        selected = _station_preview(selected_rows[0]) if selected_rows else None
        if selected is None:
            selected_status = "not_found"
        elif scope.region_code and selected.region_code and selected.region_code != scope.region_code:
            selected_status = "outside_scope"
        else:
            selected_status = "selected"
            if all(station.station_id != selected.station_id for station in stations):
                stations = [selected, *stations[: _STATION_LIMIT - 1]]
    raw_readings: list[TelemetryReading] = []
    metrics: list[str] = []
    if selected_status != "outside_scope":
        raw_readings, metrics = ctn.store.telemetry.overview_readings(
            region_code=scope.region_code,
            station_id=scope.station_id,
            metric=scope.metric,
            limit=_STATION_LIMIT,
            field_only=True,
        )
    readings = [
        OverviewReading.from_reading(reading)
        for reading in raw_readings
        if _identifier(reading.station_id) and _identifier(reading.metric, 64)
    ]
    catalog_ids = {station.station_id for station in stations}
    # A latest reading may belong to a reported station outside the catalog page.
    # Keep it reachable without inferring a point or carrying a second large list.
    for reading in readings:
        if reading.station_id not in catalog_ids and len(stations) < _STATION_LIMIT:
            stations.append(StationSummary(station_id=reading.station_id, region_code=reading.region_code))
            catalog_ids.add(reading.station_id)
            if reading.station_id == scope.station_id:
                selected_status = "selected"
    summary = MonitorSummary(
        stations=stations,
        readings=readings,
        unlocated_count=sum(not station.located for station in stations),
        stations_truncated=stations_truncated,
        metrics=[metric for metric in metrics if _identifier(metric, 64)][:_METRIC_LIMIT],
        selected_station_status=selected_status,
    )
    return summary, bool(stations or readings)


def _warning_preview(record: WarningRecord, region_codes: list[str], source: OverviewSource) -> WarningPreview:
    delivered = [attempt for attempt in record.deliveries if attempt.status in DELIVERED_STATUSES]
    failed = sum(attempt.status == "failed" for attempt in record.deliveries)
    attempts = len(record.deliveries)
    channels = list(dict.fromkeys(_text(attempt.channel, 32) for attempt in delivered))[:8]
    return WarningPreview(
        warning_id=record.warning_id,
        event_id=record.event_id,
        trace_id=record.trace_id,
        hazard_type=_text(record.hazard_type, 32),
        region_codes=region_codes,
        risk_level=record.risk_level,
        title_zh=_text(record.title_zh, 140),
        body_zh=_text(record.body_zh, 160),
        audiences=[_text(audience, 32) for audience in record.audiences[:4]],
        channels=[_text(channel, 32) for channel in record.channels[:8]],
        translation_pending=record.translation_pending,
        generated_at=_text(record.generated_at, 48),
        released_at=_text(record.released_at, 48) if record.released_at else None,
        deliveries=[
            DeliveryAttempt(
                channel=_text(attempt.channel, 32),
                audience_count=attempt.audience_count,
                status=attempt.status,
                attempted_at=_text(attempt.attempted_at, 48),
                receipt_at=_text(attempt.receipt_at, 48) if attempt.receipt_at else None,
            )
            for attempt in record.deliveries[:2]
        ],
        deliveries_truncated=attempts > 2,
        reach_summary=ReachSummary(
            attempts=attempts,
            delivered=len(delivered),
            failed=failed,
            pending=attempts - len(delivered) - failed,
            audience_count=sum(attempt.audience_count for attempt in delivered),
            delivered_channels=channels,
            degraded=attempts > 0 and (failed > 0 or not delivered),
        ),
        status=record.status,
        source_scope=source,
        revoked_at=record.revoked_at,
    )


async def _warnings(ctn: PlatformContainer, region_code: str | None, warning_id: str | None) -> tuple[WarningSummary, bool]:
    # 先按来源筛选再截取预览，避免最近一场演练挤掉窗口中的现场预警。
    rows = await ctn.store.overview_warnings(region_code, _WARNING_LIMIT + 1)
    truncated = len(rows) > _WARNING_LIMIT
    selected_status: Literal["outside_scope", "not_found", "selected"] | None = None
    if warning_id:
        selected = ctn.store.warnings.get(warning_id) or await ctn.store.load_warning(warning_id)
        if selected is None:
            selected_status = "not_found"
        else:
            selected_status = "outside_scope" if region_code and region_code not in selected.region_codes else "selected"
            rows = [selected, *(row for row in rows if row.warning_id != warning_id)]
            truncated |= len(rows) > _WARNING_LIMIT
    items: list[WarningPreview] = []
    chains = await ctn.store.overview_chains(list(dict.fromkeys(row.trace_id for row in rows)))
    sources = {row.warning_id: chain_source(chains.get((row.trace_id, row.event_id))) for row in rows}

    def priority(row: WarningRecord) -> int:
        if row.warning_id == warning_id:
            return 0
        return 1 if sources[row.warning_id] == "field" and row.released_at and not row.revoked_at else 2

    for row in sorted(rows, key=priority)[:_WARNING_LIMIT]:
        if not all(_identifier(key) for key in (row.warning_id, row.event_id, row.trace_id)):
            truncated = True
            continue
        codes = list(dict.fromkeys(code for code in row.region_codes if _REGION_CODE.fullmatch(code)))
        if region_code in codes:
            codes.remove(region_code)
            codes.insert(0, region_code)
        truncated |= len(codes) > _WARNING_REGION_LIMIT
        items.append(_warning_preview(row, codes[:_WARNING_REGION_LIMIT], sources[row.warning_id]))
    return WarningSummary(items=items, truncated=truncated, selected_status=selected_status), bool(items)


def _map_section(
    as_of: datetime, monitor: Section[MonitorSummary], risk: Section[RiskSummary], warnings: Section[WarningSummary]
) -> Section[MapSummary]:
    features: list[MapFeature] = []
    truncated = False
    if monitor.data:
        features.extend(
            MapFeature(kind="station", id=station.station_id, region_code=station.region_code, lon=station.lon, lat=station.lat)
            for station in monitor.data.stations
        )
        truncated = monitor.data.stations_truncated
    if risk.data:
        features.extend(MapFeature(kind="region", id=item.region_code, region_code=item.region_code) for item in risk.data.items)
    if warnings.data:
        field_warnings = [item for item in warnings.data.items if item.source_scope == "field" and item.released_at and not item.revoked_at]
        features.extend(
            MapFeature(kind="warning", id=item.warning_id, region_code=code) for item in field_warnings for code in item.region_codes
        )
        features.extend(
            MapFeature(kind="warning", id=item.warning_id, region_code=None) for item in field_warnings if not item.region_codes
        )
        truncated |= warnings.data.truncated
    if all(section.status == "unavailable" for section in (monitor, risk, warnings)):
        return Section[MapSummary](status="unavailable", as_of=None, data=None, reason="地图业务数据源暂不可用")
    return Section[MapSummary](
        status="ready" if features else "empty",
        as_of=as_of,
        data=MapSummary(
            features=features[:_FEATURE_LIMIT],
            truncated=truncated or len(features) > _FEATURE_LIMIT,
            warnings=warnings,
        ),
    )


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/overview/inbox", tags=["overview"])
    async def inbox_preview(
        response: Response,
        kind: Literal["alerts", "workflows"],
        source: OverviewSource,
        ctn: PlatformContainer = Depends(get_container),
    ) -> Section[InboxPreview]:
        response.headers["Cache-Control"] = "no-store"
        as_of = utc_now()

        async def read() -> tuple[InboxPreview, bool]:
            if kind == "alerts":
                summary, items = await _alert_inbox(ctn, as_of, source)
                counts = summary.source_counts
            else:
                counts, items = await _workflow_inbox(ctn, source)
            return InboxPreview(total=counts[source], items=items), counts[source] > 0

        return await _section(kind, as_of, read)

    @router.get("/api/v1/overview/regions", tags=["overview"])
    def directory(response: Response) -> RegionDirectory:
        response.headers["Cache-Control"] = "private, max-age=300"
        try:
            return region_directory()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=503, detail="区划目录暂不可用。") from exc

    @router.get("/api/v1/overview/regions/{region_code}/brief", tags=["overview"])
    async def region_brief_view(
        response: Response,
        region_code: str = Path(pattern=r"^[0-9A-Z]{6,24}$"),
        ctn: PlatformContainer = Depends(get_container),
    ) -> RegionBrief:
        response.headers["Cache-Control"] = "private, max-age=300"
        try:
            profile = await ctn.store.get_site_profile(region_code)
            profile_error = False
        except Exception:
            profile = None
            profile_error = True
            log.exception("区域简报读取历史画像失败", extra={"region_code": region_code})
        try:
            return region_brief(region_code, profile=profile, profile_error=profile_error)
        except UnknownRegionError as exc:
            raise HTTPException(status_code=404, detail="区划目录中没有该县区。") from exc
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=503, detail="区域简报暂不可用。") from exc

    @router.get("/api/v1/overview", tags=["overview"])
    async def overview(
        response: Response,
        ctn: PlatformContainer = Depends(get_container),
        x_operator: OperatorHeader = None,
        region_code: str | None = Query(default=None, pattern=r"^[0-9A-Z]{6,24}$"),
        station_id: str | None = Query(default=None, min_length=1, max_length=128),
        warning_id: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,128}$"),
        metric: str | None = Query(default=None, min_length=1, max_length=64),
        include_inbox: bool = Query(default=True, description="同步读取区域和全域时，只在主请求统计全平台待办"),
    ) -> OverviewSnapshot:
        """Overview read view; alert and workflow counts always cover the whole duty workspace."""
        response.headers["Cache-Control"] = "no-store"
        as_of = utc_now()
        scope = Scope(region_code=region_code, station_id=station_id, metric=metric)
        inbox, risk, monitor, warnings = await asyncio.gather(
            _inbox(ctn, as_of, include_inbox, x_operator),
            _section("risk", as_of, lambda: _risk(ctn, region_code)),
            _section("monitor", as_of, lambda: _monitor(ctn, scope)),
            _section("warnings", as_of, lambda: _warnings(ctn, region_code, warning_id)),
        )
        if monitor.data and monitor.data.readings:
            monitor.as_of = monitor.data.readings[0].observed_at
            if metric is None:
                scope.metric = monitor.data.readings[0].metric
        return OverviewSnapshot(
            scope=scope,
            generated_at=as_of,
            inbox=inbox,
            risk=risk,
            monitoring=monitor,
            map=_map_section(as_of, monitor, risk, warnings),
        )

    return router
