"""强认证在 API 层的门禁（P4，设计 §14.1.1 / §14.1.3）。

钉四件事：
1. **开关默认关时行为不变**：只带席位头的写动作照样能走（D5「指令即执行」不受影响）；
2. **开关打开后写动作必须带有效令牌**：只带席位头 → 401 `E_OPERATOR_KEY_REQUIRED`；
3. **强认证同时保护读取、提案与复核**，匿名只能读登录状态；
4. **令牌错/席位不匹配 → 401**（"带了但不对"与"没带"是两种事实）。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from aegis.domain.operator import Operator
from aegis.services.access import Access, request_access
from aegis.services.operator_auth import OperatorAuthService, hash_key
from aegis.services.operators import OperatorService


class _FakeOperatorLedger:
    def __init__(self) -> None:
        self.rows = {
            "duty-01": Operator(operator_id="duty-01", display_name="值班员", role="duty"),
            "lead-01": Operator(operator_id="lead-01", display_name="值班长", role="lead"),
            "admin-01": Operator(operator_id="admin-01", display_name="管理员", role="admin"),
        }

    async def upsert_operator(self, operator: Operator) -> Operator:
        self.rows[operator.operator_id] = operator
        return operator

    async def create_operator(self, operator: Operator) -> Operator | None:
        if operator.operator_id in self.rows:
            return None
        self.rows[operator.operator_id] = operator
        return operator

    async def get_operator(self, operator_id: str) -> Operator | None:
        return self.rows.get(operator_id)

    async def list_operators(self, *, active_only: bool = True, limit: int = 200) -> list[Operator]:
        rows = [op for op in self.rows.values() if not active_only or op.active]
        return sorted(rows, key=lambda op: op.operator_id)[:limit]


class _FakeKeyLedger:
    """内存令牌台账：只实现认证路径用到的那几面。"""

    def __init__(self) -> None:
        self.by_hash: dict[str, dict[str, Any]] = {}
        self.attempts: dict[str, dict[str, Any]] = {}

    async def create_operator_key(self, *, key_id: str, operator_id: str, key_hash: str) -> dict[str, Any]:
        row = {"key_id": key_id, "operator_id": operator_id, "active": True, "key_hash": key_hash}
        self.by_hash[key_hash] = row
        return {k: v for k, v in row.items() if k != "key_hash"}

    async def get_operator_key_by_hash(self, key_hash: str) -> dict[str, Any] | None:
        return self.by_hash.get(key_hash)

    async def list_operator_keys(self, operator_id: str) -> list[dict[str, Any]]:
        return []

    async def revoke_operator_key(self, key_id: str) -> bool:
        return False

    async def touch_operator_key(self, key_id: str) -> None:
        return None

    async def get_key_attempts(self, operator_id: str) -> dict[str, Any] | None:
        return self.attempts.get(operator_id)

    async def record_key_failure(self, *, operator_id: str, max_attempts: int, lock_minutes: int) -> dict[str, Any]:
        cur = self.attempts.setdefault(operator_id, {"failed_attempts": 0, "locked_until": None})
        cur["failed_attempts"] += 1
        return {"operator_id": operator_id, **cur}

    async def clear_key_failures(self, operator_id: str) -> None:
        self.attempts[operator_id] = {"failed_attempts": 0, "locked_until": None}


def _settings(*, key_auth: bool) -> Settings:
    return Settings(
        env="test",
        bus_backend="memory",
        store_backend="memory",
        simulator_enabled=False,
        delivery_mode="mock",
        llm_api_key="",
        operator_key_auth_enabled=key_auth,
        dataset_research_enabled=True,
    )


@asynccontextmanager
async def _client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        yield client


async def _build(*, key_auth: bool) -> tuple[PlatformContainer, str]:
    """建容器并签发一把 duty-01 的令牌；返回 (容器, 明文)。"""
    ctn = create_container(_settings(key_auth=key_auth), with_simulator=False)
    await ctn.start()
    operators = OperatorService(_FakeOperatorLedger())
    ctn.operators = operators

    keys = _FakeKeyLedger()
    auth = OperatorAuthService(keys, operators, enabled=key_auth)
    ctn.operator_auth = auth
    issued = await auth.issue_key("duty-01")

    async def snapshot(account, digest):
        if digest != hash_key(issued.plaintext) or account != "duty-01":
            return None
        return {
            "operator_id": account,
            "person_id": "alice",
            "duty_role": "duty",
            "revision": "1",
            "projects": [{"project_id": "geo", "can_start": True, "can_export": False, "revision": "1.1.1"}],
        }

    ctn.store.access_snapshot = snapshot
    ctn.store.record_access = AsyncMock()
    assert hash_key(issued.plaintext) in keys.by_hash
    return ctn, issued.plaintext


class Test开关关时行为不变:
    async def test_只带席位头的写动作照旧(self) -> None:
        """默认关：D5「指令即执行」逐字不变，不强加认证。"""
        ctn, _ = await _build(key_auth=False)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/actions",
                    json={"action": "warning.publish", "params": {"warning_id": "wrn_404"}},
                    headers={"X-Aegis-Operator": "lead-01"},
                )
            # 不是 401——认证不是这道门的职责；业务失败（找不到目标）才是它该报的
            assert response.status_code != 401
        finally:
            await ctn.shutdown()


class Test开关开时写动作要令牌:
    async def test_只带席位头被拒_401(self) -> None:
        ctn, _ = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/actions",
                    json={"action": "warning.publish", "params": {"warning_id": "wrn_404"}},
                    headers={"X-Aegis-Operator": "lead-01"},
                )
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "E_OPERATOR_KEY_REQUIRED"
        finally:
            await ctn.shutdown()

    async def test_带有效令牌放行到业务层(self) -> None:
        ctn, plaintext = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/actions",
                    json={"action": "warning.publish", "params": {"warning_id": "wrn_404"}},
                    headers={
                        "X-Aegis-Operator": "duty-01",
                        "X-Aegis-Operator-Key": plaintext,
                    },
                )
            # 通过了认证门（不是 401），后面是业务判定
            assert response.status_code != 401
        finally:
            await ctn.shutdown()

    async def test_令牌错被拒_401(self) -> None:
        ctn, _ = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/actions",
                    json={"action": "warning.publish", "params": {"warning_id": "wrn_404"}},
                    headers={"X-Aegis-Operator": "duty-01", "X-Aegis-Operator-Key": "aegis_op_bogus"},
                )
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "E_OPERATOR_KEY_INVALID"
        finally:
            await ctn.shutdown()

    async def test_凭证与声称席位不一致被拒_401(self) -> None:
        """拿 duty-01 的令牌声称是 lead-01 = 借别人的席位。"""
        ctn, plaintext = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/actions",
                    json={"action": "warning.publish", "params": {"warning_id": "wrn_404"}},
                    headers={"X-Aegis-Operator": "lead-01", "X-Aegis-Operator-Key": plaintext},
                )
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "E_OPERATOR_KEY_MISMATCH"
        finally:
            await ctn.shutdown()


class Test读动作也受项目限制:
    async def test_capabilities_匿名只读登录状态(self) -> None:
        ctn, _ = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.get("/api/v1/assistant/capabilities")
                login = await client.get("/api/v1/access/me")
            assert response.status_code == 401
            assert "actions" not in response.json()
            assert login.json()["enforced"] and not login.json()["projects"]
        finally:
            await ctn.shutdown()

    async def test_capabilities_席位和令牌缺一不可(self) -> None:
        ctn, key = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.get("/api/v1/assistant/capabilities", headers={"X-Aegis-Operator": "duty-01"})
                assert (await client.get("/api/v1/assistant/capabilities", headers={"X-Aegis-Operator-Key": key})).status_code == 401
                verified = await client.get(
                    "/api/v1/assistant/capabilities", headers={"X-Aegis-Operator-Key": key, "X-Aegis-Operator": "duty-01"}
                )
            assert response.status_code == 401
            assert all(not r["action"].startswith("research.") for r in verified.json()["actions"])
            assert verified.json()["strong_auth"] is True
            assert verified.json()["key_verified"] is True
            assert key not in verified.text
        finally:
            await ctn.shutdown()


def _frames(body: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            rows.append(json.loads(line[len("data: ") :]))
    return rows


class TestChat路径写动作也要令牌:
    async def test_只带席位头经chat发写动作被拒且不产生提案(self) -> None:
        """P0 复现：/chat 漏了强身份闸，仅声明身份就能落一张提案（脏数据），
        受保护入口应在启动流式响应之前就返回 401。"""
        ctn, _ = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/chat",
                    json={"message": "演练一次"},
                    headers={"X-Aegis-Operator": "duty-01"},
                )
                frames = _frames(response.text)
            assert not any(frame.get("type") == "proposal" for frame in frames), frames
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "E_OPERATOR_KEY_REQUIRED"
        finally:
            await ctn.shutdown()

    async def test_带有效令牌经chat发写动作正常产生提案(self) -> None:
        """对照：带有效令牌时 chat 写动作不被误杀，正常落提案。"""
        ctn, plaintext = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/chat",
                    json={"message": "演练一次"},
                    headers={"X-Aegis-Operator": "duty-01", "X-Aegis-Operator-Key": plaintext},
                )
                frames = _frames(response.text)
            assert any(frame.get("type") == "proposal" for frame in frames), frames
        finally:
            await ctn.shutdown()

    async def test_强认证开启时匿名经chat读动作不能绕过权限(self) -> None:
        ctn, _ = await _build(key_auth=True)
        try:
            async with _client(ctn) as client:
                response = await client.post(
                    "/api/v1/assistant/chat",
                    json={"message": "在线智能体有几个"},
                )
                frames = _frames(response.text)
            assert response.status_code == 401 and not frames
        finally:
            await ctn.shutdown()


@pytest.fixture
def research_owner():
    token = request_access.set(Access("duty-01", "alice", "geo", "1.1.1", can_start=True))
    try:
        yield
    finally:
        request_access.reset(token)


async def test_review_page_is_bounded_and_stable_during_edits(monkeypatch, research_owner) -> None:
    from aegis.services.review import store as reviews

    store = reviews.ReviewStore()
    monkeypatch.setattr(reviews, "_review_store", store)
    monkeypatch.setattr(reviews, "_now", lambda: "2026-12-27T01:00:00+00:00")
    ids = sorted(
        (store.create(event_id="evt", hazard_type="landslide", region="波密", ai_analysis={}, ai_advice={})["review_id"] for _ in range(5)),
        reverse=True,
    )
    ctn, _key = await _build(key_auth=True)
    path = "/api/v1/hazards/reviews"
    params = {"status": "ai_draft", "limit": 2}
    try:
        async with _client(ctn) as client:
            client.headers.update({"X-Aegis-Operator": "duty-01", "X-Aegis-Operator-Key": _key, "X-Aegis-Project": "geo"})
            first = (await client.get(path, params=params)).raise_for_status().json()
            assert first["total"] == 5 and first["count"] == 2
            assert [r["review_id"] for r in first["items"]] == ids[:2]
            assert "ai_analysis" not in first["items"][0]
            store.act(ids[1], action="approve", reviewer="audit")
            params["after"] = first["next_after"]
            second = (await client.get(path, params=params)).raise_for_status().json()
            assert second["total"] == 4
            assert [r["review_id"] for r in second["items"]] == ids[2:4]
            last = (await client.get(path, params={**params, "after": second["next_after"]})).raise_for_status().json()
            assert last["items"][0]["review_id"] == ids[-1] and last["next_after"] is None
            for extra in ({"status": "published"}, {"after": "bad"}, {"limit": 101}):
                assert (await client.get(path, params={**params, **extra})).status_code == 422
    finally:
        await ctn.shutdown()
        store.close()


async def test_review_requires_authenticated_actor_and_rejects_stale_revision(monkeypatch, research_owner) -> None:
    from aegis.services.review import store as reviews

    store = reviews.ReviewStore()
    monkeypatch.setattr(reviews, "_review_store", store)
    row = store.create(event_id="evt", hazard_type="landslide", region="波密", ai_analysis={}, ai_advice={"advice": [{"text": "原件"}]})
    ctn, key = await _build(key_auth=True)
    path = f"/api/v1/hazards/reviews/{row['review_id']}/actions"
    payload = {"action": "approve", "reviewer": "untrusted", "expected_revision": 1}
    headers = {"X-Aegis-Operator": "duty-01", "X-Aegis-Project": "geo"}
    try:
        async with _client(ctn) as client:
            assert (await client.post(path, json=payload, headers=headers)).status_code == 401
            headers["X-Aegis-Operator-Key"] = key
            result = await client.post(path, json=payload, headers=headers)
            assert result.status_code == 200
            assert result.json()["reviewer"] == "duty-01"
            conflict = await client.post(path, json={**payload, "action": "reject"}, headers=headers)
            assert conflict.status_code == 409
            assert store.get(row["review_id"]) == result.json()
            summary = (await client.get("/api/v1/hazards/reviews?compact=true", headers=headers)).json()["items"][0]
            assert summary["status"] == "reviewed" and "ai_advice" not in summary
            approved = {**payload, "action": "publish", "expected_revision": 2}
            published = (await client.post(path, json=approved, headers=headers)).raise_for_status().json()
            assert published["published_at"]
            for action in ("reject", "publish"):
                blocked = await client.post(path, json={**payload, "action": action, "expected_revision": 3}, headers=headers)
                assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "E_REVIEW_PUBLISHED"
            revision = {**payload, "action": "revise", "expected_revision": 3}
            draft = (await client.post(path, json=revision, headers=headers)).raise_for_status().json()
            assert draft["revision_of"] == row["review_id"] and draft["status"] == "ai_draft"
            assert draft["history"][0]["actor"] == "duty-01"
            assert store.get(row["review_id"]) == published
    finally:
        await ctn.shutdown()
