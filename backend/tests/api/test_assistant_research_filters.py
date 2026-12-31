"""科研查询使用独立临时 SQLite 台账，完整经过意图、动作和聊天 SSE。"""

from __future__ import annotations

import json

import httpx
import pytest

from aegis.api.app import create_app
from aegis.services.assistant.actions.research import match_research, research_args
from aegis.services.assistant.actions.research_filters import ResearchQueryParams, project_query_draft, query_args
from aegis.services.runs import RunService, RunStore
from aegis.services.runs import service as runs
from aegis.services.runs import store as run_store


@pytest.mark.parametrize("target", ["历史研究任务", "历史研究", "历史科研任务"])
def test_history_scope_is_consistent_on_creation_and_read(target):
    message = f"发起波密县泥石流{target}，关注物源与出山口"
    args, error = research_args("research.start", message)
    assert not error and args == {"region": "波密县", "hazard_type": "debris_flow", "user_request": message}
    query, error = research_args("research.query", f"对比波密县最近两次泥石流{target}")
    assert not error and query["compare"] and query["study_kind"] == "history"
    assert query["region"] == args["region"] and query["hazard_type"] == args["hazard_type"]


@pytest.mark.parametrize(
    "question",
    ["查询最近的多智能体研究任务", "查询波密最近的泥石流研究任务", "对比波密县最近两次已完成的泥石流历史研究任务"],
)
def test_project_draft_roundtrip(question):
    allowed, error = query_args(question)
    assert not error
    draft = project_query_draft(allowed)
    assert draft and match_research(draft) == "research.query"
    actual, error = research_args("research.query", draft)
    assert not error and ResearchQueryParams(**allowed) == ResearchQueryParams(**actual)


@pytest.mark.parametrize(
    "args",
    [
        {"run_id": "run_" + "1" * 16},
        {"region": "某内部地点"},
        {"created_from": "2026-01-01T00:00:00Z"},
        {"request": "发起演练"},
        {"project_id": "alpha"},
        {"region": "波密县", "other_run_id": "run_" + "2" * 16},
    ],
)
def test_project_draft_rejects_private_filters_or_lossy_rewrites(args):
    assert project_query_draft(args) is None


@pytest.fixture
async def research(container, tmp_path, monkeypatch):
    ledger = RunStore(tmp_path / "assistant-runs.sqlite")
    monkeypatch.setattr(runs, "_service", RunService(ledger))
    app = create_app(container.settings, container=container)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:

            async def query(question, **extra):
                r = await client.post("/api/v1/assistant/chat", json={"message": question, **extra})
                assert r.status_code == 200
                frames = [json.loads(s[5:]) for s in r.text.splitlines() if s.startswith("data:")]
                assert frames[-1]["type"] == "done" and not any(f["type"] in {"proposal", "error"} for f in frames)
                assert sum(f["type"] == "result" for f in frames) == 1, frames
                result = next(f for f in frames if f["type"] == "result")
                assert result["action"] == "research.query"
                return result["research_runs"]

            yield ledger, query
    finally:
        ledger.close()


def _insert(store, region, hazard="debris_flow", status="completed", *, project=None, run_id=None):
    record = store.create(
        region=region,
        hazard_type=hazard,
        request={"project_id": project} if project else {},
        run_id=run_id,
    )
    rid = record["run_id"]
    if status == "completed":
        store.set_result(rid, {"final_report": {"assessment_outcome": {"label": "证据不足"}}})
    store.set_status(rid, status)
    return rid


@pytest.mark.asyncio
async def test_filter_before_limit_and_keep_unfinished_statuses(research, monkeypatch):
    store, query = research
    # 固定同一微秒，使稳定次序可复现。最新目标恰好全局第七，另有相同地区的其他灾种。
    monkeypatch.setattr(run_store, "_now", lambda: "2026-12-29T06:00:00+00:00")
    ids = [f"run_{i:016x}" for i in range(1, 10)]
    _insert(store, "西藏波密", run_id=ids[0])
    _insert(store, "林芝市波密县", status="failed", run_id=ids[1])
    _insert(store, "波密县", status="running", run_id=ids[2])
    for key in ids[3:-1]:
        _insert(store, "八宿县", run_id=key)
    _insert(store, "波密县", "landslide", run_id=ids[-1])
    assert store.summaries(9)[6]["run_id"] == ids[2]
    rows = await query("查询波密最近的泥石流研究任务")
    assert [row["run_id"] for row in rows] == ids[2::-1]
    assert [row["status_label"] for row in rows] == ["执行中", "执行失败", "已完成"]
    assert rows[-1]["outcome"] == "证据不足" and "outcome" not in rows[0]
    pair = await query("比较西藏自治区林芝市波密县最近两次泥石流研究")
    assert [item["run_id"] for item in pair] == ids[2:0:-1]
    done = await query("比较波密最近两次已完成的泥石流研究任务")
    assert [row["run_id"] for row in done] == ids[:1]
    assert [row["run_id"] for row in await query("查询最近的多智能体研究任务")] == ids[-1:-6:-1]
    assert await query("查询波密最近 3 条雪崩研究任务") == []


