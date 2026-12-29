"""建议人工审核面：AI 草稿 → 人工通过/修改/驳回/重生成 → 发布。

【三态分离（对外必须分清）】
  - `ai_draft`：AI 原始研判与建议，未经人审，**不是**正式建议；
  - `reviewed`：人工通过/修改后的审核结果，仍未发布；
  - `published`：审核通过后发布的**正式建议**（只有这一态可对外当正式结论）。

驳回（rejected）不可发布；要求重生成（regenerate）回到 ai_draft。
每次动作写 `history`，保留 AI 原始结果、审核人、时间、修改内容与理由。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from aegis.api.assistant_api import OperatorHeader, _identity, _require_strong_identity
from aegis.api.deps import OperatorKeyHeader, get_container
from aegis.container import PlatformContainer
from aegis.services.access import current_access
from aegis.services.review import get_review_store
from aegis.services.review.store import ReviewArchived, ReviewConflict, ReviewPublished


class AdviceItemIn(BaseModel):
    text: str = Field(min_length=1, max_length=800)
    kb_ref: str = Field(default="", max_length=64)
    basis_label: str = Field(default="", max_length=120)
    hazard_factors: list[str] = Field(default_factory=list, max_length=100)


class ReviewActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern="^(approve|modify|reject|regenerate|publish|request_more_evidence|revise)$")
    reviewer: str = Field(min_length=1, max_length=64)
    advice: list[AdviceItemIn] | None = None
    note: str = Field(default="", max_length=600)
    expected_revision: int | None = Field(default=None, ge=1, description="打开审核单时 history 的长度")


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/hazards/reviews", tags=["hazards-review"])
    async def list_reviews(
        status: str | None = Query(None, max_length=48),
        compact: bool = False,
        limit: int | None = Query(None, ge=1, le=100),
        after: str | None = Query(None, min_length=1, max_length=128),
    ) -> dict[str, Any]:
        """显式请求分页时仅返回摘要。兼容未提供分页参数的旧客户端。"""
        store = get_review_store()
        if limit is not None or after is not None:
            try:
                return await asyncio.to_thread(store.summary_page, status=status, limit=limit or 20, after=after)
            except ValueError as exc:
                raise HTTPException(422, detail={"code": "E_REVIEW_CURSOR", "message": "翻页位置无效，请刷新队列。"}) from exc
        items = await asyncio.to_thread(store.summaries if compact else store.list, status=status)
        return {"count": len(items), "items": items}

    @router.get("/api/v1/hazards/reviews/{review_id}", tags=["hazards-review"])
    async def get_review(review_id: str) -> dict[str, Any]:
        item = await asyncio.to_thread(get_review_store().get, review_id)
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "E_REVIEW_NOT_FOUND", "message": "审核单不存在"})
        return item

    @router.post(
        "/api/v1/hazards/reviews/{review_id}/actions",
        tags=["hazards-review"],
        responses={
            401: {"description": "缺少有效个人令牌"},
            404: {"description": "无此审核单"},
            409: {"description": "审核单已变化或发布条件不满足"},
        },
    )
    async def act_on_review(
        review_id: str,
        payload: ReviewActionIn,
        ctn: PlatformContainer = Depends(get_container),
        x_operator: OperatorHeader = None,
        x_operator_key: OperatorKeyHeader = None,
    ) -> dict[str, Any]:
        """提交审核动作：通过/修改/驳回/重生成/发布。发布要求先审核通过。"""
        reviewer = payload.reviewer.strip()
        access = current_access()
        if access is not None:
            if not access.project_id or not access.can_start:
                raise HTTPException(403, detail={"code": "RESEARCH_REVIEW_FORBIDDEN"})
            reviewer = access.operator_id
        elif ctn.operator_auth is not None and ctn.operator_auth.enabled:
            operator, identity = await _identity(ctn, x_operator, x_operator_key)
            _require_strong_identity(ctn, operator, identity)
            if operator is not None:
                reviewer = operator.operator_id
        if not reviewer or (payload.action == "modify" and (not payload.advice or any(not entry.text.strip() for entry in payload.advice))):
            raise HTTPException(status_code=422, detail={"message": "请填写审核人和完整的修改建议"})
        advice = [a.model_dump() for a in payload.advice] if payload.advice is not None else None
        try:
            item = get_review_store().act(
                review_id,
                action=payload.action,
                reviewer=reviewer,
                advice=advice,
                note=payload.note,
                expected_revision=payload.expected_revision,
            )
        except ReviewArchived as exc:
            raise HTTPException(
                status_code=409, detail={"code": "E_REVIEW_ARCHIVED", "message": "验收归档仅供查阅，不能审核、修订或发布。"}
            ) from exc
        except ReviewPublished as exc:
            raise HTTPException(
                status_code=409, detail={"code": "E_REVIEW_PUBLISHED", "message": "此审核单已发布，原始记录只读。请新建修订稿后送审。"}
            ) from exc
        except ReviewConflict as exc:
            raise HTTPException(status_code=409, detail={"code": "E_REVIEW_CHANGED", "message": "审核单已更新，请重新打开核对。"}) from exc
        if item and payload.action == "publish" and item["history"][-1]["action"] == "publish_rejected":
            raise HTTPException(status_code=409, detail={"code": "E_REVIEW_NOT_APPROVED", "message": "请先完成审核，再发布研究建议。"})
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "E_REVIEW_NOT_FOUND", "message": "审核单不存在或动作非法"})
        return item

    return router
