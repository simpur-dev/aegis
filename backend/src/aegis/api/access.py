"""Verify personal keys and bind a single purpose for each protected request."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Request
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aegis.services.access import Access, request_access
from aegis.services.operator_auth import OperatorKeyError, hash_key

log = logging.getLogger(__name__)
ME = "/api/v1/access/me"
AGENT_READS = {"/api/v1/cases/recall", "/api/v1/retrieval/search"}
PROJECT = "/api/v1/hazards"
ASSISTANT = "/api/v1/assistant"


def build_router() -> APIRouter:
    router = APIRouter()

    @router.get(ME, tags=["operator"])
    def me(request: Request) -> dict[str, Any]:
        return request.state.access_profile

    return router


def select(profile: dict, project_id: str | None, revalidate: Any = None) -> Access | None:
    if project_id is None:
        if not profile["duty_role"]:
            return None
        return Access(
            profile["operator_id"], profile["person_id"], None, profile["revision"], duty_role=profile["duty_role"], revalidate=revalidate
        )
    project = next((p for p in profile["projects"] if p["project_id"] == project_id), None)
    if not project:
        return None
    return Access(
        profile["operator_id"],
        profile["person_id"],
        project_id,
        project["revision"],
        can_start=project["can_start"],
        can_export=project["can_export"],
        revalidate=revalidate,
    )


def route_allowed(path: str, method: str, actor: Access) -> bool:
    if path.startswith(PROJECT + "/"):
        if not actor.project_id or path == PROJECT + "/reports/export":
            return False
        if path.endswith("/export"):
            return actor.can_export
        if method not in {"GET", "HEAD"}:
            return actor.can_start
        return True
    if path.startswith(ASSISTANT + "/"):
        return True  # Executor checks the resolved action, not the user's phrasing.
    if actor.project_id or not actor.duty_role:
        return False
    # A duty admin cannot mint credentials for another person's project access.
    return not (path.startswith("/api/v1/operators/") and path.endswith("/keys") and method == "POST")


def _revoked_stream(progress: tuple[str, str] | None, delivered: int) -> bytes:
    """Close only an already-open chat. Never forward the rejected chunk."""
    if not progress or not delivered:
        return b""
    turn, session = progress
    frames = [
        {"type": "error", "code": "E_ACCESS_CHANGED", "message": "权限已变化，请重新选择工作范围。"},
        {"type": "done", "session_id": session},
    ]
    return "".join(
        "data: " + json.dumps({**frame, "turn_id": turn, "seq": delivered + i}, ensure_ascii=False) + "\n\n"
        for i, frame in enumerate(frames, 1)
    ).encode()


class AccessMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "").rstrip("/")
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        cfg = scope["app"].state.settings
        secured = cfg.secured_access
        if path in AGENT_READS and scope.get("state", {}).get("agent_read") and scope["method"] == "GET":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        method = scope["method"]
        project = headers.get("x-aegis-project")
        account = headers.get("x-aegis-operator")
        key = headers.get("x-aegis-operator-key")
        profile: dict[str, Any] = {"enforced": secured, "operator_id": None, "person_id": None, "duty_role": None, "projects": []}
        scope.setdefault("state", {})["access_profile"] = profile
        actor: Access | None = None
        ctn = getattr(scope["app"].state, "container", None)
        store = getattr(ctn, "store", None)

        async def audit(status: int, reason: str) -> None:
            if store is not None and hasattr(store, "record_access"):
                await store.record_access(
                    profile["operator_id"],
                    profile["person_id"],
                    (project or "")[:64] or None,
                    actor.revision if actor else None,
                    method,
                    path[:240],
                    status,
                    reason,
                )

        async def deny(code: int, reason: str, message: str) -> None:
            try:
                if secured:
                    await audit(code, reason)
            except Exception:
                log.error("无法登记访问拒绝，权限服务不可用")
            await JSONResponse({"detail": {"code": reason, "message": message}}, status_code=code, headers={"Cache-Control": "no-store"})(
                scope, receive, send
            )

        if any(len(headers.getlist(h)) > 1 for h in ("x-aegis-project", "x-aegis-operator", "x-aegis-operator-key")):
            await deny(400, "E_ACCESS_HEADERS", "不能同时指定多个身份或项目。")
            return
        if not secured:
            if project is not None:
                await deny(403, "E_PROJECT_DISABLED", "项目资料需要启用个人认证。")
                return
            await self.app(scope, receive, send)
            return
        if path == ME and not key:
            await self.app(scope, receive, send)
            return
        auth = getattr(ctn, "operator_auth", None)
        if not key or not account or not re.fullmatch(r"[A-Za-z0-9_-]{4,32}", account):
            await deny(401, "E_OPERATOR_KEY_REQUIRED", "请使用个人编号与令牌登录。")
            return
        if not auth or not auth.available or store is None or not hasattr(store, "access_snapshot"):
            await deny(503, "E_ACCESS_UNAVAILABLE", "个人认证或项目授权台账未就绪。")
            return
        digest = hash_key(key)
        try:
            result = await auth.authenticate(raw_key=key, claimed_operator_id=account)
            if result.identity_kind != "key" or not result.operator:
                await deny(401, "E_OPERATOR_KEY_REQUIRED", "当前身份需要个人令牌。")
                return
            snapshot = await store.access_snapshot(account, digest)
        except OperatorKeyError as exc:
            await deny(401, exc.reason, "个人令牌无效、已停用或与当前身份不符。")
            return
        except Exception:
            await deny(503, "E_ACCESS_UNAVAILABLE", "个人认证或项目授权台账未就绪。")
            return
        if not snapshot:
            await deny(403, "E_PERSON_UNBOUND", "当前账号尚未绑定有效人员。")
            return
        profile.update(snapshot)
        # The offline corpus includes licence-restricted collections in the same
        # shared indexes. Never expose them via a production deployment, including
        # reports or assistant tools that could return excerpts of those inputs.
        if snapshot.get("projects") and (cfg.env == "prod" or not cfg.dataset_research_enabled):
            profile.update(projects=[], research_unavailable=True)
            if project is not None and path != ME:
                await deny(403, "E_RESEARCH_ENVIRONMENT", "当前索引含科研专用资料，请在授权的科研环境中打开。")
                return

        async def valid() -> bool:
            try:
                fresh = await store.access_snapshot(account, digest)
                if path == ME:
                    return fresh == snapshot
                return bool(fresh and actor and select(fresh, project) == actor)
            except Exception:
                return False

        if path != ME:
            actor = select(snapshot, project, valid)
            if actor is None or not route_allowed(path, method, actor):
                await deny(403, "E_ACCESS_FORBIDDEN", "当前身份无此范围的访问权限，请检查值班资格或项目授权。")
                return
            # Reuse the authentication decision only inside this request. Each
            # response body and each protected write still rechecks authority.
            scope["state"]["verified_operator"] = result.operator
        token = request_access.set(actor)
        pending: Message | None = None
        blocked = False
        delivered = 0

        async def guarded(message: Message) -> None:
            nonlocal pending, blocked, delivered
            if blocked:
                return
            if message["type"] == "http.response.start":
                # Keep headers until we know the first bytes are still authorised. This
                # allows a clean 403 even if a download is revoked after preparation.
                pending = message
                return
            if pending is not None:
                await audit(pending["status"], "response")
                if not await valid():
                    blocked = True
                    await deny(403, "E_ACCESS_CHANGED", "权限已变化，请重新选择工作范围。")
                    return
                MutableHeaders(scope=pending)["cache-control"] = "private, no-store"
                await send(pending)
                pending = None
            elif message["type"] == "http.response.body" and message.get("body") and not await valid():
                blocked = True
                await audit(403, "E_ACCESS_CHANGED")
                progress = scope["state"].get("assistant_progress") if path == ASSISTANT + "/chat" else None
                await send({"type": "http.response.body", "body": _revoked_stream(progress, delivered), "more_body": False})
                return
            if path == ASSISTANT + "/chat" and "assistant_progress" in scope["state"]:
                delivered += sum(line.startswith(b"data: ") for line in message.get("body", b"").splitlines())
            await send(message)

        try:
            await self.app(scope, receive, guarded)
        finally:
            request_access.reset(token)
