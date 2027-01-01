"""现场信息台账（W3）：查看上报去向与核签状态、追加补充信息。

核签动作本身不在这里开第二条入口：核实走 `POST /api/v1/workflow/instances/{id}/nodes/{node}/decision`
（需要 X-Aegis-Operator 席位头，DUTY 及以上），本模块只读核签结果并如实外显"待核实/已核实/无核签单"。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field, field_validator

from aegis.api.deps import get_container
from aegis.container import PlatformContainer
from aegis.services.field_reports import (
    FieldReportBoard,
    FieldReportNotFound,
    FieldReportService,
    FieldReportSupplementLimit,
    FieldReportView,
)
from aegis.storage.store import PlatformStore

log = logging.getLogger(__name__)

_REPORT_ID = r"^[0-9A-Za-z_-]{4,40}$"


class SupplementIn(BaseModel):
    """现场补充信息：一线人员对已有上报的追加说明。"""

    author: str = Field(min_length=2, max_length=64)
    note: str = Field(min_length=2, max_length=500)

    @field_validator("author", "note", mode="before")
    @classmethod
    def _trim(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


def _service(ctn: PlatformContainer) -> FieldReportService:
    # 内存与持久两套台账语义一致，差别只有一条：重启后还在不在。这一点必须外露。
    return FieldReportService(store=ctn.store, workflow=ctn.workflow, persistent=not isinstance(ctn.store, PlatformStore))


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "E_FIELD_REPORTS_UNAVAILABLE", "message": "现场信息台账暂不可用。"},
    )


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"code": "E_FIELD_REPORT_NOT_FOUND", "message": "现场信息不存在。"},
    )


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/field-reports", tags=["field-reports"])
    async def list_field_reports(
        response: Response,
        limit: int = Query(default=50, ge=1, le=200),
        region_code: str | None = Query(default=None, pattern=r"^[0-9A-Z]{6,24}$"),
        ctn: PlatformContainer = Depends(get_container),
    ) -> FieldReportBoard:
        response.headers["Cache-Control"] = "no-store"
        try:
            return await _service(ctn).board(limit=limit, region_code=region_code)
        except Exception as exc:
            log.exception("现场信息清单读取失败")
            raise _unavailable() from exc

    @router.get(
        "/api/v1/field-reports/{report_id}",
        tags=["field-reports"],
        responses={404: {"description": "现场信息不存在"}, 503: {"description": "现场信息台账暂不可用"}},
    )
    async def get_field_report(
        response: Response,
        report_id: str = Path(pattern=_REPORT_ID),
        ctn: PlatformContainer = Depends(get_container),
    ) -> FieldReportView:
        response.headers["Cache-Control"] = "no-store"
        try:
            view = await _service(ctn).get_view(report_id)
        except Exception as exc:
            log.exception("现场信息读取失败", extra={"report_id": report_id})
            raise _unavailable() from exc
        if view is None:
            raise _not_found()
        return view

    @router.post(
        "/api/v1/field-reports/{report_id}/supplements",
        tags=["field-reports"],
        status_code=201,
        responses={
            404: {"description": "现场信息不存在"},
            409: {"description": "补充条数已达上限"},
            503: {"description": "现场信息台账暂不可用"},
        },
    )
    async def add_field_report_supplement(
        payload: SupplementIn,
        report_id: str = Path(pattern=_REPORT_ID),
        ctn: PlatformContainer = Depends(get_container),
    ) -> FieldReportView:
        try:
            return await _service(ctn).add_supplement(report_id=report_id, author=payload.author, note=payload.note)
        except FieldReportNotFound as exc:
            raise _not_found() from exc
        except FieldReportSupplementLimit as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "E_FIELD_REPORT_SUPPLEMENT_LIMIT", "message": "该上报的补充已达到上限（200 条）。"},
            ) from exc
        except Exception as exc:
            log.exception("现场信息补充写入失败", extra={"report_id": report_id})
            raise _unavailable() from exc

    return router


__all__ = ["SupplementIn", "build_router"]
