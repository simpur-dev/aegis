"""S2 request authority. The production-sized PostgreSQL checks complement these race tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.datastructures import Headers
from starlette.types import Message

from aegis.api.access import AccessMiddleware, route_allowed, select
from aegis.api.app import create_app
from aegis.config import Settings
from aegis.services.access import current_access, request_access, scoped_key, visible_action


def profile(revision="1"):
    return {
        "operator_id": "dual",
        "person_id": "alice",
        "revision": "1",
        "duty_role": "lead",
        "projects": [
            {"project_id": "alpha", "can_start": True, "can_export": True, "revision": revision},
            {"project_id": "beta", "can_start": False, "can_export": False, "revision": "2"},
        ],
    }


@pytest.mark.parametrize(
    ("path", "method", "eligible"),
    [
        ("warnings", "GET", {None}),
        ("datasets/lineage", "GET", {None}),
        ("events/stream", "GET", {None}),
        ("operators/seat/keys", "POST", set()),
        ("hazards/runs", "GET", {"alpha", "beta"}),
        ("hazards/runs", "POST", {"alpha"}),
        ("hazards/runs/run_123/export", "GET", {"alpha"}),
        ("hazards/reports/export", "POST", set()),
        ("hazards/reviews/rev/actions", "POST", {"alpha"}),
        ("assistant/chat", "POST", {None, "alpha", "beta"}),
    ],
)
def test_project_permissions_do_not_stack(path, method, eligible):
    assert select(profile(), "unassigned") is None
    for p in (None, "alpha", "beta"):
        actor = select(profile(), p)
        assert actor and route_allowed("/api/v1/" + path, method, actor) is (p in eligible)


def test_foreign_proposals_and_old_grants_do_not_revive():
    alpha = select(profile(), "alpha")
    assert alpha
    rec = {"action": "research.start", "operator_id": "dual", "impact_scope": {"access": alpha.binding()}}
    keys = set()
    for p, rev in ((None, "1"), ("alpha", "1"), ("beta", "1"), ("alpha", "3")):
        actor = select(profile(rev), p)
        token = request_access.set(actor)
        try:
            assert visible_action(rec) == (actor == alpha)
            keys.add(scoped_key("same-key"))
            assert actor and actor.allows("research.query") == bool(p)
            assert actor.allows("warning.publish") == (not p)
        finally:
            request_access.reset(token)
    assert not visible_action(rec)
    assert len(keys) == 4


@pytest.mark.parametrize("after_first", [True, False])
async def test_revocation_during_response(after_first):
    store = SimpleNamespace(access_snapshot=AsyncMock(return_value=profile()), record_access=AsyncMock())
    auth = SimpleNamespace(available=True, authenticate=AsyncMock(return_value=SimpleNamespace(identity_kind="key", operator=True)))
    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=SimpleNamespace(secured_access=True, env="test", dataset_research_enabled=True),
            container=SimpleNamespace(store=store, operator_auth=auth),
        )
    )
    scope = {
        "type": "http",
        "app": app,
        "method": "GET",
        "path": "/api/v1/hazards/runs",
        "headers": [(b"x-aegis-operator", b"dual"), (b"x-aegis-operator-key", b"opaque"), (b"x-aegis-project", b"alpha")],
    }
    messages: list[Message] = []

    async def record(msg):
        messages.append(msg)

    async def downstream(scope, receive, send):
        assert current_access() == select(profile(), "alpha")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        if after_first:
            await send({"type": "http.response.body", "body": b"visible", "more_body": True})
        store.access_snapshot.return_value = profile("revoked-then-reissued")
        await send({"type": "http.response.body", "body": b"never deliver", "more_body": True})
        await send({"type": "http.response.body", "body": b"no more", "more_body": False})

    await AccessMiddleware(downstream)(scope, AsyncMock(), record)
    assert messages[0]["status"] == (200 if after_first else 403)
    assert "no-store" in Headers(scope=messages[0])["cache-control"]
    assert not messages[-1].get("more_body")
    body = b"".join(m.get("body", b"") for m in messages)
    assert b"never deliver" not in body and b"no more" not in body
    assert (b"visible" in body) == after_first
    assert store.record_access.await_args.args[-1] == "E_ACCESS_CHANGED"
    assert current_access() is None


@pytest.mark.parametrize(("env", "enabled"), [("prod", True), ("prod", False), ("dev", False)])
async def test_restricted_index_unavailable_outside_research_environment(env, enabled):
    from starlette.responses import JSONResponse

    store = SimpleNamespace(access_snapshot=AsyncMock(return_value=profile()), record_access=AsyncMock())
    auth = SimpleNamespace(available=True, authenticate=AsyncMock(return_value=SimpleNamespace(identity_kind="key", operator=True)))
    cfg = SimpleNamespace(secured_access=True, env=env, dataset_research_enabled=enabled)
    app = SimpleNamespace(state=SimpleNamespace(settings=cfg, container=SimpleNamespace(store=store, operator_auth=auth)))

    async def downstream(scope, receive, send):
        scope["app"] = app

        async def respond(scope, receive, send):
            await JSONResponse(scope["state"]["access_profile"])(scope, receive, send)

        await AccessMiddleware(respond)(scope, receive, send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=downstream), base_url="http://test") as client:
        client.headers.update({"X-Aegis-Operator": "dual", "X-Aegis-Operator-Key": "opaque"})
        me = (await client.get("/api/v1/access/me")).json()
        assert not me["projects"] and me["research_unavailable"] and me["duty_role"] == "lead"
        assert (await client.get("/api/v1/warnings")).status_code == 200
        client.headers.update({"X-Aegis-Project": "alpha"})
        for endpoint in ("assistant/capabilities", "hazards/runs"):
            assert (await client.get("/api/v1/" + endpoint)).status_code == 403


async def test_internal_agent_secret_is_limited_to_read_only_knowledge_routes():
    cfg = Settings(env="test", operator_key_auth_enabled=True, service_token="shared")
    knowledge = SimpleNamespace(recall=AsyncMock(return_value=[]))
    container = SimpleNamespace(agent_read_token="private-agent", store=None, settings=cfg, knowledge=knowledge)
    app = create_app(cfg, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        headers = {"Authorization": "Bearer private-agent"}
        assert (await client.get("/api/v1/cases/recall", headers=headers)).status_code == 200
        assert (await client.post("/api/v1/cases/recall", headers=headers)).status_code == 401
        for path in ("warnings", "hazards/runs", "assistant/capabilities"):
            assert (await client.get("/api/v1/" + path, headers=headers)).status_code == 401
        assert (await client.get("/api/v1/cases/recall", headers={"Authorization": "Bearer shared"})).status_code == 401
        knowledge.recall.assert_awaited_once()
        assert (
            await client.get(
                "/api/v1/access/me", headers=[("X-Aegis-Token", "shared"), ("X-Aegis-Project", "alpha"), ("X-Aegis-Project", "beta")]
            )
        ).status_code == 400
