"""S1 source, scope, quantity and missing-value checks for non-research assistant reads."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from aegis.domain.chain import ChainResult
from aegis.domain.enums import HazardType, OwnerRole, RiskLevel, TaskType
from aegis.domain.messages import FallbackMode, FallbackPolicy, StandardizedTaskUnit, WarningRecord, utc_now
from aegis.domain.provenance import DataProvenance
from aegis.domain.site import SiteAttribute, SiteProfile
from aegis.domain.verdict import RiskVerdict
from aegis.services.assistant.actions.query import (
    ChainExplain,
    ChainList,
    ChainListParams,
    HistoryQuery,
    MetricReport,
    TaskGet,
    TaskList,
    WarningExplain,
    WarningList,
)
from aegis.services.assistant.base import Action, ActionContext, ActionResult, ResolvedTargets
from aegis.services.assistant.narrate import narrate_result
from aegis.storage.store import PlatformStore


async def run(action: Action, **fields) -> ActionResult:
    return await action.execute(ResolvedTargets(), action.spec.params(**fields), ActionContext(session_id="s1"))


async def record(store: PlatformStore, i: int, source: str, region: str = "540121") -> ChainResult:
    # Repeated executions of one event produce different warnings and tasks.
    event = "evt_000000000000"
    trace = f"trc_{i:016x}"
    at = f"2025-07-10T00:{i:02}:00+00:00"
    hazard = HazardType.LANDSLIDE
    unit = StandardizedTaskUnit(
        event_id=event,
        hazard_type=hazard,
        region_code=region,
        task_type=TaskType.WARN,
        objective="核对预警信息",
        priority=2,
        sla_seconds=110,
        required_capabilities=["warning.publish"],
        owner_role=OwnerRole.PLATFORM,
        fallback_policy=FallbackPolicy(mode=FallbackMode.DEGRADE_TO_RULE),
        created_by="platform.test",
        created_at=at,
    )
    warning = WarningRecord(
        event_id=event,
        trace_id=trace,
        hazard_type=hazard,
        region_codes=[region],
        risk_level=1,
        title_zh="风险提示",
        body_zh="测试",
        generated_at=at,
    )
    verdict = RiskVerdict(
        hazard,
        region,
        RiskLevel.RED,
        0.4,
        "测试",
        data_provenance=DataProvenance(data_kind="unknown" if source == "unverified" else "observed"),
    )
    row = ChainResult(trace, event, verdict=verdict, warning=warning, task_units=[unit])
    if source == "replay":
        row.stage_notes["data.replay"] = True
    await store.record_chain(row)
    await store.raise_alert(
        alert_id=f"alt_{i:016x}", warning_id=warning.warning_id, region_code=region, level=1, drill=source in ("drill", "replay")
    )
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["field", "drill", "replay", "unverified"])
async def test_filter_before_limit_for_shared_event_and_sources(scope):
    store = PlatformStore()
    target = await record(store, 1, scope)
    for i in range(2, 10):
        await record(store, i, "drill" if scope == "field" else "field")
    await record(store, 10, scope, "540221")
    args = {"limit": 1, "source": scope, "hazard_type": "landslide", "region_code": "540121"}
    for action, key, expected in [
        (WarningList(store.warnings, store), "warning_id", target.warning.warning_id),
        (ChainList(store.chains, store), "trace_id", target.trace_id),
        (TaskList(store.tasks, store), "task_unit_id", target.task_units[0].task_unit_id),
    ]:
        reply = await run(action, **args)
        assert reply.data["count"] == 1
        item = reply.data["items"][0]
        assert item["scope"] == scope and item[key] == expected
        none = await run(action, **{**args, "hazard_type": "rockfall"})
        assert none.data["items"] == [] and "0" in none.summary
    for action, key, expected in [
        (WarningExplain(store.warnings, store), "warning_id", target.warning.warning_id),
        (ChainExplain(store), "trace_id", target.trace_id),
        (TaskGet(store.tasks, store), "task_unit_id", target.task_units[0].task_unit_id),
    ]:
        data = (await run(action, **{key: expected})).data
        assert data.get("task", data)["scope"] == scope


@pytest.mark.asyncio
async def test_inclusive_start_exclusive_end_and_local_time(monkeypatch):
    store = PlatformStore()
    start = utc_now()
    monkeypatch.setattr("aegis.storage.store.utc_now", lambda: start)
    target = await record(store, 1, "field")
    end = start + timedelta(seconds=1)
    monkeypatch.setattr("aegis.storage.store.utc_now", lambda: end)
    await record(store, 2, "field")
    for action in [WarningList(store.warnings, store), TaskList(store.tasks, store)]:
        reply = await run(action, since="2025-07-10T08:01:00+08:00", until="2025-07-10T00:02:00Z")
        assert reply.data["count"] == 1
        row = reply.data["items"][0]
        assert row.get("warning_id", row.get("task_unit_id")) in (target.warning.warning_id, target.task_units[0].task_unit_id)
    listed = await run(ChainList(store.chains, store), since=start, until=end)
    assert [row["trace_id"] for row in listed.data["items"]] == [target.trace_id]
    with pytest.raises(ValidationError):
        ChainListParams(since=start, until=start - timedelta(minutes=1))
    with pytest.raises(ValidationError):
        ChainListParams(since="2025-07-10T00:00:00")


@pytest.mark.asyncio
async def test_orphan_drill_not_inferred_as_field_from_unrelated_chain():
    store = PlatformStore()
    row = await record(store, 1, "field")
    orphan = row.warning.model_copy(update={"trace_id": "trc_ffffffffffffffff", "warning_id": "wrn_ffffffffffffffffffff"})
    await store.warnings.put(orphan)
    await store.raise_alert(alert_id="alt_ffffffffffffffff", warning_id=orphan.warning_id, region_code="540121", level=1, drill=True)
    reply = await run(WarningList(store.warnings, store))
    assert {item["warning_id"]: item["scope"] for item in reply.data["items"]} == {
        row.warning.warning_id: "field",
        orphan.warning_id: "drill",
    }
    explanation = await run(WarningExplain(store.warnings, store), warning_id=orphan.warning_id)
    assert explanation.data["scope"] == "drill" and "演练记录" in explanation.summary


@pytest.mark.asyncio
async def test_true_zero_and_missing_are_distinct_in_history_and_metrics():
    store = PlatformStore()
    attrs = [SiteAttribute(key="history_landslide_events_10y", value=0), SiteAttribute(key="history_rockfall_events_10y", value="")]
    await store.upsert_site_profile(SiteProfile(region_code="540121", attributes=attrs))
    reply = await run(HistoryQuery(store), region_code="540121")
    assert "滑坡0起" in reply.summary and "崩塌危岩缺测" in reply.summary
    report = {
        "metrics": {
            "a": {"count": 1, "p50": 0, "p95": None, "unit": "ms"},
            "b": {"count": 1, "p50": 0.0, "p95": 0, "unit": "s", "breaches": 0},
        }
    }
    text = narrate_result("metric.report", report)
    assert "p50=0ms p95=缺测 违约=未统计" in text
    assert "p95=0s 违约=0" in text
    reply = await run(MetricReport(lambda: report))
    assert "累计超时 0 次" in reply.summary


@pytest.mark.asyncio
async def test_unclassified_census_record_must_not_imply_risk_season_or_no_disasters():
    # 540924 的原始普查记录于 2020-08-10 发生，灾种 unknown，年月统计与已归类总数采用不同分母。
    store = PlatformStore()
    data = {"history_total_events_10y": 0.0, "history_peak_month": "8月", "history_peak_year": "2020年"}
    attrs = [SiteAttribute(key=key, value=value, source="sciencedb-road-census") for key, value in data.items()]
    await store.upsert_site_profile(SiteProfile(region_code="540924", attributes=attrs))
    result = await run(HistoryQuery(store), region_code="540924")
    assert result.data["history"] == data
    assert result.data["history_sources"]["history_peak_month"] == "sciencedb-road-census"
    assert "0起" in result.summary and "灾种未明确" in result.summary
    assert all(part not in result.summary for part in ("高发", "8月", "2020年"))
