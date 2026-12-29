"""Manage verified people and project grants with an administrator's PostgreSQL connection.

Run from backend after applying migrations. Never put a personal key in an argument.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Any

from aegis.domain.operator import Operator, OperatorRole
from aegis.persistence import operators
from aegis.persistence.postgres import PostgresStore
from aegis.services.operator_auth import OperatorAuthService
from aegis.services.operators import OperatorService
from aegis.storage.store import operator_key_port, operator_ledger_port


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="通过显式指定的 AEGIS_PG_DSN 管理已核实的人员与项目授权")
    commands = cli.add_subparsers(dest="cmd", required=True)
    bind = commands.add_parser("bind", help="绑定账号，禁止改变既有人员归属")
    bind.add_argument("operator")
    bind.add_argument("person")
    bind.add_argument("--duty", choices=["yes", "no"], required=True)
    bind.add_argument("--new-name", help="仅用于新账号，创建为普通角色")
    project = commands.add_parser("project", help="登记新项目")
    project.add_argument("project")
    project.add_argument("name")
    grant = commands.add_parser("grant", help="设置完整项目权限，默认只读，不会赋予值班权")
    grant.add_argument("project")
    grant.add_argument("person")
    grant.add_argument("--start", action="store_true")
    grant.add_argument("--export", action="store_true")
    grant.add_argument("--expires", type=datetime.fromisoformat, help="带时区的 ISO 8601 到期时间")
    revoke = commands.add_parser("revoke", help="撤销人员在指定项目的所有资格")
    revoke.add_argument("project")
    revoke.add_argument("person")
    issue = commands.add_parser("issue-key", help="为有效的已绑定账号签发个人令牌，仅在终端显示一次")
    issue.add_argument("operator")
    return cli


async def apply(conn: Any, args: argparse.Namespace) -> None:
    if args.cmd == "bind":
        if args.new_name:
            new = Operator(operator_id=args.operator, display_name=args.new_name, role=OperatorRole.DUTY)
            if not await operators.create_operator(conn, new):
                raise ValueError("账号已存在。请单独核实其归属。")
        if not await conn.fetchval("SELECT active FROM operators WHERE operator_id=$1 FOR UPDATE", args.operator):
            raise ValueError("账号不存在或已停用")
        person = await conn.fetchval(
            """INSERT INTO access_people (operator_id, person_id, duty_enabled)
            VALUES ($1,$2,$3) ON CONFLICT (operator_id) DO UPDATE SET duty_enabled=EXCLUDED.duty_enabled
            WHERE access_people.person_id=EXCLUDED.person_id RETURNING person_id""",
            args.operator,
            args.person,
            args.duty == "yes",
        )
        if not person:
            raise ValueError("不允许把账号转给另一个人")
    elif args.cmd == "project":
        await conn.execute("INSERT INTO research_projects(project_id,name) VALUES($1,$2)", args.project, args.name)
    elif args.cmd == "grant":
        if args.expires and (args.expires.tzinfo is None or args.expires <= datetime.now(UTC)):
            raise ValueError("请指定带时区的未来到期时间")
        if not await conn.fetchval(
            "SELECT 1 FROM access_people JOIN operators USING(operator_id) WHERE person_id=$1 AND active", args.person
        ):
            raise ValueError("该人员尚无有效账号")
        if not await conn.fetchval("SELECT active FROM research_projects WHERE project_id=$1 FOR UPDATE", args.project):
            raise ValueError("项目不存在或已停用")
        await conn.execute(
            """INSERT INTO research_memberships(project_id,person_id,can_start,can_export,expires_at)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT (project_id,person_id) DO UPDATE
            SET active=true,can_start=EXCLUDED.can_start,can_export=EXCLUDED.can_export,expires_at=EXCLUDED.expires_at""",
            args.project,
            args.person,
            args.start,
            args.export,
            args.expires,
        )
    elif args.cmd == "revoke":
        if not await conn.fetchval(
            """UPDATE research_memberships SET active=false
            WHERE project_id=$1 AND person_id=$2 AND active RETURNING true""",
            args.project,
            args.person,
        ):
            raise ValueError("不存在有效的成员记录")
    else:
        raise ValueError("未知授权操作")


async def main() -> None:
    cli = parser()
    args = cli.parse_args()
    dsn = os.environ.get("AEGIS_PG_DSN")
    if not dsn:
        cli.error("请显式配置管理连接 AEGIS_PG_DSN")
    if args.cmd == "issue-key" and not sys.stdout.isatty():
        cli.error("请在可信的交互式终端签发，勿将个人令牌写入日志")
    store = PostgresStore(dsn=dsn)
    try:
        pool = await store.connect(start_buffer=False)
        async with pool.acquire() as conn, conn.transaction():
            if args.cmd == "issue-key":
                if not await conn.fetchval(
                    """SELECT active FROM operators JOIN access_people USING(operator_id)
                    WHERE operator_id=$1 FOR SHARE""",
                    args.operator,
                ):
                    raise ValueError("请先核实人员并绑定有效账号")
                auth = OperatorAuthService(operator_key_port(store), OperatorService(operator_ledger_port(store)), enabled=True)
                key = await auth.issue_key(args.operator)
                print(f"{key.key.key_id} {key.plaintext}")
            else:
                await apply(conn, args)
        print("授权操作已完成")
    finally:
        await store.close()


if __name__ == "__main__":
    asyncio.run(main())
