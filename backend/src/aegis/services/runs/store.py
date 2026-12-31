"""异步研判任务的**持久化**存储（阶段 19 / P2）。

【为什么用 SQLite 而不是内存字典】
  页面刷新要能恢复任务；进程重启后任务记录也应当还在（并如实标记"中断"）。
  标准库 `sqlite3` 足够，不引入新依赖。

【只存事实】
  · `runs`：一次任务的请求、状态、各 Agent 状态、已完成 Agent 的交付物、最终结果；
  · `run_events`：Manager 真实上报的进度事件（谁开始、谁跑完、谁被判失败、返工）。
  不存任何"推算出来的进度"——没有定时器写的假状态。
"""

from __future__ import annotations

import builtins
import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aegis.services.access import current_access
from aegis.services.runs import ownership

#: 任务状态（对外词表）
PENDING = "pending"
RUNNING = "running"
COMPLETED = "completed"
PARTIAL = "partial"
FAILED = "failed"

_TERMINAL = {COMPLETED, PARTIAL, FAILED}


@dataclass(frozen=True, slots=True)
class RunFilters:
    """范围、状态与 UTC 创建时间均在分页前约束，结束边界不含。"""

    run_id: str | None = None
    regions: tuple[str, ...] | None = None
    hazard_type: str | None = None
    status: str | None = None
    created_from: datetime | None = None
    created_before: datetime | None = None
    unscoped_only: bool = False
    include_outcome: bool = False
    study_kind: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def default_path() -> Path:
    configured = (os.environ.get("AEGIS_HAZARD_RUNS_DB") or "").strip()
    if configured:
        return Path(configured)
    cwd_path = Path("data/runs/hazard_runs.sqlite")
    if cwd_path.parent.exists() or Path("data").exists():
        return cwd_path
    # src/aegis/services/runs → backend
    return Path(__file__).resolve().parents[4] / "data" / "runs" / "hazard_runs.sqlite"


