"""建议人工审核（AI 结果、审核结果、发布结果三态分离）。

【三态语义（必须分清）】
  - `ai_draft`    ：多智能体研判 + 大模型生成的**原始建议**，未经人审；对外不可当正式建议；
  - `reviewed`    ：人工改过/通过后的**审核结果**（未经发布）；
  - `published`   ：最终对外展示的**正式建议**（只有审核通过后才允许）。

  每次动作都追加到 `history`，保留：AI 原始研判、AI 原始建议（含知识库引用）、
  人工修改内容、审核人员、审核时间、状态迁移、驳回/修改理由。

【存储】与研究任务共享 SQLite 文件。独立创建的测试实例默认只使用内存。
"""

from __future__ import annotations

import builtins
import copy
import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from aegis.services.access import current_access
from aegis.services.runs import ownership

DRAFT = "ai_draft"
REVIEWED = "reviewed"
PUBLISHED = "published"
REJECTED = "rejected"
PENDING = "pending_more_evidence"

_VALID_ACTIONS = {"approve", "modify", "reject", "regenerate", "publish", "request_more_evidence", "revise"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ReviewArchived(Exception):
    """归档草稿只供追溯，不可进入审核或发布流程。"""


class ReviewPublished(Exception):
    """发布快照不可在原审核单上改写。"""


class ReviewConflict(Exception):
    """调用方打开草稿后已有其他审核动作。"""


class ReviewStore:
    """按审核编号保存快照。跨进程修改同一单时串行读取、变更和写回。"""

    def __init__(self, path: Path | None = None) -> None:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path) if path else ":memory:", check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS hazard_reviews ("
            "review_id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at TEXT NOT NULL, item_json TEXT NOT NULL)"
        )
        # 归档草稿只通过原编号读取。与日常队列表分开，避免影响计数、分页和审批。
        self._db.execute("CREATE TABLE IF NOT EXISTS archived_hazard_reviews (review_id TEXT PRIMARY KEY, item_json TEXT NOT NULL)")
        ownership.install(self._db)
        for columns in ("status, created_at DESC, review_id DESC", "created_at DESC, review_id DESC"):
            prefix = "by_status" if columns.startswith("status") else "all"
            self._db.execute(f"CREATE INDEX IF NOT EXISTS reviews_{prefix} ON hazard_reviews ({columns})")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _save(self, item: dict) -> None:
        self._db.execute(
            "INSERT INTO hazard_reviews VALUES (?, ?, ?, ?) ON CONFLICT(review_id) DO UPDATE SET "
            "status = excluded.status, item_json = excluded.item_json",
            (item["review_id"], item["status"], item["created_at"], json.dumps(item, ensure_ascii=False)),
        )

    def create(
        self,
        *,
        event_id: str,
        hazard_type: str,
        region: str,
        ai_analysis: dict,
        ai_advice: dict,
        run_id: str = "",
        kind: str = "advice",
    ) -> dict:
        """登记一张待审单：AI 研判 + AI 建议 + 知识库引用原样快照。"""
        review_id = f"rev_{uuid.uuid4().hex[:16]}"
        item = {
            "review_id": review_id,
            "event_id": event_id,
            "run_id": run_id,
            "kind": kind,
            "hazard_type": hazard_type,
            "region": region,
            "status": DRAFT,
            # AI 原始结果（不可变快照，供对照）
            "ai_analysis": copy.deepcopy(ai_analysis),
            "ai_advice": copy.deepcopy(ai_advice),
            "knowledge_refs": copy.deepcopy(ai_advice.get("knowledge_refs") or []),
            # 当前生效的建议内容（审核后可改）
            "advice": copy.deepcopy(ai_advice.get("advice") or []),
            "reviewer": "",
            "reviewer_note": "",
            "created_at": _now(),
            "reviewed_at": "",
            "published_at": "",
            "history": [
                {
                    "at": _now(),
                    "action": "created",
                    "actor": "system",
                    "note": "AI 研判与建议生成完成，等待人工审核",
                    "status": DRAFT,
                }
            ],
        }
        with self._lock, self._db:
            ownership.register(self._db, review_id)
            self._save(item)
        return copy.deepcopy(item)

    def get(self, review_id: str) -> dict | None:
        where, args = ownership.visibility("review")
        with self._lock:
            row = self._db.execute(f"SELECT item_json FROM hazard_reviews WHERE review_id=? AND {where}", (review_id, *args)).fetchone()
            if row:
                return json.loads(row[0])
            # Imported review archives have no verified owner.
            if current_access() is not None:
                return None
            archived = self._db.execute(
                f"SELECT item_json FROM archived_hazard_reviews WHERE review_id=? AND {where}", (review_id, *args)
            ).fetchone()
        return {**json.loads(archived[0]), "archived": True} if archived else None

    def list(self, *, status: str | None = None) -> builtins.list[dict]:
        where, args = ownership.visibility("review")
        query = f"SELECT item_json FROM hazard_reviews WHERE {where}"
        if status:
            query += " AND status = ?"
            args.append(status)
        with self._lock:
            rows = self._db.execute(query + " ORDER BY created_at DESC, review_id DESC", args).fetchall()
        return [json.loads(row[0]) for row in rows]

    def summaries(self, *, status: str | None = None) -> builtins.list[dict]:
        return self.summary_page(status=status, limit=None)["items"]

    def summary_page(self, *, status: str | None, limit: int | None, after: str | None = None) -> dict:
        """Read only the requested summaries. A cursor survives a status change of its boundary row."""
        if limit is not None and not 1 <= limit <= 100:
            raise ValueError("每页可读取 1 至 100 条审核单")
        predicate, scope_args = ownership.visibility("review")
        where = [predicate]
        if status:
            where.append("status = ?")
            scope_args.append(status)
        args: builtins.list[str | int] = [*scope_args]
        count_sql = "SELECT count(*) FROM hazard_reviews WHERE " + " AND ".join(where)
        if after:
            scope, timestamp, review_id = after.split("|")
            if scope != (status or "*") or not review_id.startswith("rev_") or len(review_id) != 20:
                raise ValueError("审核游标与当前队列不符")
            datetime.fromisoformat(timestamp)
            where.append("(created_at, review_id) < (?, ?)")
            args.extend((timestamp, review_id))
        query = (
            "SELECT review_id, status, created_at, "
            "json_extract(item_json, '$.run_id') AS run_id, json_extract(item_json, '$.kind') AS kind, "
            "json_extract(item_json, '$.hazard_type') AS hazard_type, json_extract(item_json, '$.region') AS region "
            "FROM hazard_reviews"
        )
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY created_at DESC, review_id DESC"
        if limit is not None:
            query += " LIMIT ?"
            args.append(limit + 1)
        with self._lock, self._db:
            # Count and page share one read snapshot across worker processes.
            self._db.execute("BEGIN")
            total = self._db.execute(count_sql, scope_args).fetchone()[0] if limit else None
            cursor = self._db.execute(query, args)
            columns = [col[0] for col in cursor.description]
            items = [dict(zip(columns, row, strict=True)) for row in cursor]
        next_after = None
        if limit is not None and len(items) > limit:
            items.pop()
            last = items[-1]
            next_after = f"{status or '*'}|{last['created_at']}|{last['review_id']}"
        return {"count": len(items), "total": len(items) if total is None else total, "items": items, "next_after": next_after}

    def act(
        self,
        review_id: str,
        *,
        action: str,
        reviewer: str,
        advice: builtins.list[dict] | None = None,
        note: str = "",
        expected_revision: int | None = None,
    ) -> dict | None:
        """执行一次审核动作并留痕。非法动作 / 不存在 → None。"""
        if action not in _VALID_ACTIONS:
            return None
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            item = self.get(review_id)
            if item is None:
                return None
            if item.get("archived"):
                raise ReviewArchived
            if expected_revision is not None and len(item["history"]) != expected_revision:
                raise ReviewConflict
            published = item["status"] == PUBLISHED or bool(item.get("published_at"))
            if action == "revise":
                if not published:
                    raise ReviewConflict
                # One direct successor per published snapshot, even across workers/retries.
                successor = "rev_" + uuid.uuid5(uuid.NAMESPACE_URL, "aegis-review:" + review_id).hex[:16]
                existing = self.get(successor)
                if existing:
                    return existing
                now = _now()
                draft = {
                    **item,
                    "review_id": successor,
                    "revision_of": review_id,
                    "status": DRAFT,
                    "created_at": now,
                    "reviewed_at": "",
                    "published_at": "",
                    "reviewer": "",
                    "reviewer_note": "",
                    "history": [
                        {"at": now, "action": "revise", "actor": reviewer, "note": note, "status": DRAFT, "revision_of": review_id}
                    ],
                }
                ownership.register(self._db, successor)
                self._save(draft)
                return draft
            if published:
                raise ReviewPublished
            self._apply(item, action, reviewer, advice, note)
            self._save(item)
            return item

    @staticmethod
    def _apply(item: dict, action: str, reviewer: str, advice: builtins.list[dict] | None, note: str) -> None:
        prev_status = item["status"]
        if action == "approve":
            item["status"] = REVIEWED
            item["reviewed_at"] = _now()
        elif action == "modify":
            # 人工修改：写入人工改后的建议，状态为已审核（修改本身即人工审核结果）
            if advice is not None:
                item["advice"] = copy.deepcopy(advice)
            item["status"] = REVIEWED
            item["reviewed_at"] = _now()
        elif action == "reject":
            item["status"] = REJECTED
            item["reviewed_at"] = _now()
        elif action == "regenerate":
            # 要求重新生成：回到草稿但保留历史；真正的再生成由调用方触发
            item["status"] = DRAFT
        elif action == "request_more_evidence":
            # 证据不足：保留草稿内容，状态转"待补证据"，不可发布
            item["status"] = PENDING
        elif action == "publish":
            # 只有已审核（reviewed）才能发布；草稿直接发布 → 拒绝
            if prev_status != REVIEWED:
                item["history"].append(
                    {
                        "at": _now(),
                        "action": "publish_rejected",
                        "actor": reviewer,
                        "note": f"发布被拒：当前状态 {prev_status} 不是已审核，必须先审核通过",
                        "status": prev_status,
                    }
                )
                return
            item["status"] = PUBLISHED
            item["published_at"] = _now()

        item["reviewer"] = reviewer
        if note:
            item["reviewer_note"] = note
        item["history"].append(
            {
                "at": _now(),
                "action": action,
                "actor": reviewer,
                "note": note,
                "status": item["status"],
                "previous_status": prev_status,
            }
        )


_review_store: ReviewStore | None = None
_store_lock = threading.Lock()


def get_review_store() -> ReviewStore:
    global _review_store
    with _store_lock:
        if _review_store is None:
            from aegis.services.runs.store import default_path

            _review_store = ReviewStore(default_path())
        return _review_store


__all__ = ["DRAFT", "PENDING", "PUBLISHED", "REJECTED", "REVIEWED", "ReviewStore", "get_review_store"]
