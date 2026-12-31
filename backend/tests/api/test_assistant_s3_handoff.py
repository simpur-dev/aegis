"""Handoffs never import an action, an object identifier or another scope's session."""

from __future__ import annotations

import pytest

from aegis.services.assistant.handoff import portable_read, read_plan


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question,research,size",
    [
        ("查询最近的预警，并查询最近的多智能体研究任务", True, 1),
        ("查询最近的预警，并查询波密县最近两次泥石流历史研究任务，对比这两次研究的输入和结果，再查看差异回执", True, 3),
        ("查询最近的多智能体研究任务，并查询 540121 的站点台账", False, 1),
        ("查询最近的多智能体研究任务，并查询最近 4 条处置链路", False, 1),
        ("查询最近的多智能体研究任务，并查询在线智能体", False, 1),
    ],
)
async def test_rebuild_portable_read(container, question, research, size):
    classifier = container.assistant._classifier
    steps = classifier.read_steps(question)
    assert len(steps) == 1 + size
    transfer = portable_read(steps, 1)
    assert transfer and transfer[1] == size
    plan = read_plan(classifier, transfer[0], research)
    assert len(plan) == size, transfer
    assert plan[0][1].action == steps[1][1].action
    assert all(plan[0][1].args.get(k) == v for k, v in steps[1][1].args.items())
    assert [i.dependency for _, i in plan] == [i.dependency for _, i in steps[1:]]
    assert not read_plan(classifier, transfer[0], not research)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "发起波密县泥石流研究任务",
        "查询最近 5 项研究任务，并发起演练",
        "查询最近 5 项研究任务，并查询最近的预警",
        "查看研究任务 run_1234567890abcdef",
        "查询最近 5 项研究任务，再查看第一个推演任务",
        "对比 run_1234567890abcdef 和 run_abcdef1234567890",
        "查询最近 5 项研究任务，打开对应预警",
    ],
)
async def test_no_arbitrary_text_or_object_transfer(container, text):
    for project in (True, False):
        assert read_plan(container.assistant._classifier, text, project) == []
