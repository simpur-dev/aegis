"""S4.2 selection, evidence binding and non-interference with ordinary requests."""

import logging
import time
from copy import deepcopy

import pytest

from aegis.services.assistant.verification import Verification, candidates, observe, parse_goal

ASK = "波密最近两次泥石流研究为什么有差异？已有资料够用就给我出处，确有缺口再告诉我是否需要补做。"
FIRST = "run_" + "1" * 16
SECOND = "run_" + "2" * 16
SCOPE = "test:operator:alpha:rev1"


def listing():
    return {
        "action": "research.query",
        "research_runs": [
            {
                "run_id": rid,
                "region": "波密县",
                "hazard_type": "debris_flow",
                "study_kind": "history",
                "status": "completed",
                "input_version": "a" * 64,
            }
            for rid in (FIRST, SECOND)
        ],
    }


def compared():
    result = listing()
    result["comparison"] = {
        "state": "verified",
        "summary": "已逐项核对。",
        "runs": [
            {
                "run_id": rid,
                "version": "a" * 64,
                "manifest": "b" * 64,
                "batches": ["register_" + "c" * 32],
                "outcome": "仅供参考",
                "method": "deterministic_retrieval",
            }
            for rid in (FIRST, SECOND)
        ],
        "change_count": 0,
        "changes": [],
        "stages": [{"changed": False}],
        "metric_count": 1,
        "metrics": [{"first": 0, "second": 0, "changed": False}],
    }
    return result


def plan():
    goal = parse_goal(ASK)
    assert goal and not goal.clarify and goal.supplement
    keeper = Verification(goal, SCOPE)
    args = keeper.next_args(SCOPE)
    assert args == {"compare": False, "limit": 2, "region": "波密", "hazard_type": "debris_flow"}
    return keeper


def second_read():
    keeper = plan()
    assert keeper.resolve(SCOPE, listing()).choice == "compare"
    args = keeper.next_args(SCOPE)
    assert args["compare"] and (args["run_id"], args["other_run_id"]) == (FIRST, SECOND)
    assert args["region"] == "波密" and args["hazard_type"] == "debris_flow"
    return keeper


def test_only_safe_canonical_filters_survive_a_handoff():
    primary = parse_goal(ASK)
    assert primary and primary.handoff()
    assert parse_goal(primary.handoff()).filters == primary.filters
    assert "补做" not in primary.handoff()
    explicit = parse_goal(f"科研查证 {FIRST} 和 {SECOND}")
    assert explicit and not explicit.handoff()
    assert parse_goal("帮我看一下波密最近两次泥石流研究为什么有差异，如果现有资料足够就直接给我出处，确实需要的话再补做研究。") == primary
    assert parse_goal("对比波密最近两次泥石流研究，哪项输入变了，哪些环节的结果不同？") is None
    assert parse_goal("查询最近 2 条预警，并查询最近 4 条处置链路。") is None
    assert parse_goal("发起波密县泥石流地形研究") is None


@pytest.mark.parametrize(
    "question",
    [
        "科研查证 最近两次泥石流研究",
        "科研查证 波密和八宿泥石流研究",
        "科研查证 波密雪崩泥石流研究",
        "科研查证 波密最近三次泥石流研究",
        "科研查证 波密泥石流实时研判",
        "科研查证 run_a 和 run_b",
        f"科研查证 {FIRST} 与 {FIRST}",
        "科研查证 波密研究",
        "科研查证 波密泥石流地形研究并自动发布",
    ],
)
def test_ambiguous_never_queries_the_global_list(question):
    goal = parse_goal(question)
    assert goal and goal.clarify and not goal.handoff()
    with pytest.raises(ValueError):
        Verification(goal, SCOPE).next_args(SCOPE)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"region": "八宿县"}, "invalid"),
        ({"hazard_type": "avalanche"}, "invalid"),
        ({"study_kind": "terrain"}, "incomparable"),
        ({"status": "running"}, "pending"),
        ({"status": "partial"}, "unfinished"),
        ({"run_id": FIRST}, "invalid"),
    ],
)
def test_stop_instead_of_picking_another_record(change, reason):
    keeper = plan()
    sample = listing()
    sample["research_runs"][1].update(change)
    assert keeper.resolve(SCOPE, sample).reason == reason
    with pytest.raises(ValueError):
        keeper.next_args(SCOPE)


def test_no_reuse_or_scope_drift():
    keeper = plan()
    with pytest.raises(ValueError):
        keeper.next_args(SCOPE)
    with pytest.raises(ValueError):
        keeper.resolve(SCOPE + "-new", listing())
    keeper = second_read()
    outcome = keeper.resolve(SCOPE, compared())
    assert outcome.reason == "conclude" and outcome.state == "verified"
    with pytest.raises(ValueError):
        keeper.resolve(SCOPE, compared())


@pytest.mark.parametrize("tamper", ["id", "version", "batch", "extra", "metric", "stage", "mixed", "swap", "action"])
def test_partial_or_invalid_facts_never_satisfy_the_goal(tamper):
    sample = compared()
    diff = sample["comparison"]
    if tamper == "id":
        diff["runs"][1]["run_id"] = FIRST
    elif tamper == "version":
        sample["research_runs"][1]["input_version"] = "f" * 64
    elif tamper == "batch":
        diff["runs"][0]["batches"] = []
    elif tamper == "extra":
        diff["change_count"] = 13
    elif tamper == "metric":
        diff["metrics"][0].update(second=None, changed=None)
    elif tamper == "stage":
        diff["stages"][0]["changed"] = True
    elif tamper == "mixed":
        diff["runs"][0]["outcome"] = "不一致"
    elif tamper == "swap":
        sample["research_runs"].reverse()
    else:
        sample["action"] = "research.start"
    decision = second_read().resolve(SCOPE, sample)
    assert decision.state == "partial" and not decision.receipts


def test_shadow_does_not_modify_result_or_log_identifiers(caplog):
    diff = compared()["comparison"]
    diff["stages"][0]["changed"] = True
    diff.update(change_count=1, changes=[{"fields": ["citation"]}])
    before = deepcopy(diff)
    with caplog.at_level(logging.INFO):
        observe(diff, "anonymous", time.monotonic())
    assert diff == before and candidates(diff) == ("citations", "stages")
    assert FIRST not in caplog.text and "choice=citations" in caplog.text
    assert "仅供参考" not in caplog.text
