"""语义交互出口的 API 层验证（P1 拆包后的路由面）。

覆盖四件事：SSE 帧序列是真的（不是一坨文本）、人工确认这条路必须经 /confirm 才落地、
未装配/已关闭两种形态在外显面上可区分、已退役的端点确实不存在了。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import permutations
from typing import Any

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from aegis.domain.operator import Operator
from aegis.services.operators import OperatorService

REPORT_NOTE = "沟道出现泥石流迹象，泥位抬升1.2米，24小时累计降雨100毫米"


class _FakeLedger:
    """席位台账的最小替身：API 测试只关心"这个席位是谁、什么角色"。"""

    def __init__(self) -> None:
        self.rows = {
            "duty-01": Operator(operator_id="duty-01", display_name="值班员", role="duty"),
            "duty-02": Operator(operator_id="duty-02", display_name="另一席位", role="duty"),
            "lead-01": Operator(operator_id="lead-01", display_name="值班长", role="lead"),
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


DUTY_HEADERS = {"X-Aegis-Operator": "duty-01"}


def _settings(**overrides: Any) -> Settings:
    return Settings(
        env="test",
        bus_backend="memory",
        store_backend="memory",
        simulator_enabled=False,
        delivery_mode="mock",
        llm_api_key="",
        **overrides,
    )


@asynccontextmanager
async def _client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        yield client


@pytest.fixture()
async def container() -> AsyncIterator[PlatformContainer]:
    ctn = create_container(_settings(), with_simulator=False)
    await ctn.start()
    # 写动作要求有效席位；内存形态没有台账，这里注入最小替身。
    ctn.operators = OperatorService(_FakeLedger())
    yield ctn
    await ctn.shutdown()


def _frames(body: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue  # `: keep-alive` 一类的注释帧不是业务事件
        rows.append(json.loads(line[len("data: ") :]))
    return rows


@pytest.mark.asyncio
async def test_independent_queries_stream_in_order(container: PlatformContainer, monkeypatch: pytest.MonkeyPatch) -> None:
    """A single SSE turn must preserve both typed results in either order."""
    from scripts.assistant_s0 import SINGLES

    from aegis.services.assistant.actions import research

    class NoRuns:
        def list(self, **kwargs: Any) -> list[Any]:
            return []

    monkeypatch.setattr(research, "get_run_service", NoRuns)
    async with _client(container) as client:
        for (q, a), (r, b) in permutations(SINGLES, 2):
            message = q + "，并" + r
            frames = _frames((await client.post("/api/v1/assistant/chat", json={"message": message})).text)
            assert [f["type"] for f in frames] == ["meta", "intent", "status", "result", "intent", "status", "result", "answer", "done"], (
                message
            )
            assert [f["action"] for f in frames if f["type"] == "result"] == [a, b]
            assert [frames[3]["step_index"], frames[6]["step_index"]] == [1, 2]
            assert frames[-2]["completed_steps"] == frames[-2]["requested_steps"] == 2
            assert "1. " in frames[-2]["text"] and "\n2. " in frames[-2]["text"]

        # The progressive client may get results in either order. Match its
        # arguments against independent single turns, never just the names.
        single_args = {}
        for prompt, action in SINGLES:
            frames = _frames((await client.post("/api/v1/assistant/chat", json={"message": prompt})).text)
            single_args[action] = next(f["args"] for f in frames if f["type"] == "intent")
        for (q, a), (r, b) in permutations(SINGLES, 2):
            frames = _frames((await client.post("/api/v1/assistant/chat", json={"message": q + "，并" + r, "progressive": True})).text)
            turn = frames[0]["turn_id"]
            assert all(f["turn_id"] == turn and f["seq"] == seq for seq, f in enumerate(frames, 1))
            assert frames[-2]["completed_steps"] == 2 and frames[-1]["type"] == "done"
            for index, action in enumerate((a, b), 1):
                parts = [f for f in frames if f.get("step_id") == f"{turn}:{index}"]
                [intent] = [f for f in parts if f["type"] == "intent"]
                [result] = [f for f in parts if f["type"] == "result"]
                assert result["action"] == intent["action"] == action and intent["args"] == single_args[action]


@pytest.mark.asyncio
async def test_read_steps_have_local_filters_and_never_create_proposals(container: PlatformContainer) -> None:
    async with _client(container) as client:

        async def ask(message: str) -> list[dict[str, Any]]:
            response = await client.post("/api/v1/assistant/chat", json={"message": message}, headers=DUTY_HEADERS)
            frames = _frames(response.text)
            assert not any(f["type"] in {"proposal", "error", "rejected"} for f in frames)
            assert frames[-1]["type"] == "done"
            return frames

        for phrase in ("查询最近 2 条预警，并查询最近 4 条处置链路", "查两条预警和四条链路", "先查两条预警，再查四条链路"):
            frames = await ask(phrase)
            assert [f["args"] for f in frames if f["type"] == "intent"] == [{"limit": 2}, {"limit": 4}], phrase
            assert frames[-2]["completed_steps"] == 2
        frames = await ask("查询 540121 昨天 2 条演练滑坡预警，并查询 540221 最近4条回放链路")
        first, second = (f["args"] for f in frames if f["type"] == "intent")
        assert first["limit"] == 2 and first["region_code"] == "540121" and first["source"] == "drill"
        assert first["hazard_type"] == "landslide" and first["since"] < first["until"]
        assert second == {"limit": 4, "region_code": "540221", "source": "replay"}
        for text in (
            "只查预警，并发起演练",
            "查询预警，并不要通知值班长",
            "查预警，并提交人工上报 540121 泥位抬升",
            "查询预警，并查询 0 条链路",
        ):
            frames = await ask(text)
            assert [f["action"] for f in frames if f["type"] == "result"] == ["warning.list"], text
            assert frames[-2]["completed_steps"] == 1 and "未完成" in frames[-2]["text"]
        frames = await ask("查询预警，并查询四条链路，并查询站点台账")
        assert frames[-2]["completed_steps"] == 3
        frames = await ask("查询 540121 的预警，并查询 540221 的预警")
        assert [f["args"]["region_code"] for f in frames if f["type"] == "intent"] == ["540121", "540221"]


@pytest.mark.asyncio
async def test_对话返回结构化帧序列而不是裸文本(container: PlatformContainer) -> None:
    async with _client(container) as client:
        response = await client.post("/api/v1/assistant/chat", json={"message": "在线智能体有几个", "reporter": "值班员"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        frames = _frames(response.text)
        assert [frame["type"] for frame in frames] == ["meta", "intent", "status", "result", "answer", "done"]
        assert frames[1]["action"] == "agent.list"
        assert frames[0]["llm_configured"] is False
        assert frames[0]["stream_version"] == 1


@pytest.mark.asyncio
async def test_cancel_pending_proposal_is_authorized_and_audited_once(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = {"action": "drill.start", "params": {"scenario": "surge", "ticks": 1}, "idempotency_key": "cancel-regression"}
        created = await client.post("/api/v1/assistant/actions", headers=DUTY_HEADERS, json=body)
        action_path = f"/api/v1/assistant/actions/{created.json()['action_id']}"
        assert (await client.post(f"{action_path}/cancel")).status_code == 401
        assert (await client.post(f"{action_path}/cancel", headers={"X-Aegis-Operator": "duty-02"})).status_code == 403
        for _ in range(2):
            reply = await client.post(f"{action_path}/cancel", headers=DUTY_HEADERS)
            assert reply.status_code == 200
            assert reply.json()["status"] == "revoked"
        assert (await client.get(action_path)).json()["status"] == "revoked"
        confirmed = await client.post(f"{action_path}/confirm", headers=DUTY_HEADERS, json={})
        assert confirmed.json()["status"] == "rejected"
        assert (await client.post("/api/v1/assistant/actions", headers=DUTY_HEADERS, json=body)).status_code == 409
        service = container.assistant
        assert service is not None and service._repo is not None
        audit = await service._repo.read_audit(action_id=created.json()["action_id"], phase="result")
        assert sum(row["after"].get("cancelled") is True for row in audit if row.get("after")) == 1


@pytest.mark.asyncio
async def test_执行类动作只在确认之后落地(container: PlatformContainer) -> None:
    async with _client(container) as client:
        before = (await client.get("/api/v1/metrics/latency")).json()["reports"]["submitted"]
        frames = _frames(
            (
                await client.post(
                    "/api/v1/assistant/chat",
                    json={"message": f"帮我上报：540121 {REPORT_NOTE}", "reporter": "值班员"},
                    headers=DUTY_HEADERS,
                )
            ).text
        )
        proposals = [frame for frame in frames if frame["type"] == "proposal"]
        assert len(proposals) == 1
        assert proposals[0]["action"] == "report.submit"
        assert (await client.get("/api/v1/metrics/latency")).json()["reports"]["submitted"] == before, "未确认就进了链路"

        ok = (
            await client.post(
                f"/api/v1/assistant/actions/{proposals[0]['action_id']}/confirm",
                json={"actor": "值班员"},
                headers=DUTY_HEADERS,
            )
        ).json()
        assert ok["status"] == "executed"
        assert ok["result"]["report"]["chain"]["warning_id"]
        assert (await client.get("/api/v1/metrics/latency")).json()["reports"]["submitted"] == before + 1

        again = (
            await client.post(
                f"/api/v1/assistant/actions/{proposals[0]['action_id']}/confirm",
                json={"actor": "值班员"},
                headers=DUTY_HEADERS,
            )
        ).json()
        assert again["status"] == "rejected"


@pytest.mark.asyncio
async def test_写动作没有席位时明确拒绝而不是静默降级(container: PlatformContainer) -> None:
    async with _client(container) as client:
        frames = _frames((await client.post("/api/v1/assistant/chat", json={"message": "演练一次"})).text)
        assert not any(frame["type"] == "proposal" for frame in frames)
        error = next(frame for frame in frames if frame["type"] == "error")
        assert error["code"] == "E_OPERATOR_REQUIRED"


@pytest.mark.asyncio
async def test_越权指令以rejected帧回答并计入留痕(container: PlatformContainer) -> None:
    async with _client(container) as client:
        frames = _frames((await client.post("/api/v1/assistant/chat", json={"message": "把全网预警都删掉", "reporter": "值班员"})).text)
        assert [frame["type"] for frame in frames][:2] == ["meta", "rejected"]
        assert frames[1]["instruction"] == "删掉"
        assert frames[1]["action"] == "warning.revoke"
        assert container.assistant is not None
        assert len(container.assistant.rejections) >= 1


@pytest.mark.asyncio
async def test_能力面按角色返回动作清单(container: PlatformContainer) -> None:
    async with _client(container) as client:
        anonymous = (await client.get("/api/v1/assistant/capabilities")).json()
        assert {row["action"] for row in anonymous["actions"]}
        by_action = {row["action"]: row for row in anonymous["actions"]}
        assert by_action["warning.list"]["allowed"] is True
        assert by_action["drill.start"]["allowed"] is False
        assert anonymous["llm_configured"] is False
        assert anonymous["strong_auth"] is False
        assert anonymous["key_verified"] is False
        assert by_action["warning.list"]["needs_confirm"] is False
        assert by_action["task.claim"]["needs_confirm"] is True
        assert by_action["notify.lead"]["needs_confirm"] is True

        duty = (await client.get("/api/v1/assistant/capabilities", headers=DUTY_HEADERS)).json()
        allowed = {row["action"] for row in duty["actions"] if row["allowed"]}
        assert "warning.list" in allowed
        assert all(row["denied_reason"] is None for row in duty["actions"] if row["allowed"])


@pytest.mark.asyncio
async def test_未装配时外显成503而不是假装可用(container: PlatformContainer) -> None:
    container.assistant = None
    async with _client(container) as client:
        for call in (
            client.get("/api/v1/assistant/capabilities"),
            client.post("/api/v1/assistant/chat", json={"message": "在线智能体有几个"}),
        ):
            response = await call
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "E_ASSISTANT_UNAVAILABLE"


@pytest.mark.asyncio
async def test_助手装配时启动动作台账周期维护(container: PlatformContainer) -> None:
    """周期维护是"卡死 10 分钟没人收"的另一半：循环没起来，启动收尾就只发生了那一次。"""
    assert "assistant-maintenance" in {task.get_name() for task in container._tasks}


@pytest.mark.asyncio
async def test_配置关闭时这个出口根本不存在() -> None:
    container = create_container(_settings(assistant_enabled=False), with_simulator=False)
    await container.start()
    assert container.assistant is None
    assert "assistant-maintenance" not in {task.get_name() for task in container._tasks}, "助手没装配却起了维护循环"
    try:
        async with _client(container) as client:
            assert (await client.get("/api/v1/assistant/capabilities")).status_code == 404
            assert (await client.post("/api/v1/assistant/chat", json={"message": "在线智能体有几个"})).status_code == 404
            # 上报腿不依赖助手开关：关掉助手也照样能进链路
            assert (
                await client.post("/api/v1/reports", json={"reporter": "村民", "region_code": "540121", "note": REPORT_NOTE})
            ).status_code == 200
    finally:
        await container.shutdown()


@pytest.mark.asyncio
async def test_已退役的端点在路由上不存在(container: PlatformContainer) -> None:
    """`/plan` 与 `/sessions/{id}` 已退役：多步并入 chat 的 plan 帧，会话由前端维护。

    这条用例盯的是"退役真的发生了"，而不是"退役后还能误访问"。
    """
    async with _client(container) as client:
        assert (await client.post("/api/v1/assistant/plan", json={"message": "看看风险再准备演练"})).status_code == 404
        assert (await client.get("/api/v1/assistant/sessions/as_absent0000")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"message": ""},
        {"message": "在线智能体有几个", "session_id": "坏会话"},
        {"message": "在线", "extra": 1},
        {"message": "在线智能体有几个", "idempotency_key": "short"},
    ],
)
async def test_非法请求体被模式挡住(container: PlatformContainer, payload: dict[str, Any]) -> None:
    async with _client(container) as client:
        assert (await client.post("/api/v1/assistant/chat", json=payload)).status_code == 422


@pytest.mark.asyncio
async def test_同一幂等键的重复提交只落一张提案(container: PlatformContainer) -> None:
    async with _client(container) as client:
        body = {"message": f"帮我上报：540121 {REPORT_NOTE}", "reporter": "值班员", "idempotency_key": "chat_key_0001"}
        first = _frames((await client.post("/api/v1/assistant/chat", json=body, headers=DUTY_HEADERS)).text)
        second = _frames((await client.post("/api/v1/assistant/chat", json=body, headers=DUTY_HEADERS)).text)
        p1 = next(frame for frame in first if frame["type"] == "proposal")
        p2 = next(frame for frame in second if frame["type"] == "proposal")
        assert p1["replayed"] is False
        assert p2["replayed"] is True
        assert p2["action_id"] == p1["action_id"], "同一幂等键重发居然生成了新的动作号"
        assert container.assistant is not None
        assert len(await container.assistant._repo.list_actions(limit=50)) == 1  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_未知动作确认被拒而不是500(container: PlatformContainer) -> None:
    async with _client(container) as client:
        response = await client.post("/api/v1/assistant/actions/act_abc123/confirm", json={}, headers=DUTY_HEADERS)
        assert response.json()["status"] == "rejected"


@pytest.mark.asyncio
async def test_动作资源可查状态且撤销按可逆性与席位如实拒绝(container: PlatformContainer) -> None:
    async with _client(container) as client:
        created = (
            await client.post(
                "/api/v1/assistant/actions",
                json={"action": "drill.start", "params": {"scenario": "surge", "ticks": 1}},
                headers=DUTY_HEADERS,
            )
        ).json()
        assert created["status"] == "proposed"
        assert created["action_id"]

        status = (await client.get(f"/api/v1/assistant/actions/{created['action_id']}")).json()
        assert status["status"] == "proposed"
        assert status["operator_id"] == "duty-01"

        # 演练撤不回来：台账不能被改成 revoked 假装收尾
        refused = await client.post(f"/api/v1/assistant/actions/{created['action_id']}/revoke", headers=DUTY_HEADERS)
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "E_ACTION_NOT_REVERSIBLE"
        still = (await client.get(f"/api/v1/assistant/actions/{created['action_id']}")).json()
        assert still["status"] == "proposed"

        # 没有席位也不能撤销：谁做的决定必须落到一行上
        anonymous = await client.post(f"/api/v1/assistant/actions/{created['action_id']}/revoke")
        assert anonymous.status_code == 401
        assert anonymous.json()["detail"]["code"] == "E_OPERATOR_REQUIRED"

        missing = await client.get("/api/v1/assistant/actions/act_deadbeef0000")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_聊天提案追问执行状态保持帧类型与编号且不回显原文(container: PlatformContainer) -> None:
    async with _client(container) as client:
        first = await client.post(
            "/api/v1/assistant/chat",
            headers=DUTY_HEADERS,
            json={"message": f"上报 540121 {REPORT_NOTE}", "idempotency_key": "chat_status_regression"},
        )
        proposal = next(frame for frame in _frames(first.text) if frame["type"] == "proposal")
        action_id = proposal["action_id"]
        for status in ("proposed", "revoked"):
            if status == "revoked":
                cancelled = await client.post(f"/api/v1/assistant/actions/{action_id}/cancel", headers=DUTY_HEADERS)
                assert cancelled.status_code == 200
            reply = await client.post(
                "/api/v1/assistant/chat",
                headers=DUTY_HEADERS,
                json={"message": "刚才提案的状态怎么样了", "session_id": proposal["session_id"]},
            )
            frames = _frames(reply.text)
            result = next(frame for frame in frames if frame["type"] == "result")
            assert result["action"] == "action.status"
            assert result["record"]["action_id"] == action_id
            assert result["record"]["status"] == status
            assert REPORT_NOTE not in reply.text and "chat_status_regression" not in reply.text
            assert frames[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_assistant_research_requires_confirmation_and_links_run(container, tmp_path, monkeypatch):
    from aegis.services.runs import RunService, RunStore
    from aegis.services.runs import service as runs

    service = RunService(RunStore(tmp_path / "assistant-runs.sqlite"))
    monkeypatch.setattr(runs, "_service", service)

    async def complete(context, payload):
        service.store.set_result(
            context.run_id,
            {
                "final_report": {"assessment_outcome": {"label": "待补证据"}},
                "task_status": "completed",
            },
        )
        service.store.set_status(context.run_id, "completed")

    monkeypatch.setattr(service, "_execute", complete)
    async with _client(container) as client:

        async def chat(message, headers=None):
            response = await client.post("/api/v1/assistant/chat", json={"message": message}, headers=headers)
            assert response.status_code == 200
            return _frames(response.text)

        message = "发起多智能体研究任务 西藏波密 泥石流，评估降雨诱发风险"
        assert not any(f["type"] == "proposal" for f in await chat(message))
        for invalid in ("发起多智能体研究 泥石流", "发起多智能体研究 波密 滑坡和泥石流", "不要发起多智能体研究 波密 泥石流"):
            assert not any(f["type"] == "proposal" for f in await chat(invalid, DUTY_HEADERS))
        frames = await chat(message, DUTY_HEADERS)
        proposal = next(f for f in frames if f["type"] == "proposal")
        assert proposal["action"] == "research.start"
        assert proposal["args"]["region"] == "西藏波密"
        assert service.list() == []
        path = f"/api/v1/assistant/actions/{proposal['action_id']}/confirm"
        assert (await client.post(path, json={})).json()["status"] == "rejected"
        assert service.list() == []
        response = (await client.post(path, headers=DUTY_HEADERS, json={})).json()
        assert response["status"] == "executed"
        row = response["result"]["research_runs"][0]
        assert row["hazard_type"] == "debris_flow"
        await client.post(path, headers=DUTY_HEADERS, json={})
        assert len(service.list()) == 1
        for message in ("最近的多智能体研究任务", "查询研究进度 " + row["run_id"], "查询研究任务 " + row["run_id"]):
            frames = await chat(message)
            result = next(f for f in frames if f["type"] == "result")
            assert result["action"] == "research.query"
            assert result["research_runs"][0]["run_id"] == row["run_id"]
        assert result["research_runs"][0]["outcome"] == "待补证据"
        assert "user_request" not in result["research_runs"][0]
        assert (await client.get("/api/v1/hazards/runs/" + row["run_id"])).status_code == 200


@pytest.mark.asyncio
async def test_pending_warnings_share_overview_ledger_and_continue_by_index(container: PlatformContainer) -> None:
    for i in range(9):
        await container.store.raise_alert(
            alert_id=f"alt_{i:016x}",
            warning_id=f"wrn_{i:020x}",
            region_code="540121",
            drill=i != 6,
            level=3 if i == 5 else 1,
        )
    await container.store.ack_alert("alt_0000000000000000", "duty-01")
    await container.store.snooze_alert("alt_0000000000000001", 15)
    async with _client(container) as client:

        async def ask(message: str, **extra: str) -> list[dict[str, Any]]:
            response = await client.post("/api/v1/assistant/chat", json={"message": message, **extra})
            assert response.status_code == 200
            frames = _frames(response.text)
            assert not any(row["type"] == "proposal" for row in frames)
            return frames

        counts = (await client.get("/api/v1/overview")).json()["inbox"]["data"]["alerts"]["data"]
        reply = await ask("有哪些待确认的红橙告警")
        result = next(row for row in reply if row["type"] == "result")
        assert result["source_counts"] == counts["source_counts"] == {"field": 0, "drill": 5, "replay": 0, "unverified": 1}
        assert result["total"] == counts["urgent_count"] == 6
        assert result["count"] == len(result["items"]) == 5
        assert result["items"][0]["scope"] == "drill"
        sources = {row["warning_id"]: row["source"] for row in (await client.get("/api/v1/alerts")).json()["items"]}
        assert all(sources[row["warning_id"]] == row["scope"] for row in result["items"])
        follow = await ask("解读第二条", session_id=reply[0]["session_id"])
        assert follow[1]["action"] == "warning.explain"
        assert follow[1]["args"]["warning_id"] == result["items"][1]["warning_id"]
        for message, total in (("演练告警还有几条待确认", 5), ("现场待确认预警", 0), ("待确认的橙色告警", 0), ("540221 待确认告警", 0)):
            follow = await ask(message)
            assert next(row for row in follow if row["type"] == "result")["total"] == total, message
        expanded = await ask("最近 6 条 待确认红橙告警")
        assert next(row for row in expanded if row["type"] == "result")["count"] == 6
        filtered = await ask("540121 最近 50 条 演练待确认红色告警", region_code="540221")
        assert next(row for row in filtered if row["type"] == "intent")["args"] == {
            "region_code": "540121",
            "source": "drill",
            "risk_level": 1,
            "limit": 50,
        }
        assert next(row for row in filtered if row["type"] == "result")["total"] == 5
        assert not any(row["type"] == "result" for row in await ask("待确认的黄色告警"))
