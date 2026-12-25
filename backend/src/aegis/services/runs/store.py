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
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: 任务状态（对外词表）
PENDING = "pending"
RUNNING = "running"
COMPLETED = "completed"
PARTIAL = "partial"
FAILED = "failed"

_TERMINAL = {COMPLETED, PARTIAL, FAILED}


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
        self._lock = threading.Lock()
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
                CREATE TABLE IF NOT EXISTS run_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    at TEXT NOT NULL,
                    event_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, id);
                """
            )
            self._conn.commit()

    # ------------------------------------------------------------------ 写
    def create(self, *, request: dict, hazard_type: str = "", region: str = "", user_request: str = "", run_id: str | None = None) -> dict:
        run_id = run_id or f"run_{uuid.uuid4().hex[:16]}"
        now = _now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runs (run_id, status, hazard_type, region, user_request, request_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, PENDING, hazard_type, region, user_request, json.dumps(request, ensure_ascii=False), now, now),
            )
            self._conn.commit()
        return self.get(run_id) or {}

    def _update(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [*fields.values(), run_id]
        with self._lock:
            self._conn.execute(f"UPDATE runs SET {assignments} WHERE run_id = ?", values)
            self._conn.commit()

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
                "UPDATE runs SET partial_json = ?, updated_at = ? WHERE run_id = ?",
                (json.dumps(partial, ensure_ascii=False), _now(), run_id),
            )
            self._conn.commit()

    def set_result(self, run_id: str, payload: dict, *, task_status: str = "", human_review_required: bool = False) -> None:
        self._update(
            run_id,
            result_json=json.dumps(payload, ensure_ascii=False),
            task_status=task_status,
            human_review_required=1 if human_review_required else 0,
        )

    def append_event(self, run_id: str, event: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO run_events (run_id, at, event_json) VALUES (?, ?, ?)",
                (run_id, _now(), json.dumps(event, ensure_ascii=False)),
            )
            self._conn.commit()

    # ------------------------------------------------------------------ 读
    def get(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row(row) if row else None

    def summaries(self, limit: int = 20) -> builtins.list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id, status, task_status, hazard_type, region, created_at, finished_at, human_review_required "
                "FROM runs ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [{**dict(row), "human_review_required": bool(row["human_review_required"])} for row in rows]

    def list(self, limit: int = 20) -> builtins.list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
        return [self._row(row) for row in rows]

    def events(self, run_id: str, limit: int = 100) -> builtins.list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, event_json FROM run_events WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                (run_id, int(limit)),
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
        """进程重启后，仍处于 pending/running 的任务如实标记为失败（中断）。"""
        now = _now()
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE runs SET status = ?, error = ?, finished_at = ?, updated_at = ? WHERE status IN (?, ?)",
                (FAILED, "任务在进程重启时中断；已完成 Agent 的交付物仍保留在 deliverables 里", now, now, PENDING, RUNNING),
            )
            self._conn.commit()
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
            self._conn.close()


__all__ = ["COMPLETED", "FAILED", "PARTIAL", "PENDING", "RUNNING", "RunStore", "default_path"]
