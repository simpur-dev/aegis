"""Registered data sources, asynchronous processing, and evidence receipts."""

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from aegis.api.assistant_api import _identity, _require_strong_identity
from aegis.api.deps import get_container
from aegis.api.routers.operators import OperatorHeader, _service, require_operator
from aegis.container import PlatformContainer
from aegis.domain.operator import OperatorRole, role_at_least
from aegis.integrations.dataset_catalog import Asset, CleanSelection, DatasetError, ToolRun
from aegis.integrations.dataset_workbench import JobConflict, WorkbenchUnavailable
from aegis.integrations.rain_evidence import EvidenceMismatch, RainWindow
from aegis.services.access import current_access
from aegis.services.case_scene import VERSION_PATTERN, read_scene

Container = Annotated[PlatformContainer, Depends(get_container)]
OperatorKey = Annotated[str | None, Header(alias="X-Aegis-Operator-Key")]
Version = Annotated[str, Field(pattern=r"^[a-f0-9]{20,24}$")]


class ReplayWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region_code: str = Field(pattern=r"^[0-9A-Z]{6,24}$")
    from_at: datetime
    to_at: datetime

    @model_validator(mode="after")
    def time_range(self):
        if self.from_at.utcoffset() is None or self.to_at.utcoffset() is None:
            raise ValueError("回放时间必须包含时区")
        if not timedelta(0) < self.to_at - self.from_at <= timedelta(days=31):
            raise ValueError("回放需选择不超过 31 天的有效时间范围")
        return self


class ArchiveReplay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str = Field(pattern=r"^nasa-glc:[0-9]{1,12}$")


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    operation: Literal["validate", "clean", "import", "index", "replay"]
    request_key: UUID
    replay: ReplayWindow | ArchiveReplay | None = None
    clean: CleanSelection | None = None

    @model_validator(mode="after")
    def operation_options(self):
        if (self.operation == "replay") != (self.replay is not None):
            raise ValueError("仅历史回放任务需要填写区域和时间范围")
        if self.clean is not None and self.operation != "clean":
            raise ValueError("清洗参数只适用于清洗工具")
        return self


