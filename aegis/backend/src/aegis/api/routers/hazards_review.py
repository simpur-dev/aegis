"""建议人工审核面：AI 草稿 → 人工通过/修改/驳回/重生成 → 发布。

【三态分离（对外必须分清）】
  - `ai_draft`：AI 原始研判与建议，未经人审，**不是**正式建议；
  - `reviewed`：人工通过/修改后的审核结果，仍未发布；
  - `published`：审核通过后发布的**正式建议**（只有这一态可对外当正式结论）。

驳回（rejected）不可发布；要求重生成（regenerate）回到 ai_draft。
每次动作写 `history`，保留 AI 原始结果、审核人、时间、修改内容与理由。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from aegis.services.review import get_review_store


class AdviceItemIn(BaseModel):
    text: str = Field(min_length=1, max_length=800)
    kb_ref: str = Field(default="", max_length=64)
    basis_label: str = Field(default="", max_length=120)


class ReviewActionIn(BaseModel):
    action: str = Field(pattern="^(approve|modify|reject|regenerate|publish|request_more_evidence)$")
    reviewer: str = Field(min_length=1, max_length=64)
    advice: list[AdviceItemIn] | None = None
    note: str = Field(default="", max_length=600)


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/hazards/reviews", tags=["hazards-review"])
    async def list_reviews(status: str | None = None) -> dict[str, Any]:
        """审核队列（可按状态筛）。`goods` 原样返回三态，不合并。"""
        items = get_review_store().list(status=status)
        return {"count": len(items), "items": items}

    @router.get("/api/v1/hazards/reviews/{review_id}", tags=["hazards-review"])
    async def get_review(review_id: str) -> dict[str, Any]:
        item = get_review_store().get(review_id)
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "E_REVIEW_NOT_FOUND", "message": "审核单不存在"})
        return item

    @router.post("/api/v1/hazards/reviews/{review_id}/actions", tags=["hazards-review"])
    async def act_on_review(review_id: str, payload: ReviewActionIn) -> dict[str, Any]:
        """提交审核动作：通过/修改/驳回/重生成/发布。发布要求先审核通过。"""
        advice = [a.model_dump() for a in payload.advice] if payload.advice is not None else None
        item = get_review_store().act(
            review_id,
            action=payload.action,
            reviewer=payload.reviewer,
            advice=advice,
            note=payload.note,
        )
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "E_REVIEW_NOT_FOUND", "message": "审核单不存在或动作非法"})
        return item

    return router
