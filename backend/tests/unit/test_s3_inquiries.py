"""Regression cases for fixed, read-only S3 lookups."""

import asyncio
import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from aegis.api.app import create_app
from aegis.api.assistant_api import _ready_frames
from aegis.services.assistant.actions.query import _check_tasks
from aegis.services.assistant.actions.research_filters import query_args
from aegis.services.assistant.base import ActionResult
from aegis.services.assistant.dependencies import Dependency, inspect_receipts, linked, resolve, select_pair
from aegis.services.assistant.intent import resolve_followup

WARNING = "wrn_00000000000000000001"
QUESTION = "这条预警为什么触发，还有哪些任务未完成？用的是哪批数据？"


async def ask(container, text):
    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        response = await client.post("/api/v1/assistant/chat", json={"message": text, "progressive": True})
        assert response.status_code == 200
        frames = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        assert frames[0]["type"] == "meta" and frames[-1]["type"] == "done"
        assert len({frame["turn_id"] for frame in frames}) == 1
        assert [f["seq"] for f in frames] == list(range(1, len(frames) + 1))
        assert not any(f["type"] in ("proposal", "error") for f in frames)
        return frames


async def test_dependency_does_not_fall_back_to_another_warning(container):
    result = await ask(container, "解释预警 wrn_00000000000000000000，再查看第一个推演任务，打开清洗批次，并查询在线智能体")
    final = result[-2]
    assert (final["completed_steps"], final["requested_steps"]) == (1, 4), final
    assert [f["action"] for f in result if f["type"] == "result"] in (["warning.explain", "agent.list"], ["agent.list", "warning.explain"])
    assert {f["step_index"]: f["depends_on"] for f in result if f.get("depends_on")} == {2: 1, 3: 2}


async def test_lists_have_independent_limits_and_sources(container):
    frames = await ask(container, "查最近 2 条预警、4 条处置链路并打开各自依据")
    args = {f["action"]: f["args"] for f in frames if f["type"] == "intent"}
    assert args["warning.list"]["limit"] == 2 and args["chain.list"]["limit"] == 4
    assert [f.get("evidence_requested") for f in frames if f["type"] == "result"] == [True, True]


async def test_parallel_read_only_retries_transient_failure_once(container, monkeypatch):
    counts = Counter()
    both = asyncio.Event()

    async def failing(*_):
        counts["fail"] += 1
        await asyncio.wait_for(both.wait(), 1)
        await asyncio.sleep(0.01)
        raise TimeoutError("private connection address")

    async def normal(*_):
        counts["ok"] += 1
        both.set()
        return ActionResult(data={"items": []}, summary="成功")

    registry = container.assistant._registry
    monkeypatch.setattr(registry.require("warning.list"), "execute", failing)
    monkeypatch.setattr(registry.require("chain.list"), "execute", normal)
    frames = await ask(container, "查询最近 2 条预警，并查询最近 4 条处置链路。")
    assert counts == {"fail": 2, "ok": 1}
    assert [f["step_index"] for f in frames if f["type"] == "result"] == [2]
    assert next(f for f in frames if f["type"] == "intent")["step_index"] == 2
    assert frames[-2]["completed_steps"] == 1 and "已重试一次" in frames[-2]["text"]
    assert "private connection" not in str(frames)


@pytest.mark.parametrize(
    "suffix,expected",
    [
        ("解释第一条的未完成任务和数据依据", True),
        ("解释第三条", False),
        ("查询它的任务", False),
        ("不要解释第一条", False),
    ],
)
async def test_step_reference_is_local(container, suffix, expected):
    for i in range(2):
        await container.store.raise_alert(alert_id=f"alt_{i:016x}", warning_id=f"wrn_{i:020x}", region_code="540121", drill=True, level=1)
    frames = await ask(container, "查询最近两条待确认的红橙告警，再" + suffix)
    intents = sorted((f for f in frames if f["type"] == "intent"), key=lambda f: f["step_index"])
    assert len(intents) == 2, [(i.get("action"), i.get("note")) for i in intents]
    assert intents[0]["action"] == "warning.pending"
    if expected:
        result = next(f for f in frames if f["type"] == "result")
        assert intents[1]["action"] == "warning.explain" and intents[1]["depends_on"] == 1
        assert intents[1]["args"]["warning_id"] == result["items"][0]["warning_id"]
    else:
        assert intents[1]["action"] is None and frames[-2]["completed_steps"] == 1


def test_pronoun_never_chooses_from_multiple_or_stale_warnings():
    for refs in [(), (WARNING,), (WARNING, "wrn_00000000000000000002")]:
        question, note = resolve_followup(QUESTION, refs=refs, previous_action="warning.list", proposal_id="", related={"warning": refs})
        assert (WARNING in question) == (len(refs) == 1)
        assert bool(note) == (len(refs) != 1)


