"""Research object ownership comes exclusively from the authenticated server context."""

from __future__ import annotations

import sqlite3
from typing import Literal

from aegis.agents.hazards.study_kind import classify_study
from aegis.services.access import current_access


class ProjectStudyError(ValueError):
    """The caller requested an unsupported plan or a stale registration."""


def project_study(request: dict) -> str:
    """Only deterministic, offline studies may run with an authenticated project."""
    access = current_access()
    if not access or not access.project_id or not access.can_start:
        raise PermissionError("当前身份没有创建研究任务的权限。")
    kind = classify_study(request.get("user_request", ""), request.get("study_kind", "auto"))
    if (
        kind not in {"history", "terrain", "susceptibility", "reconstruction"}
        or request.get("task_type", "full_analysis") != "full_analysis"
        or request.get("require_simulation")
        or request.get("preset_scenario_configs")
        or request.get("image_ids")
        or request.get("event_id")
        or "project_id" in request
    ):
        raise ProjectStudyError("项目仅支持离线历史、地形、易发性或事件复原研究。请移除事件号、图片和仿真选项。")
    return kind


def install(db: sqlite3.Connection) -> None:
    # Keep previously imported rows unassigned. An old request_json.project_id
    # was not verified and cannot seed membership or ownership.
    db.execute(
        "CREATE TABLE IF NOT EXISTS research_ownership ("
        "object_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, operator_id TEXT NOT NULL, person_id TEXT NOT NULL)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS research_project_objects ON research_ownership(project_id, object_id)")


def register(db: sqlite3.Connection, object_id: str) -> None:
    """Called inside the same transaction that creates the object."""
    access = current_access()
    if access is None:
        return
    if not access.project_id or not access.can_start:
        raise PermissionError("当前项目不允许写入研究记录")
    db.execute(
        "INSERT INTO research_ownership VALUES (?,?,?,?)",
        (object_id, access.project_id, access.operator_id, access.person_id),
    )


def visibility(kind: Literal["run", "review"]) -> tuple[str, list[str]]:
    """Apply this predicate before loading a row, counting or paginating."""
    access = current_access()
    key, body = ("runs.run_id", "request_json") if kind == "run" else ("review_id", "item_json")
    if access is None:
        return (
            f"{key} NOT IN (SELECT object_id FROM research_ownership) AND "
            f"CASE WHEN json_valid({body}) THEN json_extract({body}, '$.project_id') IS NULL ELSE 0 END",
            [],
        )
    if not access.project_id:
        return "0", []
    return f"{key} IN (SELECT object_id FROM research_ownership WHERE project_id=?)", [access.project_id]
