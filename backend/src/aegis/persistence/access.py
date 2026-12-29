"""PostgreSQL access snapshot for an authenticated seat. Re-read on every boundary."""

from typing import Any

SQL = """
SELECT o.operator_id,p.person_id,o.role,p.duty_enabled,p.revision,
       pr.project_id, pr.name, pr.revision AS project_rev,
       m.can_start,m.can_export,m.revision AS member_rev
FROM operators o JOIN access_people p USING(operator_id)
JOIN operator_keys k ON k.operator_id=o.operator_id AND k.active AND k.key_hash=$2
LEFT JOIN research_memberships m ON m.person_id=p.person_id AND m.active
    AND (m.expires_at IS NULL OR m.expires_at>clock_timestamp())
LEFT JOIN research_projects pr ON pr.project_id=m.project_id AND pr.active
WHERE o.active AND o.operator_id=$1
AND NOT EXISTS (SELECT 1 FROM operator_key_attempts a WHERE a.operator_id=o.operator_id AND a.locked_until>clock_timestamp())
ORDER BY pr.project_id
"""


async def snapshot(pool: Any, account: str, digest: str) -> dict[str, Any] | None:
    rows = await pool.fetch(SQL, account, digest)
    if not rows:
        return None
    actor = rows[0]
    return {
        "enforced": True,
        "operator_id": account,
        "person_id": actor["person_id"],
        "duty_role": actor["role"] if actor["duty_enabled"] else None,
        "revision": str(actor["revision"]),
        "projects": [
            {
                "project_id": r["project_id"],
                "name": r["name"],
                "can_start": r["can_start"],
                "can_export": r["can_export"],
                "revision": f"{r['revision']}.{r['project_rev']}.{r['member_rev']}",
            }
            for r in rows
            if r["project_id"]
        ],
    }


async def record(
    pool: Any,
    account: str | None,
    person: str | None,
    project: str | None,
    revision: str | None,
    method: str,
    resource: str,
    status: int,
    reason: str,
) -> None:
    await pool.execute(
        """INSERT INTO access_decisions(operator_id,person_id,project_id,revision,method,resource,status,reason)
           VALUES($1,$2,$3,$4,$5,$6,$7,$8)""",
        account,
        person,
        project,
        revision,
        method,
        resource,
        status,
        reason,
    )