@pytest.mark.parametrize("state", ["closed", "acked", "missing", "unexpected", "timeout", "bad_scope", "bad_event"])
async def test_exact_task_space_and_evidence(state):
    chain = {"warning_id": WARNING, "event_id": "evt_1", "trace_id": "trc_1", "task_units": ["stu_1", "stu_2"]}
    space = {"warning_id": WARNING, "space_id": WARNING}
    rows = [
        {"space_id": WARNING, "stu_id": "stu_1", "status": "pending"},
        {"space_id": "other", "stu_id": "stu_2", "status": "claimed"},
        {"space_id": WARNING, "stu_id": "other", "status": "acked"},
    ]
    if state != "missing":
        rows.append({"space_id": WARNING, "stu_id": "stu_2", "status": state})
    store = SimpleNamespace(get_space=AsyncMock(return_value=space), list_tasks=AsyncMock(return_value=rows))
    batch = {"dataset_id": "drills", "batch_id": "reg", "version": "runtime"}
    report = {"lineage": {"state": "ready", "links": [dict(chain)], "batches": [batch], "items": [{**batch, "batch_status": "verified"}]}}
    if state == "timeout":
        store.list_tasks.side_effect = TimeoutError
    elif state == "bad_event":
        chain["event_id"] = "evt_2"
    result = await _check_tasks(store, WARNING, chain, report, "unverified" if state == "bad_scope" else "drill")
    store.list_tasks.assert_awaited_once_with(space_id=WARNING, limit=200)
    if state == "timeout":
        assert "open" not in result and result["state"] == "unavailable"
    else:
        assert result["open"] == (2 if state == "acked" else 1)
        assert result["closed"] == int(state == "closed")
        assert result["state"] == ("ready" if state in ("closed", "acked") else "partial")
        if state == "closed":
            batch["version"] = "unrelated"
            changed = await _check_tasks(store, WARNING, chain, report, "drill")
            assert changed["state"] == "partial" and changed["open"] == 1


@pytest.mark.parametrize(
    "message", ["对比波密最近三次泥石流研究", "对比 run_0000000000000001", "对比 run_0000000000000001 和 run_0000000000000001"]
)
def test_invalid_pair_does_not_fall_back_to_latest(message):
    assert query_args(message)[1]


@pytest.mark.parametrize("changed", ["scope", "event", "trace", "batch", "version", "no-steps", "task", "truncated"])
def test_receipt_link_requires_exact_scope_and_batch(changed):
    batch = {"batch_id": "registered", "dataset_id": "historical", "version": "pinned"}
    link = {"task_unit_ids": ["u"], "trace_id": "t", "event_id": "e", "source_scope": "replay"}
    usage = {**batch, "batch_status": "verified", "trace_id": "t", "batch_refs": ["registered", "source"]}
    source = {**batch, "batch_id": "source", "operation": "clean", "steps": [{"id": "read"}]}
    report = {
        "state": "ready",
        "items": [usage],
        "links": [link],
        "batches": [{**batch, "operation": "replay", "steps": [{"id": "run"}]}, source],
    }
    parent = {"action": "task.get", "task": {"task_unit_id": "u", "event_id": "e"}, "lineage": report}
    assert inspect_receipts(parent, "clean")[0] == [source]
    if changed == "scope":
        link["source_scope"] = "unverified"
    elif changed == "event":
        link["event_id"] = "other"
    elif changed == "trace":
        usage["trace_id"] = "other"
    elif changed == "batch":
        source["batch_id"] = "other"
    elif changed == "version":
        source["version"] = "current"
    elif changed == "task":
        link["task_unit_ids"] = []
    elif changed == "truncated":
        report["truncated"] = True
    else:
        source["steps"] = []
    with pytest.raises(ValueError):
        inspect_receipts(parent, "clean")


def test_comparison_pins_order_and_requires_unambiguous_targets():
    a = {"run_id": "run_" + "a" * 16, "region": "波密县", "hazard_type": "debris_flow", "study_kind": "history", "status": "completed"}
    b = {**a, "run_id": "run_" + "b" * 16}
    assert select_pair([a]) == [] and select_pair([a, a]) == []
    for field, value in [("region", "墨脱县"), ("hazard_type", "avalanche"), ("study_kind", "terrain"), ("status", "partial")]:
        assert select_pair([a, {**b, field: value}]) == []
    parent = {"research_runs": [a, b]}
    assert linked(Dependency("compare"), parent, {"comparison": {"runs": [a, b]}})
    assert not linked(Dependency("compare"), parent, {"comparison": {"runs": [b, a]}})
    assert not select_pair([a, {k: v for k, v in b.items() if k != "run_id"}])
    with pytest.raises(ValueError, match="缺少对应的有效地形"):
        resolve(
            Dependency("compare"),
            {
                "action": "research.query",
                "research_runs": [a, {**b, "status": "partial", "partial_summary": "缺少对应的有效地形，已保留可用的区域资料。"}],
            },
        )


async def test_sse_preserves_order_without_waiting_for_slow_steps():
    proceed = asyncio.Event()
    closed = asyncio.Event()

    async def source():
        try:
            yield "data: 1\n\n"
            yield "data: 2\n\n"
            await proceed.wait()
            for i in range(3, 50):
                yield f"data: {i}\n\n"
        finally:
            closed.set()

    reader = _ready_frames(source())
    assert await asyncio.wait_for(anext(reader), 1) == "data: 1\n\ndata: 2\n\n"
    proceed.set()
    assert (await anext(reader)).startswith("data: 3\n")
    await asyncio.wait_for(reader.aclose(), 1)
    assert closed.is_set()