@pytest.mark.asyncio
async def test_id_scope_and_project_isolation(research):
    store, query = research
    public = _insert(store, "波密县")
    private = _insert(store, "波密县", project="other")
    assert [row["run_id"] for row in await query("查询研究进度 " + public, region_code="540121")] == [public]
    assert await query("查询八宿县研究任务 " + public) == []
    assert await query("查询滑坡研究任务 " + public) == []
    assert await query("查询研究任务 " + private) == []
    assert [row["run_id"] for row in await query("查询最近的研究任务")] == [public]


@pytest.mark.asyncio
async def test_named_area_and_station_code_do_not_bleed_into_substrings(research):
    store, query = research
    _insert(store, "工布江达县")
    _insert(store, "四川波密县")
    _insert(store, "波密县扎木镇")
    for name in ("江达", "波密", "西藏波密县"):
        assert await query(f"查询{name}的研究任务") == []
    # 平台 540121 对应站点表的巴宜区。不可按外部同号行政区查。
    key = _insert(store, "巴宜区")
    assert [r["run_id"] for r in await query("查询区划 540121 的研究任务")] == [key]
    assert await query("查询波密研究任务", region_code="540121") == []


@pytest.mark.asyncio
async def test_beijing_date_window_is_applied_before_count(research, monkeypatch):
    store, query = research
    keys = []
    for ts in ("2026-12-27T15:59:59", "2026-12-27T16:00:00", "2026-12-28T15:59:59", "2026-12-28T16:00:00"):
        monkeypatch.setattr(run_store, "_now", lambda t=ts: t + "+00:00")
        keys.append(_insert(store, "波密县"))
    rows = await query("查询 2026-12-28 波密最近两次泥石流研究任务")
    assert [r["run_id"] for r in rows] == keys[2:0:-1]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("查询最近的多智能体研究任务", {}),
        ("最近 2 次已完成研究", {"status": "completed", "limit": 2}),
        ("运行中的波密泥石流研究任务", {"status": "running", "region": "波密", "hazard_type": "debris_flow"}),
        ("运行失败的波密滑坡研究任务", {"status": "failed", "region": "波密", "hazard_type": "landslide"}),
        ("查询前 2 项波密县研究任务", {"limit": 2, "region": "波密县"}),
        ("查看波密地区最近的山洪泥石流研究任务", {"region": "波密", "hazard_type": "debris_flow"}),
        ("查询江达县最近三次已完成的山体滑坡研究任务", {"region": "江达县", "limit": 3, "status": "completed", "hazard_type": "landslide"}),
        ("查询崩塌危岩研究报告", {"hazard_type": "rockfall"}),
        ("查询冰岩雪崩研究任务", {"hazard_type": "avalanche"}),
        ("查询部分完成的冰湖溃决洪水研究任务", {"hazard_type": "lake_outburst", "status": "partial"}),
    ],
)
def test_params(text, expected):
    assert match_research(text) == "research.query"
    assert research_args("research.query", text) == (expected, "")


@pytest.mark.parametrize(
    "question",
    [
        "查询波密和八宿研究任务",
        "查询最近 0 次研究任务",
        "查询最近一百次研究任务",
        "查询研究进度 run_abc",
        "查询项目 A 的研究任务",
        "查询非已完成的研究任务",
        "查询地震研究任务",
        "查询波密滑坡和泥石流研究任务",
        "查询研究任务 run_0123456789abcdef-extra",
        "查询 2026-12-30 至 2026-12-28 的研究任务",
    ],
)
def test_unsafe_filters_never_silently_fall_back_to_all_runs(question):
    params, problem = research_args("research.query", question)
    assert not params and problem
