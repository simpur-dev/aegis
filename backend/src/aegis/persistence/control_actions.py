"""动作执行记录的 SQL 侧：状态机 + 乐观迁移，不做权限判定。

为什么每个迁移都写成 `UPDATE ... WHERE status=...`：确认、撤销、过期三条路都可能被并发触发
（两个人同时点确认、确认与过期同时到），"先查后改"会让两个请求都通过。命中 0 行就是"没抢到"，
调用方据此返回 409，而不是覆盖别人的结果。

`result`/`error`/`impact_scope`/`resolved_args` 都是 jsonb：参数直接传 Python 对象，
建连时注册的 orjson 编解码器负责序列化（自己 `json.dumps` 会再包一层引号）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

_COLUMNS = (
    "action_id, operator_id, action, space_id, utterance, resolved_args, status, "
    "idempotency_key, impact_scope, result, error, expires_at, created_at, updated_at, "
    "review_required, reviewers"
)
REVOKE_WINDOW_SECONDS = 60
STUCK_AFTER_SECONDS = 600


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def action_from_row(row: Any) -> dict[str, Any]:
    return {
        "action_id": str(row["action_id"]),
        "operator_id": str(row["operator_id"]),
        "action": str(row["action"]),
        "space_id": None if row["space_id"] is None else str(row["space_id"]),
        "utterance": str(row["utterance"] or ""),
        "resolved_args": dict(row["resolved_args"] or {}),
        "status": str(row["status"]),
        "idempotency_key": None if row["idempotency_key"] is None else str(row["idempotency_key"]),
        "impact_scope": dict(row["impact_scope"] or {}),
        "result": None if row["result"] is None else dict(row["result"]),
        "error": None if row["error"] is None else dict(row["error"]),
        "expires_at": _iso(row["expires_at"]),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        # 012：双人复核票。jsonb 由建连时注册的 orjson 解码器还原成 Python 对象，
        # 与内存台账返回的形状保持一致（见 storage/store.py::ControlActionStore）。
        "review_required": int(row["review_required"]),
        "reviewers": list(row["reviewers"] or []),
    }


async def create_proposed(
    pool: Any,
    *,
    action_id: str,
    operator_id: str,
    action: str,
    space_id: str | None,
    utterance: str,
    resolved_args: dict[str, Any],
    impact_scope: dict[str, Any],
    expires_in_seconds: int,
    idempotency_key: str | None,
    review_required: int = 0,
) -> tuple[dict[str, Any], bool]:
    """落一条 `proposed`。返回 (记录, 是否幂等重放)。

    幂等键冲突时不覆盖：直接返回首次那条，`replayed=True`——重复提交同一件事不该产生第二个提案。
    `review_required=2` 时该动作要两名不同席位复核；默认 0 保持 D5「指令即执行」不变。
    """
    row = await pool.fetchrow(
        f"""
        INSERT INTO control_actions
            (action_id, operator_id, action, space_id, utterance, resolved_args, status,
             idempotency_key, impact_scope, expires_at, review_required)
        VALUES ($1, $2, $3, $4, $5, $6, 'proposed', $7, $8, now() + make_interval(secs => $9), $10)
        ON CONFLICT (idempotency_key) DO NOTHING
        RETURNING {_COLUMNS}
        """,
        action_id,
        operator_id,
        action,
        space_id,
        utterance[:500],
        resolved_args,
        idempotency_key,
        impact_scope,
        int(expires_in_seconds),
        int(review_required),
    )
    if row is not None:
        return action_from_row(row), False
    existing = await pool.fetchrow(f"SELECT {_COLUMNS} FROM control_actions WHERE idempotency_key = $1", idempotency_key)
    if existing is None:  # 冲突但不是幂等键（理论上不可能）：如实报错，别静默返回空
        raise RuntimeError("control_actions 写入冲突且找不到原记录")
    return action_from_row(existing), True


async def confirm_action(pool: Any, action_id: str) -> dict[str, Any] | None:
    """`proposed → executing`。命中 0 行 = 已被处置、已过期或不存在。

    复核票不够的动作**不能**从这条路绕过：数据库自己挡一次，不依赖调用方记得判。
    第二票的迁移由 `review_action` 在同一条 UPDATE 里完成，那时状态已是 `executing`，
    本函数自然也不会重复命中。
    """
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions SET status = 'executing', updated_at = now()
        WHERE action_id = $1 AND status = 'proposed'
          AND (expires_at IS NULL OR expires_at > now())
          AND (review_required = 0 OR jsonb_array_length(reviewers) >= review_required)
        RETURNING {_COLUMNS}
        """,
        action_id,
    )
    return None if row is None else action_from_row(row)


