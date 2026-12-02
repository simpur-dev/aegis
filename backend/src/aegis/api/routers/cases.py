"""Case manifests and only the derived assets their renderer needs."""

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import Path as PathParam
from fastapi.responses import FileResponse

from aegis.api.deps import get_container
from aegis.container import PlatformContainer
from aegis.services.case_scene import CASE_ID, CASE_PATH, VERSION_PATTERN, read_scene

Container = Annotated[PlatformContainer, Depends(get_container)]
MIME_TYPES = {".json": "application/json", ".glb": "model/gltf-binary", ".webp": "image/webp"}


def _public_asset(root: Path, version: str, raw_path: str) -> Path:
    relative = PurePosixPath(raw_path)
    auxiliary = raw_path in ("preview.webp", "samples/index.json") or re.fullmatch(r"samples/\d+-\d+\.json", raw_path)
    if not auxiliary and (
        len(relative.parts) < 2
        or relative.parts[0] not in ("before", "after", "difference")
        or relative.suffix not in (".json", ".glb")
        or relative.name in ("receipt.json", "manifest.json")
    ):
        raise FileNotFoundError
    if "\\" in raw_path or relative.is_absolute() or ".." in relative.parts:
        raise FileNotFoundError
    directory = (root / CASE_PATH).resolve()
    revision = (directory / version).resolve()
    asset = (revision / relative).resolve()
    if (
        revision.parent != directory
        or not asset.is_relative_to(revision)
        or not (revision / "manifest.json").is_file()
        or not asset.is_file()
    ):
        raise FileNotFoundError
    return asset


def build_router() -> APIRouter:
    router = APIRouter(tags=["cases"])

    @router.get(f"/api/v1/map/cases/{CASE_ID}")
    def manifest(ctn: Container, version: Annotated[str | None, Query(pattern=VERSION_PATTERN)] = None) -> dict[str, Any]:
        try:
            _, scene, _ = read_scene(ctn.datasets.root, version)
        except FileNotFoundError:
            return {
                "status": "missing-version" if version else "awaiting-publication",
                "case_id": CASE_ID,
                "reason": "指定版本暂不可访问，可打开当前发布版。" if version else "案例三维产物尚未发布。",
            }
        except (ValueError, OSError) as exc:
            raise HTTPException(503, "三维案例暂不可用，已发布文件未通过校验。") from exc
        result = scene.response().model_dump(mode="json")
        return {
            **result,
            "status": "ready",
            "case_id": CASE_ID,
            "difference": {"scope": "interpreted-impact-footprint", "quality": result.get("quality")},
            "receipt_ref": result["receipt"],
        }

    @router.api_route(f"/case-assets/{CASE_ID}/{{version}}/{{file_path:path}}", methods=["GET", "HEAD"], include_in_schema=False)
    def case_asset(ctn: Container, version: Annotated[str, PathParam(pattern=VERSION_PATTERN)], file_path: str) -> FileResponse:
        try:
            file = _public_asset(ctn.datasets.root, version, file_path)
        except (FileNotFoundError, OSError) as exc:
            raise HTTPException(404, "场景文件不存在。") from exc
        return FileResponse(
            file,
            media_type=MIME_TYPES[file.suffix],
            headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"},
        )

    return router
