"""阶段 19 回归：异步研判任务（产品化 P2）。

覆盖：
  - 任务存储：创建 / 查询 / 事件 / 阶段交付物 / 进程重启后的中断标记；
  - 状态映射：Agent 交付物状态 → 五种任务状态；Manager 终态 → 任务状态；
  - **真实进度**：Manager 只在真正开始/结束某条腿时上报事件（不是定时器）；
  - 服务：创建 → 后台执行 → 轮询到完成 → 取报告；失败时保留已完成交付物；
  - 页面刷新/进程重启后仍能查到任务（持久化）。
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from aegis.agents.hazards.manager_agent import dispatcher
from aegis.agents.hazards.manager_agent.main import run_manager_agent
from aegis.agents.hazards.manager_agent.progress import register_progress_sink, unregister_progress_sink
from aegis.agents.hazards.manager_agent.state import AGENT_ORDER
from aegis.services.runs import (
    COMPLETED,
    FAILED,
    PARTIAL,
    RunService,
    RunStore,
    agent_state_from_deliverable,
    event_id_for,
    run_state_from_task_status,
)

# ============================================================
# 存储
# ============================================================


def test_任务可创建可查询(tmp_path: Path):
    store = RunStore(tmp_path / "runs.sqlite")
    record = store.create(request={"hazard_type": "landslide"}, hazard_type="landslide", region="波密", user_request="研究")

    assert record["run_id"].startswith("run_")
    assert record["status"] == "pending"
    assert store.get(record["run_id"])["region"] == "波密"
    assert store.list()[0]["run_id"] == record["run_id"]


def test_imported_research_visible_without_enqueuing_reviews(tmp_path: Path):
    import json

    from aegis.services.review.store import ReviewArchived, ReviewStore
    from aegis.services.runs.store import RunFilters

    path = tmp_path / "runs.sqlite"
    runs = RunStore(path)
    reviews = ReviewStore(path)
    original = reviews.create(event_id="e", hazard_type="landslide", region="波密县", ai_analysis={}, ai_advice={})
    record = runs.create(request={}, region="波密县", hazard_type="debris_flow")
    run_id = record["run_id"]
    runs.set_status(run_id, COMPLETED)
    archived = {**original, "review_id": "rev_1234567812345678", "run_id": run_id}
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO run_imports VALUES (?, 'acceptance', ?, ?)", (run_id, record["created_at"], "a" * 64))
        db.execute("INSERT INTO archived_hazard_reviews VALUES (?, ?)", (archived["review_id"], json.dumps(archived)))

    query = RunFilters(run_id=run_id, regions=("波密县",), hazard_type="debris_flow", unscoped_only=True)
    assert runs.summaries(filters=query)[0]["origin"] == "acceptance"
    assert RunService(runs).status(run_id)["origin"] == "acceptance"
    assert reviews.list() == [original]
    assert reviews.summary_page(status="ai_draft", limit=5)["total"] == 1
    for action in ("approve", "modify", "reject", "regenerate", "request_more_evidence", "publish", "revise"):
        with pytest.raises(ReviewArchived):
            reviews.act(archived["review_id"], action=action, reviewer="test")
    assert reviews.get(archived["review_id"]) == {**archived, "archived": True}
    assert reviews.get(original["review_id"]) == original
    reviews.close()
    runs.close()


def test_阶段交付物与事件落库(tmp_path: Path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = store.create(request={})["run_id"]

    store.set_partial(run_id, "data_agent", {"status": "success", "processed_data": {"events": [1]}})
    store.append_event(run_id, {"type": "agent_done", "agent": "data_agent"})
    store.set_agent_states(run_id, {"data_agent": {"status": "completed", "attempts": 1}})

    record = store.get(run_id)
    assert record["partial"]["data_agent"]["processed_data"]["events"] == [1]
    assert record["agent_states"]["data_agent"]["status"] == "completed"
    assert store.events(run_id)[0]["type"] == "agent_done"


def test_idle_lease_check_does_not_block_concurrent_readers(tmp_path: Path):
    path = tmp_path / "readers.sqlite"
    store = RunStore(path)
    store.create(request={})
    store.create(request={})
    reader = sqlite3.connect(path)
    try:
        cursor = reader.execute("SELECT * FROM runs")
        try:
            assert cursor.fetchone() is not None
            store._conn.execute("PRAGMA busy_timeout = 5")
            assert store.mark_interrupted() == 0
            assert len(store.list()) == 2
        finally:
            cursor.close()
    finally:
        reader.close()
        store.close()


def test_two_workers_respect_lease_and_fence_expired_owner(tmp_path: Path, monkeypatch):
    import time

    path = tmp_path / "workers.sqlite"
    first = RunStore(path)
    second = RunStore(path)
    task = first.create(request={})["run_id"]
    first.set_status(task, "running")
    assert second.mark_interrupted() == 0
    assert second.get(task)["status"] == "running"
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 75)
    assert first.heartbeat(task)
    monkeypatch.setattr(time, "time", lambda: now + 100)
    assert second.mark_interrupted() == 0
    monkeypatch.setattr(time, "time", lambda: now + 180)
    assert second.mark_interrupted() == 1
    first.set_status(task, "completed")
    assert second.get(task)["status"] == FAILED
    first.close()
    second.close()


def test_进程重启后未完成任务被标记为中断(tmp_path: Path):
    path = tmp_path / "runs.sqlite"
    store = RunStore(path)
    run_id = store.create(request={})["run_id"]
    store.set_status(run_id, "running")
    store.set_partial(run_id, "data_agent", {"status": "success"})
    store.close()

    reopened = RunStore(path)
    assert reopened.mark_interrupted() == 1
    record = reopened.get(run_id)
    assert record["status"] == FAILED
    assert "中断" in record["error"]
    # 已完成的交付物仍然保留
    assert record["partial"]["data_agent"]["status"] == "success"


# ============================================================
# 状态映射
# ============================================================


@pytest.mark.parametrize(
    "deliverable_status, expected",
    [
        ("success", "completed"),
        ("uncertain", "completed"),
        ("draft", "completed"),
        ("no_issues", "completed"),
        ("issues_found", "completed"),
        ("partial", "partial"),
        ("failed", "failed"),
        ("insufficient_data", "failed"),
    ],
)
def test_交付物状态映射(deliverable_status, expected):
    assert agent_state_from_deliverable(deliverable_status) == expected


@pytest.mark.parametrize(
    "task_status, expected",
    [
        ("completed", COMPLETED),
        ("partially_completed", PARTIAL),
        ("insufficient_data", PARTIAL),
        ("needs_human_review", COMPLETED),
        ("failed", FAILED),
        ("unsupported_hazard", FAILED),
    ],
)
def test_任务终态映射(task_status, expected):
    assert run_state_from_task_status(task_status) == expected


def test_事件号符合闭环入参格式():
    event_id = event_id_for("run_0123456789abcdef")

    assert event_id.startswith("evt_")
    assert len(event_id) == 16


# ============================================================
# 真实进度（Manager 上报）
# ============================================================


def _install_simple_mocks():
    def runner(agent):
        def fn(state):
            return {
                "status": "success",
                "hazard_type": state["hazard_type"],
                "processed_data": {"events": [], "is_mock": True, "data_source": "mock", "fetch_timestamp": "2026-01-01T00:00:00Z"},
                "data_quality": {"is_valid": True},
                "data_sufficiency": {"sufficient": True, "reason": "mock"},
                "evidence_classes": {},
                "assessment": {"R": 1.0},
                "simulation_results": [],
                "model_info": {"is_real_prediction": False},
                "alert": {"warning_level": "none", "mock_only": True},
                "feedback_items": [],
            }

        return fn

    for agent in AGENT_ORDER:
        dispatcher.set_runner(agent, runner(agent))


def test_进度事件只在真实执行时上报():
    events: list[dict] = []
    event_id = "evt_" + "a" * 12
    register_progress_sink(event_id, events.append)
    _install_simple_mocks()
    try:
        run_manager_agent("landslide", task_type="full_analysis", event_id=event_id)
    finally:
        unregister_progress_sink(event_id)
        dispatcher.restore_runners()

    types = [event["type"] for event in events]
    assert types[0] == "workflow_start"
    assert types[-1] == "workflow_finished"
    assert "plan" in types
    starts = [e for e in events if e["type"] == "agent_start"]
    dones = [e for e in events if e["type"] == "agent_done"]
    # 每条真正开始的腿都有对应的"跑完"事件，且顺序一致（重试会让某条腿出现两次，
    # 动态路由也可能增删环节——所以不写死全量顺序，只核对事实）
    assert starts and [e["agent"] for e in starts] == [e["agent"] for e in dones]
    assert starts[0]["agent"] == "data_agent"
    assert {e["agent"] for e in starts} <= set(AGENT_ORDER)
    # 每个 agent_done 都带着真实交付物（失败时靠它保留成果）
    assert all(isinstance(e.get("deliverable"), dict) for e in dones)
    finished = events[-1]
    assert finished["task_status"]
    assert isinstance(finished["payload"], dict)


def test_失败时也上报失败事件():
    events: list[dict] = []
    event_id = "evt_" + "b" * 12
    register_progress_sink(event_id, events.append)
    _install_simple_mocks()

    def boom(state):
        raise RuntimeError("模拟腿炸了")

    dispatcher.set_runner("risk_agent", boom)
    try:
        run_manager_agent("landslide", task_type="full_analysis", event_id=event_id)
    finally:
        unregister_progress_sink(event_id)
        dispatcher.restore_runners()

    failed = [e for e in events if e["type"] == "agent_failed"]
    assert failed and failed[0]["agent"] == "risk_agent"
    assert "模拟腿炸了" in failed[0]["message"]


# ============================================================
# 服务：创建 → 执行 → 查询
# ============================================================


class _StubReply:
    def __init__(self, payload):
        self.payload = payload


class _StubGateway:
    def __init__(self, payload=None, error: Exception | None = None, delay: float = 0.0):
        self._payload = payload
        self._error = error
        self._delay = delay
        self.calls: list[dict] = []

    async def dispatch(self, agent_type, action, payload, **kwargs):
        self.calls.append({"agent_type": agent_type, "action": action, "payload": payload, **kwargs})
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return _StubReply(self._payload)


class _StubContainer:
    def __init__(self, gateway):
        self.gateway = gateway


def _payload(task_status: str = "completed") -> dict:
    return {
        "event_id": "evt_x",
        "hazard_type": "landslide",
        "task_status": task_status,
        "agent_status": {"data_agent": "success"},
        "human_review_required": False,
        "final_report": {"task_status": task_status},
    }


async def _wait_for(service: RunService, run_id: str, timeout: float = 5.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        record = service.status(run_id)
        if record and record["status"] not in {"pending", "running"}:
            return record
        await asyncio.sleep(0.02)
    raise AssertionError("任务在超时内没有结束")


async def test_创建任务后台执行并可取报告(tmp_path: Path):
    service = RunService(RunStore(tmp_path / "runs.sqlite"))
    service.bind(_StubContainer(_StubGateway(_payload(), delay=0.05)))

    record = await service.create({"hazard_type": "landslide", "region": "波密", "user_request": "研究", "timeout_ms": 5000})
    run_id = record["run_id"]
    assert record["status"] == "pending"

    final = await _wait_for(service, run_id)
    assert final["status"] == COMPLETED
    assert final["report_available"] is True
    report = service.report(run_id)
    assert report["task_status"] == "completed"
    # 事件号按 run_id 派生，并随请求下发给闭环
    assert service.store.get(run_id)["request"]["event_id"] == event_id_for(run_id)


async def test_执行失败时任务标失败且保留阶段交付物(tmp_path: Path):
    service = RunService(RunStore(tmp_path / "runs.sqlite"))
    service.bind(_StubContainer(_StubGateway(error=RuntimeError("派单失败"))))

    record = await service.create({"hazard_type": "landslide", "timeout_ms": 5000})
    run_id = record["run_id"]
    # 模拟"已经跑完一条腿"留下的阶段成果
    service.store.set_partial(run_id, "data_agent", {"status": "success"})

    final = await _wait_for(service, run_id)
    assert final["status"] == FAILED
    assert "派单失败" in final["error"]
    deliverables = service.deliverables(run_id)
    assert deliverables["partial"]["data_agent"]["status"] == "success"


async def test_换进程后仍能查到任务(tmp_path: Path):
    path = tmp_path / "runs.sqlite"
    service = RunService(RunStore(path))
    service.bind(_StubContainer(_StubGateway(_payload())))
    record = await service.create({"hazard_type": "landslide", "timeout_ms": 5000})
    await _wait_for(service, record["run_id"])

    other = RunService(RunStore(path))  # 模拟页面刷新/进程重启后重新读取
    assert other.status(record["run_id"])["status"] == COMPLETED
    assert other.report(record["run_id"])["task_status"] == "completed"
    assert other.list()[0]["run_id"] == record["run_id"]


async def test_需人工复核的任务算完成但带标记(tmp_path: Path):
    service = RunService(RunStore(tmp_path / "runs.sqlite"))
    payload = _payload("needs_human_review")
    payload["human_review_required"] = True
    service.bind(_StubContainer(_StubGateway(payload)))

    record = await service.create({"hazard_type": "landslide", "timeout_ms": 5000})
    final = await _wait_for(service, record["run_id"])

    assert final["status"] == COMPLETED
    assert final["human_review_required"] is True
