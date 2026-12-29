"""Request-scoped authority derived on the server, never from an assistant prompt."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any


@dataclass(frozen=True, slots=True)
class Access:
    operator_id: str
    person_id: str
    project_id: str | None
    revision: str
    can_start: bool = False
    can_export: bool = False
    duty_role: str | None = None
    revalidate: Callable[[], Awaitable[bool]] | None = field(default=None, repr=False, compare=False)

    async def valid(self) -> bool:
        return self.revalidate is not None and await self.revalidate()

    def allows(self, name: str) -> bool:
        if self.project_id:
            return name in {"research.query", "action.status"} or (name == "research.start" and self.can_start)
        return bool(self.duty_role) and not name.startswith("research.")

    @property
    def scope_id(self) -> str:
        return f"{self.person_id}:{self.operator_id}:{self.project_id or ''}:{self.revision}"

    def binding(self) -> dict[str, Any]:
        return {"person_id": self.person_id, "project_id": self.project_id, "revision": self.revision}

    def sees_action(self, record: dict[str, Any]) -> bool:
        name = str(record.get("action") or "")
        bound = (record.get("impact_scope") or {}).get("access")
        if not self.allows(name):
            return False
        owner = record.get("operator_id") == self.operator_id
        if self.project_id:
            return owner and name.startswith("research.") and bound == self.binding()
        if not bound and record.get("status") == "proposed":
            return False
        if bound and (bound.get("project_id") or (owner and bound != self.binding())):
            return False
        return owner or self.duty_role in {"lead", "admin"}


request_access: ContextVar[Access | None] = ContextVar("request_access", default=None)


def current_access() -> Access | None:
    return request_access.get()


def scoped_key(key: str | None) -> str | None:
    access = current_access()
    if not key or not access:
        return key
    return sha256(f"{access.scope_id}:{key}".encode()).hexdigest()


def visible_action(record: dict[str, Any] | None) -> bool:
    if not record:
        return False
    access = current_access()
    if access:
        return access.sees_action(record)
    # A downgrade to demo mode must never expose previously secured actions.
    return not (record.get("impact_scope") or {}).get("access")
