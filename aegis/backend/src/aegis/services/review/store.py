"""建议人工审核（AI 结果、审核结果、发布结果三态分离）。

【三态语义（必须分清）】
  - `ai_draft`    ：多智能体研判 + 大模型生成的**原始建议**，未经人审；对外不可当正式建议；
  - `reviewed`    ：人工改过/通过后的**审核结果**（未经发布）；
  - `published`   ：最终对外展示的**正式建议**（只有审核通过后才允许）。

  每次动作都追加到 `history`，保留：AI 原始研判、AI 原始建议（含知识库引用）、
  人工修改内容、审核人员、审核时间、状态迁移、驳回/修改理由。

【存储】进程内存储（与平台 `storge` 的 read-model 口径一致；需持久化时换后端，不改契约）。
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from typing import Any

DRAFT = "ai_draft"
REVIEWED = "reviewed"
PUBLISHED = "published"
REJECTED = "rejected"
PENDING = "pending_more_evidence"

_VALID_ACTIONS = {"approve", "modify", "reject", "regenerate", "publish", "request_more_evidence"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ReviewStore:
    """审核单存储（内存实现，线程内使用；契约稳定，便于替换为持久化实现）。"""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def create(
        self,
        *,
        event_id: str,
        hazard_type: str,
        region: str,
        ai_analysis: dict,
        ai_advice: dict,
    ) -> dict:
        """登记一张待审单：AI 研判 + AI 建议 + 知识库引用原样快照。"""
        review_id = f"rev_{uuid.uuid4().hex[:16]}"
        item = {
            "review_id": review_id,
            "event_id": event_id,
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
        self._items[review_id] = item
        return copy.deepcopy(item)

    def get(self, review_id: str) -> dict | None:
        item = self._items.get(review_id)
        return copy.deepcopy(item) if item is not None else None

    def list(self, *, status: str | None = None) -> list[dict]:
        items = [copy.deepcopy(i) for i in self._items.values()]
        if status:
            items = [i for i in items if i["status"] == status]
        return sorted(items, key=lambda i: i["created_at"], reverse=True)

    def act(
        self,
        review_id: str,
        *,
        action: str,
        reviewer: str,
        advice: list[dict] | None = None,
        note: str = "",
    ) -> dict | None:
        """执行一次审核动作并留痕。非法动作 / 不存在 → None。"""
        if action not in _VALID_ACTIONS:
            return None
        item = self._items.get(review_id)
        if item is None:
            return None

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
                return copy.deepcopy(item)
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
        return copy.deepcopy(item)


#: 进程内单例（容器装配可替换）。
_review_store = ReviewStore()


def get_review_store() -> ReviewStore:
    return _review_store


__all__ = ["DRAFT", "PENDING", "PUBLISHED", "REJECTED", "REVIEWED", "ReviewStore", "get_review_store"]
