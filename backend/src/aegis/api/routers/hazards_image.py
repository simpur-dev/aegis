"""用户上传图片面：接收/查询/删除，以及视觉能力状态。

【为什么只做"接收+存储"】
  当前后端模型是纯文本，没有视觉输入能力。图片上传的价值是"先把证据收进来、
  与监测数据和历史案例分列展示"，**不是**伪装成已完成的图像识别。
  因此这里只提供存储与元数据，`vision_capability` 如实说明当前能否识别。

【接口】
  POST   /api/v1/hazards/images        上传（multipart，字段名 file）
  GET    /api/v1/hazards/images        列表
  GET    /api/v1/hazards/images/{id}   单张元数据
  DELETE /api/v1/hazards/images/{id}   删除
  GET    /api/v1/hazards/images/vision 视觉能力状态
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile

from aegis.agents.hazards.user_image import (
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_REQUEST,
    delete_image,
    get_image,
    list_images,
    save_image,
    vision_capability,
)
from aegis.services.access import current_access


def image_project(*, write: bool = False) -> str | None:
    access = current_access()
    if access is None:
        return None
    if not access.project_id or (write and not access.can_start):
        raise HTTPException(status_code=403, detail={"code": "RESEARCH_PROJECT_REQUIRED"})
    return access.project_id


def validate_image_ids(ids: list[str]) -> None:
    project = image_project()
    if any(get_image(key, project_id=project) is None for key in ids):
        raise HTTPException(404, detail={"code": "E_IMAGE_NOT_FOUND", "message": "图片不存在"})


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/hazards/images/vision", tags=["hazards-image"])
    async def vision_status() -> dict[str, Any]:
        """当前视觉识别能力（未配置时明确 not_configured，不伪装已识别）。"""
        return vision_capability()

    @router.post("/api/v1/hazards/images", tags=["hazards-image"], responses={422: {"description": "格式/大小不合规"}})
    async def upload_image(file: UploadFile = File(...)) -> dict[str, Any]:
        """上传一张图片（可选功能；不上传不影响纯文本分析）。"""
        project = image_project(write=True)
        existing = list_images(project_id=project)
        if len(existing) >= MAX_IMAGES_PER_REQUEST * 10:  # 宽松兜底，防止无限堆积
            raise HTTPException(status_code=422, detail={"code": "E_TOO_MANY_IMAGES", "message": "图片数量超出上限"})
        data = await file.read(MAX_IMAGE_BYTES + 1)
        try:
            meta = save_image(
                filename=file.filename or "",
                content_type=file.content_type or "",
                data=data,
                project_id=project,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail={"code": "E_IMAGE_INVALID", "message": str(exc)}) from exc
        return meta

    @router.get("/api/v1/hazards/images", tags=["hazards-image"])
    async def list_uploaded() -> dict[str, Any]:
        items = list_images(project_id=image_project())
        return {
            "count": len(items),
            "max_per_request": MAX_IMAGES_PER_REQUEST,
            "max_bytes": MAX_IMAGE_BYTES,
            "items": items,
            "vision_capability": vision_capability(),
        }

    @router.get("/api/v1/hazards/images/{image_id}", tags=["hazards-image"])
    async def image_meta(image_id: str) -> dict[str, Any]:
        item = get_image(image_id, project_id=image_project())
        if item is None:
            raise HTTPException(status_code=404, detail={"code": "E_IMAGE_NOT_FOUND", "message": "图片不存在"})
        return item

    @router.delete("/api/v1/hazards/images/{image_id}", tags=["hazards-image"])
    async def remove_image(image_id: str) -> dict[str, Any]:
        if not delete_image(image_id, project_id=image_project(write=True)):
            raise HTTPException(status_code=404, detail={"code": "E_IMAGE_NOT_FOUND", "message": "图片不存在"})
        return {"deleted": True, "image_id": image_id}

    return router