async def review_action(pool: Any, action_id: str, reviewer: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
    """记一票复核，返回 (记录, 是否已凑齐并执行)。

    一条 UPDATE 同时做三件事：追加票、判是否到数、决定是否迁到 `executing`。
    两个值班长同时点第二票时，行锁让后一个在 `status='proposed'` 的重检查里落空，
    因此只会执行一次——这正是 FR-4.4「一人一票、不重复」要的语义。

    `NOT EXISTS (... jsonb_array_elements ...)` 保证同一个席位不能投第二票；
    过期动作也不收票，与 `confirm_action` 同一口径。
    """
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions
        SET reviewers = reviewers || $2::jsonb,
            status = CASE
                WHEN jsonb_array_length(reviewers) + 1 >= review_required THEN 'executing'
                ELSE 'proposed'
            END,
            updated_at = now()
        WHERE action_id = $1
          AND status = 'proposed'
          AND review_required > 0
          AND (expires_at IS NULL OR expires_at > now())
          AND NOT EXISTS (
              SELECT 1 FROM jsonb_array_elements(reviewers) AS vote
              WHERE vote->>'operator_id' = $3::text
                 OR COALESCE(vote->>'person_id',vote->>'operator_id') = $4::text
          )
          AND ($5::boolean IS FALSE OR (
              EXISTS (
                  SELECT 1 FROM access_people p JOIN operators o USING (operator_id)
                  WHERE p.operator_id = control_actions.operator_id AND o.active AND p.duty_enabled
                    AND p.person_id = impact_scope->'access'->>'person_id'
                    AND p.revision::text = impact_scope->'access'->>'revision'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM jsonb_array_elements(reviewers || $2::jsonb) AS v
                  WHERE NOT EXISTS (
                      SELECT 1 FROM access_people p JOIN operators o USING (operator_id)
                      WHERE p.operator_id = v->>'operator_id' AND o.active AND p.duty_enabled
                        AND p.person_id = v->>'person_id' AND p.revision::text = v->>'revision'
                        AND o.role = v->>'role'
                  )
              )
          ))
        RETURNING {_COLUMNS}
        """,
        action_id,
        [reviewer],
        str(reviewer["operator_id"]),
        str(reviewer.get("person_id") or reviewer["operator_id"]),
        "person_id" in reviewer,
    )
    if row is None:
        return None
    record = action_from_row(row)
    return record, record["status"] == "executing"


async def mark_executed(pool: Any, action_id: str, result: dict[str, Any]) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions SET status = 'executed', result = $2, error = NULL, updated_at = now()
        WHERE action_id = $1 AND status = 'executing'
        RETURNING {_COLUMNS}
        """,
        action_id,
        result,
    )
    return None if row is None else action_from_row(row)


async def mark_failed(pool: Any, action_id: str, error: dict[str, Any]) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions SET status = 'failed', error = $2, updated_at = now()
        WHERE action_id = $1 AND status = 'executing'
        RETURNING {_COLUMNS}
        """,
        action_id,
        error,
    )
    return None if row is None else action_from_row(row)


async def revoke_action(pool: Any, action_id: str) -> dict[str, Any] | None:
    """只有 `proposed/executed` 且落在 60 秒窗口内可撤销。"""
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions SET status = 'revoked', updated_at = now()
        WHERE action_id = $1 AND status IN ('proposed', 'executed')
          AND updated_at > now() - make_interval(secs => $2)
        RETURNING {_COLUMNS}
        """,
        action_id,
        REVOKE_WINDOW_SECONDS,
    )
    return None if row is None else action_from_row(row)


async def get_action(pool: Any, action_id: str) -> dict[str, Any] | None:
    row = await pool.fetchrow(f"SELECT {_COLUMNS} FROM control_actions WHERE action_id = $1", action_id)
    return None if row is None else action_from_row(row)


async def cancel_proposal(pool: Any, action_id: str) -> dict[str, Any] | None:
    """取消仍可确认的提案。确认与取消争用同一行。"""
    row = await pool.fetchrow(
        f"""
        UPDATE control_actions SET status = 'revoked', updated_at = now()
        WHERE action_id = $1 AND status = 'proposed'
          AND (expires_at IS NULL OR expires_at > now())
        RETURNING {_COLUMNS}
        """,
        action_id,
    )
    return None if row is None else action_from_row(row)


async def list_actions(pool: Any, *, operator_id: str | None = None, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 200))
    clauses: list[str] = []
    args: list[Any] = []
    if operator_id:
        args.append(operator_id)
        clauses.append(f"operator_id = ${len(args)}")
    if status:
        args.append(status)
        clauses.append(f"status = ${len(args)}")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    args.append(capped)
    rows = await pool.fetch(
        f"SELECT {_COLUMNS} FROM control_actions{where} ORDER BY created_at DESC LIMIT ${len(args)}",
        *args,
    )
    return [action_from_row(row) for row in rows]


async def expire_actions(pool: Any) -> int:
    status = await pool.execute(
        "UPDATE control_actions SET status = 'expired', updated_at = now() WHERE status = 'proposed' AND expires_at < now()"
    )
    return _affected(status)


async def recover_stuck(pool: Any) -> int:
    """进程在 `executing` 中被重启：超时未收尾的标记失败，错误码写 `process_restart`。"""
    status = await pool.execute(
        """
        UPDATE control_actions
        SET status = 'failed',
            error = '{"code": "process_restart", "message": "执行中进程重启，结果未知"}'::jsonb,
            updated_at = now()
        WHERE status = 'executing' AND updated_at < now() - make_interval(secs => $1)
        """,
        STUCK_AFTER_SECONDS,
    )
    return _affected(status)


def _affected(command_status: str) -> int:
    """asyncpg 的 `execute()` 返回 `UPDATE n`；解析不出就按 0，不猜。"""
    try:
        return int(str(command_status).rsplit(" ", 1)[-1])
    except (TypeError, ValueError):
        return 0