def _asset(ctn: PlatformContainer, dataset_id: str, *, protected: bool = False) -> Asset:
    asset = ctn.datasets.assets.get(dataset_id)
    if asset is None:
        raise HTTPException(404, "未登记的数据集")
    access = current_access()
    if asset.research_only and access and not access.project_id:
        raise HTTPException(403, "值班身份不能访问科研专用资料")
    if protected and asset.research_only and not ctn.datasets.research:
        raise HTTPException(403, "该数据仅开放给科研环境")
    return asset


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/datasets", tags=["datasets"])

    @router.get("")
    async def list_assets(ctn: Container):
        return {
            **await ctn.datasets.list_assets(),
            "strong_auth": bool(ctn.operator_auth and ctn.operator_auth.enabled),
            "runtime": {
                "reports": dict(ctn.report_stats),
                "sources": [source.name for source in ctn.ingest.sources],
                "live_chain": ctn.settings.dataset_live_chain_enabled,
                "simulation": ctn.simulator is not None,
                "memory": ctn.memory.backend if ctn.memory else None,
                "memory_categories": ctn.memory_state.detail.get("categories", {}) if ctn.memory_state else {},
            },
        }

    @router.get("/lineage")
    async def lineage(
        ctn: Container,
        trace_id: str | None = Query(None, pattern=r"^trc_[0-9a-f]{16}$"),
        event_id: str | None = Query(None, pattern=r"^evt_[0-9a-f]{12}$"),
        warning_id: str | None = Query(None, pattern=r"^wrn_[0-9a-f]{20}$"),
        task_id: str | None = Query(None, pattern=r"^stu_[0-9a-f]{16}$"),
        limit: int = Query(20, ge=1, le=50),
    ):
        if sum(bool(item) for item in (trace_id, event_id, warning_id, task_id)) != 1:
            raise HTTPException(422, "请选择一个链路、事件、预警或任务标识")
        return await ctn.datasets.lineage_report(trace=trace_id, event=event_id, warning=warning_id, task=task_id, limit=limit)

    @router.get("/{dataset_id}")
    async def detail(
        dataset_id: str,
        ctn: Container,
        before: datetime | None = None,
        limit: int = Query(15, ge=1, le=50),
        version: str | None = Query(None, pattern=VERSION_PATTERN),
    ):
        asset = _asset(ctn, dataset_id)
        history: dict[str, Any] = {"jobs": [], "versions": [], "next_before": None}
        if asset.kind == "case-scene":
            try:
                _, scene, receipt = read_scene(ctn.datasets.root, version)
            except FileNotFoundError:
                return {
                    "dataset": asset.describe(),
                    **history,
                    "scene_receipt": None,
                    "file_reason": "请求的三维场景版本尚未发布或已经下线。",
                }
            except (ValueError, OSError):
                return {
                    "dataset": asset.describe(),
                    **history,
                    "scene_receipt": None,
                    "file_reason": "三维场景的回执或产物未通过校验。",
                }
            return {
                "dataset": asset.describe(),
                **history,
                "scene_receipt": receipt,
                "scene_version": scene.version,
            }
        if not asset.research_only or ctn.datasets.research:
            history = await ctn.datasets.detail(dataset_id, before=before, limit=limit)
        if asset.kind == "case-rain":
            from aegis.services.case_rain import case_rain

            archive = case_rain(ctn.settings)
            snapshot = archive.imerg if dataset_id == "gyirong-imerg" else archive.era5
            return {
                "dataset": asset.describe(),
                **history,
                "file_receipt": snapshot.product.receipt if snapshot.product else None,
                "file_reason": snapshot.reason,
            }
        return {"dataset": asset.describe(), **history}

    @router.get("/{dataset_id}/versions/{version}/rain")
    async def rain_receipt(
        dataset_id: Literal["precip-daily", "precip-hourly", "precip-grid"],
        version: Version,
        batch: UUID,
        region: str,
        end: datetime,
        count: int,
        fingerprint: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
        ctn: Container,
        row: int | None = None,
        column: int | None = None,
    ):
        _asset(ctn, dataset_id, protected=True)
        try:
            window = RainWindow(dataset=dataset_id, region=region, end=end, count=count, row=row, column=column)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, "降水区划、格网或时间窗无效") from exc
        try:
            result = await ctn.datasets.rain_window(window, version=version, batch=batch)
        except WorkbenchUnavailable as exc:
            raise HTTPException(503, "降水台账暂不可查") from exc
        except EvidenceMismatch as exc:
            raise HTTPException(409, "无法核对原始降水批次") from exc
        if result["fingerprint"] != fingerprint:
            raise HTTPException(409, "降水样本或处理回执已变化，请重新查证")
        return result

    @router.get("/{dataset_id}/jobs/{job_id}")
    async def job(dataset_id: str, job_id: UUID, ctn: Container):
        _asset(ctn, dataset_id, protected=True)
        if not ctn.datasets.ready:
            raise HTTPException(503, ctn.datasets.unavailable)
        found = await ctn.datasets.job(dataset_id, job_id)
        if found is None:
            raise HTTPException(404, "处理批次不存在")
        return found

    @router.post("/{dataset_id}/tools")
    async def process(dataset_id: str, selection: ToolRun, ctn: Container, download: bool = False):
        asset = _asset(ctn, dataset_id, protected=True)
        try:
            result = await ctn.datasets.preview(asset, selection, export=download)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc) if isinstance(exc, DatasetError) else "文件读取或解析失败") from exc
        if isinstance(result, str):
            return Response(
                result,
                media_type="application/x-ndjson",
                headers={"Content-Disposition": f'attachment; filename="{asset.id}-{selection.tool}.jsonl"'},
            )
        return result

    @router.post("/{dataset_id}/jobs", status_code=202)
    async def submit(
        dataset_id: str, request: JobRequest, ctn: Container, operator_id: OperatorHeader = None, operator_key: OperatorKey = None
    ):
        _asset(ctn, dataset_id, protected=True)
        if not ctn.datasets.ready:
            raise HTTPException(503, ctn.datasets.unavailable)
        if ctn.operator_auth and ctn.operator_auth.enabled:
            operator, identity = await _identity(ctn, operator_id, operator_key)
            _require_strong_identity(ctn, operator, identity)
            if operator is None or not operator.active or not role_at_least(operator.role, OperatorRole.LEAD):
                raise HTTPException(403, "需要在岗值班长或管理员")
        else:
            operator = await require_operator(_service(ctn), operator_id, role=OperatorRole.LEAD)
        options = request.replay or request.clean
        try:
            return await ctn.datasets.enqueue(
                dataset_id,
                request.operation,
                request.version,
                requested_by=operator.operator_id,
                key=request.request_key,
                options=options.model_dump(mode="json") if options else {},
            )
        except (WorkbenchUnavailable, JobConflict, DatasetError) as exc:
            code = 503 if isinstance(exc, WorkbenchUnavailable) else 409 if isinstance(exc, JobConflict) else 422
            raise HTTPException(code, str(exc)) from exc

    @router.get("/{dataset_id}/consumption")
    async def consumption(
        dataset_id: str,
        ctn: Container,
        before: int | None = Query(None, ge=1),
        trace: str | None = Query(None, max_length=100),
        limit: int = Query(15, ge=1, le=50),
    ):
        _asset(ctn, dataset_id, protected=True)
        return await ctn.datasets.consumption(dataset_id, before=before, limit=limit, trace=trace)

    @router.get("/{dataset_id}/versions/{version}/records")
    async def records(
        dataset_id: str,
        version: Version,
        ctn: Container,
        after: str | None = Query(None, max_length=300),
        region: str | None = Query(None, pattern=r"^[0-9A-Z]{6,24}$"),
        bounds: list[float] | None = Query(None),
        limit: int = Query(10, ge=1, le=50),
    ):
        _asset(ctn, dataset_id, protected=True)
        if not ctn.datasets.ready:
            raise HTTPException(503, ctn.datasets.unavailable)
        bbox = None
        if bounds is not None:
            if len(bounds) != 4:
                raise HTTPException(422, "空间范围需提供西、南、东、北四个坐标")
            west, south, east, north = bounds
            if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                raise HTTPException(422, "空间范围须为有效 WGS84 坐标")
            bbox = (west, south, east, north)
        return await ctn.datasets.records(dataset_id, version, after=after, limit=limit, region=region, bbox=bbox)

    return router