class RunStore:
    """任务存储（线程安全；同一进程多线程读写）。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path else default_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._owner = uuid.uuid4().hex
        self._lock = threading.Lock()
        # Only immutable, projected summary rows. No raw reports or write decisions.
        self._summary_rows: dict[tuple, list[sqlite3.Row]] = {}
        self._summary_version: tuple[int, int] | None = None
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    task_status TEXT DEFAULT '',
                    hazard_type TEXT DEFAULT '',
                    region TEXT DEFAULT '',
                    user_request TEXT DEFAULT '',
                    request_json TEXT DEFAULT '{}',
                    agent_states_json TEXT DEFAULT '{}',
                    partial_json TEXT DEFAULT '{}',
                    result_json TEXT DEFAULT '{}',
                    error TEXT DEFAULT '',
                    human_review_required INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS run_imports (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
                    origin TEXT NOT NULL,
                    imported_at TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    at TEXT NOT NULL,
                    event_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_leases (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
                    owner TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_receipts (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
                    receipt_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, id);
                CREATE INDEX IF NOT EXISTS idx_runs_recent ON runs(created_at DESC, run_id DESC);
                """
            )
            ownership.install(self._conn)
            self._conn.commit()

    # ------------------------------------------------------------------ 写
    def create(self, *, request: dict, hazard_type: str = "", region: str = "", user_request: str = "", run_id: str | None = None) -> dict:
        run_id = run_id or f"run_{uuid.uuid4().hex[:16]}"
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO runs (run_id, status, hazard_type, region, user_request, request_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, PENDING, hazard_type, region, user_request, json.dumps(request, ensure_ascii=False), now, now),
            )
            self._conn.execute("INSERT INTO run_leases VALUES (?, ?, ?)", (run_id, self._owner, time.time() + 90))
            ownership.register(self._conn, run_id)
            row = self._conn.execute("SELECT *, NULL AS origin FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return self._row(row)

    def heartbeat(self, run_id: str) -> bool:
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE run_leases SET expires_at=? WHERE run_id=? AND owner=?",
                (time.time() + 90, run_id, self._owner),
            )
            return updated.rowcount == 1

    def _update(self, run_id: str, *, receipt: dict | None = None, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self._lock, self._conn:
            updated = self._conn.execute(
                f"UPDATE runs SET {assignments} WHERE run_id=? AND EXISTS (SELECT 1 FROM run_leases WHERE run_id=runs.run_id AND owner=?)",
                [*fields.values(), run_id, self._owner],
            )
            if updated.rowcount and receipt is not None:
                self._conn.execute("INSERT INTO run_receipts VALUES (?,?)", (run_id, json.dumps(receipt, ensure_ascii=False)))
            if updated.rowcount and fields.get("status") in _TERMINAL:
                self._conn.execute("DELETE FROM run_leases WHERE run_id=?", (run_id,))

    def set_status(self, run_id: str, status: str, *, task_status: str | None = None, error: str | None = None) -> None:
        fields: dict[str, Any] = {"status": status}
        if task_status is not None:
            fields["task_status"] = task_status
        if error is not None:
            fields["error"] = error
        if status in _TERMINAL:
            fields["finished_at"] = _now()
        self._update(run_id, **fields)

    def set_agent_states(self, run_id: str, states: dict) -> None:
        self._update(run_id, agent_states_json=json.dumps(states, ensure_ascii=False))

    def set_partial(self, run_id: str, agent: str, deliverable: dict) -> None:
        with self._lock:
            row = self._conn.execute("SELECT partial_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            partial = json.loads(row["partial_json"]) if row and row["partial_json"] else {}
            partial[agent] = deliverable
            self._conn.execute(
                "UPDATE runs SET partial_json = ?, updated_at = ? WHERE run_id = ? AND EXISTS "
                "(SELECT 1 FROM run_leases WHERE run_id=runs.run_id AND owner=?)",
                (json.dumps(partial, ensure_ascii=False), _now(), run_id, self._owner),
            )
            self._conn.commit()

    def set_result(
        self, run_id: str, payload: dict, *, task_status: str = "", human_review_required: bool = False, receipt: dict | None = None
    ) -> None:
        self._update(
            run_id,
            receipt=receipt,
            result_json=json.dumps(payload, ensure_ascii=False),
            task_status=task_status,
            human_review_required=1 if human_review_required else 0,
        )

    def append_event(self, run_id: str, event: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO run_events (run_id, at, event_json) SELECT ?,?,? WHERE EXISTS "
                "(SELECT 1 FROM run_leases WHERE run_id=? AND owner=?)",
                (run_id, _now(), json.dumps(event, ensure_ascii=False), run_id, self._owner),
            )
            self._conn.commit()

    # ------------------------------------------------------------------ 读
    def evidence(self, run_id: str) -> dict | None:
        from aegis.services.runs.evidence import unavailable

        where, args = ownership.visibility("run")
        with self._lock:
            row = self._conn.execute(
                f"SELECT status, receipt_json FROM runs LEFT JOIN run_receipts USING(run_id) WHERE run_id=? AND {where}",
                (run_id, *args),
            ).fetchone()
        if row is None:
            return None
        if row["receipt_json"]:
            return json.loads(row["receipt_json"])
        pending = row["status"] in (PENDING, RUNNING)
        return unavailable(run_id, "研究尚未结束，暂无输入回执。" if pending else "本次任务没有登记来源回执，不使用当前版本补推。")

    def get(self, run_id: str) -> dict | None:
        where, args = ownership.visibility("run")
        with self._lock:
            row = self._conn.execute(
                f"SELECT runs.*, origin FROM runs LEFT JOIN run_imports USING(run_id) WHERE run_id=? AND {where}", (run_id, *args)
            ).fetchone()
        return self._row(row) if row else None

    def summaries(self, limit: int = 20, *, filters: RunFilters | None = None) -> builtins.list[dict]:
        f = filters or RunFilters()
        visibility, args = ownership.visibility("run")
        conditions = [visibility]
        outcome = ""
        kind_sql = "CASE WHEN json_valid(request_json) THEN json_extract(request_json, '$.study_kind') END"
        if f.study_kind:
            conditions.append(f"{kind_sql} = ?")
            args.append(f.study_kind)
        if f.unscoped_only:
            conditions.append("runs.run_id NOT IN (SELECT object_id FROM research_ownership)")
        if f.include_outcome:
            outcome = (
                ", CASE WHEN status IN ('completed', 'partial') AND json_valid(result_json) "
                "THEN json_extract(result_json, '$.final_report.assessment_outcome.label') END AS outcome"
                ", CASE WHEN status='partial' AND json_valid(result_json) "
                "THEN substr(json_extract(result_json, '$.final_report.study.summary'),1,140) END AS partial_summary"
            )
        if f.regions is not None:
            if not f.regions:
                return []
            marks = ",".join("?" for _ in f.regions)
            conditions.append(f"replace(replace(trim(region), ' ', ''), '　', '') COLLATE NOCASE IN ({marks})")
            args.extend(f.regions)
        for column, value in (("run_id", f.run_id), ("hazard_type", f.hazard_type), ("status", f.status)):
            if value is not None:
                conditions.append(f"{column} = ?")
                args.append(value)
        for op, bound in ((">=", f.created_from), ("<", f.created_before)):
            if bound is not None:
                conditions.append(f"created_at {op} ?")
                args.append(bound.astimezone(UTC).isoformat())
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self._lock:
            # Same-connection writes and other connections' commits use different
            # SQLite counters. A transaction can still roll back, so never memoize it.
            scope = current_access()
            cacheable = bool(scope and scope.project_id and f.include_outcome and 0 < limit <= 50 and not self._conn.in_transaction)
            if cacheable and scope:
                version = self._conn.total_changes, self._conn.execute("PRAGMA data_version").fetchone()[0]
                if version != self._summary_version:
                    self._summary_rows.clear()
                    self._summary_version = version
                key = (scope.person_id, scope.operator_id, scope.project_id, scope.revision, f, int(limit))
                if key in self._summary_rows:
                    return [{**dict(row), "human_review_required": bool(row["human_review_required"])} for row in self._summary_rows[key]]
            rows = self._conn.execute(
                "SELECT run_id, status, task_status, hazard_type, region, created_at, finished_at, human_review_required"
                ", CASE WHEN json_valid(request_json) THEN json_extract(request_json, '$.input_version') END AS input_version"
                f", origin, {kind_sql} AS study_kind{outcome} FROM runs LEFT JOIN run_imports USING(run_id){where}"
                " ORDER BY created_at DESC, run_id DESC LIMIT ?",
                (*args, int(limit)),
            ).fetchall()
            if cacheable and scope:
                if len(self._summary_rows) >= 64:
                    del self._summary_rows[next(iter(self._summary_rows))]
                self._summary_rows[key] = rows
        return [{**dict(row), "human_review_required": bool(row["human_review_required"])} for row in rows]

    def list(self, limit: int = 20) -> builtins.list[dict]:
        where, args = ownership.visibility("run")
        with self._lock:
            rows = self._conn.execute(
                "SELECT runs.*, origin FROM runs LEFT JOIN run_imports USING(run_id) "
                f"WHERE {where} ORDER BY created_at DESC, run_id DESC LIMIT ?",
                (*args, int(limit)),
            ).fetchall()
        return [self._row(row) for row in rows]

    def events(self, run_id: str, limit: int = 100) -> builtins.list[dict]:
        where, args = ownership.visibility("run")
        with self._lock:
            rows = self._conn.execute(
                f"SELECT at,event_json FROM run_events JOIN runs USING(run_id) WHERE run_id=? AND {where} ORDER BY id DESC LIMIT ?",
                (run_id, *args, int(limit)),
            ).fetchall()
        out = []
        for row in reversed(rows):
            try:
                event = json.loads(row["event_json"])
            except ValueError:
                continue
            event["at"] = row["at"]
            out.append(event)
        return out

    def mark_interrupted(self) -> int:
        """Only reap missing/expired owners. Fence late writes in the same transaction."""
        now = _now()
        expired = "status IN (?, ?) AND NOT EXISTS (SELECT 1 FROM run_leases WHERE run_id=runs.run_id AND expires_at>?)"
        with self._lock, self._conn:
            # list/status periodically check leases. Even an UPDATE matching
            # zero rows would need an exclusive commit lock against readers.
            if self._conn.execute(f"SELECT 1 FROM runs WHERE {expired} LIMIT 1", (PENDING, RUNNING, time.time())).fetchone() is None:
                return 0
            # Test the lease again in the UPDATE so renewal between statements wins.
            cursor = self._conn.execute(
                f"UPDATE runs SET status=?, error=?, finished_at=?, updated_at=? WHERE {expired}",
                (FAILED, "执行进程中断，已完成的交付物仍保留", now, now, PENDING, RUNNING, time.time()),
            )
            self._conn.execute("DELETE FROM run_leases WHERE run_id IN (SELECT run_id FROM runs WHERE status=?)", (FAILED,))
            return cursor.rowcount or 0

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        def _load(key: str, default: Any) -> Any:
            raw = row[key]
            if not raw:
                return default
            try:
                return json.loads(raw)
            except ValueError:
                return default

        return {
            "run_id": row["run_id"],
            "origin": row["origin"],
            "status": row["status"],
            "task_status": row["task_status"],
            "hazard_type": row["hazard_type"],
            "region": row["region"],
            "user_request": row["user_request"],
            "request": _load("request_json", {}),
            "agent_states": _load("agent_states_json", {}),
            "partial": _load("partial_json", {}),
            "result": _load("result_json", {}),
            "error": row["error"],
            "human_review_required": bool(row["human_review_required"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }

    def close(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM run_leases WHERE owner=?", (self._owner,))
            self._conn.commit()
            self._conn.close()


__all__ = ["COMPLETED", "FAILED", "PARTIAL", "PENDING", "RUNNING", "RunFilters", "RunStore", "default_path"]
