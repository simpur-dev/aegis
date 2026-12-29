"""用户上传图片的存储与视觉能力探测。

【职责】
  1. 接收前端上传的现场/遥感图片，校验格式与大小后落盘到运行态目录，返回图片元数据；
  2. 提供图片元数据检索（供闭环报告带出"用户上传了哪些图"）；
  3. **如实报告当前是否具备视觉识别能力**。

【红线（这一层最容易被"看起来像做了"骗过去）】
  - 当前后端模型是纯文本（glm-4-flash），**没有视觉输入能力**。因此：
    * 图片只做"接收 + 存储 + 元数据登记"，**不产出任何图像识别结论**；
    * `vision_analysis.status` 恒为 `not_configured` 或 `failed`，绝不伪装成"已识别"；
    * 不臆造图片中的位置/时间/比例尺/灾害等级。
  - 图片是**辅助证据**，与真实监测数据、历史案例分别标注，不混为一谈。
  - 只接受常见图片格式（JPG/JPEG/PNG/WEBP），限制单张大小与数量。
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("aegis.agents.hazards.user_image")

#: 允许的图片 MIME 与扩展名。
_ALLOWED_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

#: 单张图片大小上限（字节）。现场照片一般 2–8MB，20MB 足够宽容。
MAX_IMAGE_BYTES = 20 * 1024 * 1024

#: 单次研究任务允许上传的图片数量上限。
MAX_IMAGES_PER_REQUEST = 6

#: 存储目录（运行态，不入库）。可用环境变量覆盖。
_DEFAULT_DIR = Path("data/hazard_images")


def _storage_dir() -> Path:
    raw = (os.environ.get("AEGIS_HAZARD_IMAGE_DIR") or "").strip()
    path = Path(raw) if raw else _DEFAULT_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def vision_capability() -> dict:
    """如实报告视觉识别能力。

    当前实现只认显式开启的视觉配置：需同时配 `AEGIS_HAZARD_VISION_MODEL` 与
    `AEGIS_HAZARD_VISION_API_KEY` 才视为可用（实现尚未接入调用，故即便配置也标 pending）。
    没有配置时明确返回 not_configured，提示"不进行图像识别"。
    """
    model = (os.environ.get("AEGIS_HAZARD_VISION_MODEL") or "").strip()
    key = (os.environ.get("AEGIS_HAZARD_VISION_API_KEY") or "").strip()
    if model and key:
        return {
            "status": "configured_not_wired",
            "model": model,
            "note": "已配置视觉模型凭据，但图像识别调用尚未接入；本版仅存储图片，不产出识别结论。",
        }
    return {
        "status": "not_configured",
        "model": "",
        "note": ("当前后端模型为纯文本，未配置视觉输入能力；图片仅接收与存储，不进行任何图像识别，也不据此推断灾害特征或风险等级。"),
    }


def _looks_like_image(head: bytes) -> bool:
    """按文件头魔数判断（不信任 Content-Type）。"""
    if head.startswith(b"\xff\xd8\xff"):
        return True  # JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True  # PNG
    return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"  # WEBP


# Partition before lookup. None contains legacy demo images only.
_image_store: dict[str | None, dict[str, dict[str, Any]]] = {}


def save_image(*, filename: str, content_type: str, data: bytes, owner_event: str = "", project_id: str | None = None) -> dict:
    """保存一张图片。校验失败抛 ValueError（由 API 层转 4xx）。"""
    if len(data) == 0:
        raise ValueError("空文件")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"图片超过 {MAX_IMAGE_BYTES // (1024 * 1024)} MB 上限")
    mime = (content_type or "").lower().split(";")[0].strip()
    if mime not in _ALLOWED_TYPES:
        raise ValueError(f"不支持的图片格式：{content_type!r}（允许 jpg/jpeg/png/webp）")
    if not _looks_like_image(data[:16]):
        raise ValueError("文件内容不是有效图片（按文件头校验失败）")

    image_id = f"img_{uuid.uuid4().hex[:16]}"
    suffix = _ALLOWED_TYPES[mime]
    digest = hashlib.sha256(data).hexdigest()
    path = _storage_dir() / f"{image_id}{suffix}"
    path.write_bytes(data)

    meta = {
        "image_id": image_id,
        "filename": str(filename or "")[:120],
        "content_type": mime,
        "size_bytes": len(data),
        "sha256": digest,
        "stored_name": path.name,
        "owner_event": str(owner_event or ""),
        "uploaded_at": datetime.now(UTC).isoformat(),
        # 图像识别结果：当前不具备能力，如实标注
        "vision_analysis": vision_capability(),
    }
    _image_store.setdefault(project_id, {})[image_id] = meta
    log.info("[UserImage] 已保存 %s（%d bytes, %s）", image_id, len(data), mime)
    return dict(meta)


def get_image(image_id: str, *, project_id: str | None = None) -> dict | None:
    item = _image_store.get(project_id, {}).get(image_id)
    return dict(item) if item else None


def list_images(image_ids: list[str] | None = None, *, project_id: str | None = None) -> list[dict]:
    ids = list(_image_store.get(project_id, {})) if image_ids is None else image_ids
    return [item for key in ids if (item := get_image(key, project_id=project_id)) is not None]


def delete_image(image_id: str, *, project_id: str | None = None) -> bool:
    meta = _image_store.get(project_id, {}).pop(image_id, None)
    if meta is None:
        return False
    try:
        (_storage_dir() / meta["stored_name"]).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("[UserImage] 删除文件失败 %s: %s", image_id, exc)
    return True


def build_image_evidence(image_ids: list[str]) -> dict:
    """闭环报告用的图片证据块：与监测数据/历史案例**分列**，明确标注辅助性质与识别能力。"""
    # A NATS consumer has no HTTP identity. Project images never enter this path.
    items = list_images(image_ids)
    capability = vision_capability()
    return {
        "count": len(items),
        "kind": "user_uploaded_image",
        "role": "auxiliary_evidence",
        "images": [
            {
                "image_id": item["image_id"],
                "filename": item["filename"],
                "content_type": item["content_type"],
                "size_bytes": item["size_bytes"],
                "sha256": item["sha256"],
                "uploaded_at": item["uploaded_at"],
                "vision_analysis": item["vision_analysis"],
            }
            for item in items
        ],
        "vision_capability": capability,
        "note": (
            "用户上传图片为辅助证据，与真实监测数据、历史案例分别标注，不混为一谈；"
            "不凭单张图片确定灾害风险等级，也不推断图片中的位置/时间/比例尺。"
            + ("本版未启用图像识别，图片内容未被自动解读。" if capability["status"] != "configured_not_wired" else "")
        ),
    }


__all__ = [
    "MAX_IMAGES_PER_REQUEST",
    "MAX_IMAGE_BYTES",
    "build_image_evidence",
    "delete_image",
    "get_image",
    "list_images",
    "save_image",
    "vision_capability",
]
