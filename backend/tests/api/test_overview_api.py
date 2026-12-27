"""Duty overview contracts without a live bus or external data services."""

from collections.abc import AsyncIterator

import httpx
import pytest

from aegis.api.app import create_app
from aegis.config import Settings
from aegis.container import PlatformContainer, create_container
from aegis.domain.chain import ChainResult
from aegis.domain.enums import HazardType, RiskLevel
from aegis.domain.messages import DeliveryAttempt, TelemetryReading, WarningRecord
from aegis.domain.provenance import DataProvenance
from aegis.domain.verdict import RiskVerdict


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[PlatformContainer]:
    ctn = create_container(settings, with_simulator=False)
    await ctn.start()
    try:
        yield ctn
    finally:
        await ctn.shutdown()


@pytest.fixture
async def client(container: PlatformContainer) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http_client:
        yield http_client


def _reading(
    station_id: str,
    observed_at: str,
    value: float,
    *,
    region_code: str = "540121",
    ingested_at: str = "2026-01-02T10:00:00Z",
    metric: str = "rain_10min",
    quality_flag: str = "ok",
) -> TelemetryReading:
    return TelemetryReading(
        station_id=station_id,
        region_code=region_code,
        metric=metric,
        value=value,
        unit="mm",
        observed_at=observed_at,
        ingested_at=ingested_at,
        quality_flag=quality_flag,
        source="mqtt",
    )


async def test_overview_empty_and_invalid_scope(client: httpx.AsyncClient) -> None:
    response = (await client.get("/api/v1/overview")).raise_for_status()
    body = response.json()
    assert response.headers["cache-control"] == "no-store"
    assert body["scope"] == {"region_code": None, "station_id": None, "metric": None, "risk_window": 20}
    for key in ("inbox", "monitoring", "map", "risk"):
        assert body[key]["status"] == "empty"
        assert body[key]["as_of"] == body["generated_at"]
    empty_counts = {"drill": 0, "field": 0, "unverified": 0, "replay": 0}
    assert body["inbox"]["data"]["alerts"]["data"] == {
        "urgent_count": 0,
        "urgent_drill_count": 0,
        "source_counts": empty_counts,
        "field_level": None,
    }
    assert body["inbox"]["data"]["workflows"]["data"]["source_counts"] == empty_counts
    assert (await client.get("/api/v1/overview/inbox?kind=alerts&source=unknown")).status_code == 422
    assert (await client.get("/api/v1/overview", params={"region_code": "nearby"})).status_code == 422


async def test_map_context_refresh_skips_both_inbox_queries(
    client: httpx.AsyncClient, container: PlatformContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("地图上下文不应再查全局待办")

    monkeypatch.setattr(container.store, "urgent_inbox", unexpected)
    monkeypatch.setattr(container.workflow, "waiting_overview", unexpected)
    body = (await client.get("/api/v1/overview?include_inbox=false")).raise_for_status().json()
    assert body["inbox"] is None and body["map"]["status"] != "unavailable"


async def test_monitor_history_applies_field_scope_before_limit(client: httpx.AsyncClient, container: PlatformContainer) -> None:
    observed = _reading("sensor", "2026-01-01T00:00:00Z", 0)
    await container.store.telemetry.add(
        [
            observed,
            observed.model_copy(update={"source": "simulator", "value": 80}),
            observed.model_copy(update={"source": "replay:rain", "value": 20}),
        ]
    )
    params = {"limit": 1, "field_only": True}
    live = (await client.get("/api/v1/telemetry", params=params)).raise_for_status().json()
    assert [item["value"] for item in live["items"]] == [0]
    all_sources = (await client.get("/api/v1/telemetry")).raise_for_status().json()
    assert all_sources["count"] == 3


async def test_field_history_ignores_unknowns_and_orders_before_slicing(client: httpx.AsyncClient, container: PlatformContainer) -> None:
    latest = _reading("sensor", "2026-01-01T03:00:00Z", 999, quality_flag="missing")
    rows = [
        latest,
        _reading("sensor", "2026-01-01T10:00:00+08:00", 0),
        _reading("sensor", "2026-01-01T01:00:00Z", 7, quality_flag="suspect"),
        _reading("sensor", "2026-01-01T00:00:00Z", 8, quality_flag="drift"),
        *[latest.model_copy(update={"source": name}) for name in ("", "unknown", "mqtt-test", "demo", "mock", "replay:precip")],
    ]
    await container.store.telemetry.add(rows)
    endpoint = "/api/v1/telemetry?field_only=true&limit="
    page = (await client.get(endpoint + "2")).raise_for_status().json()
    assert page["truncated"] and [row["value"] for row in page["items"]] == [0, None]
    full = (await client.get(endpoint + "50")).raise_for_status().json()
    assert [row["quality_flag"] for row in full["items"]] == ["drift", "suspect", "ok", "missing"]
    assert [row["value"] for row in full["items"]] == [8, 7, 0, None]
    assert latest.value == 999


async def test_overview_uses_observed_and_ingested_order_and_keeps_station_catalog(
    client: httpx.AsyncClient, container: PlatformContainer
) -> None:
    await container.store.upsert_station("registered", "540121", 85.4, 28.3, name_zh="实测坐标")
    await container.store.telemetry.add(
        [
            _reading("registered", "2026-01-02T09:00:00+08:00", 10),
            _reading("registered", "2026-01-02T01:00:00Z", 0, ingested_at="2026-01-02T11:00:00Z"),
            _reading("registered", "2026-01-02T00:50:00Z", 99, ingested_at="2026-01-02T12:00:00Z"),
            _reading("registered", "bad-time", 88),
            _reading("registered", "2026-01-02T01:05:00Z", 99).model_copy(update={"source": "simulator"}),
            _reading("unlocated", "2026-01-02T01:01:00Z", 0, quality_flag="missing"),
            _reading("unlocated", "2026-01-02T01:02:00Z", 18, metric="river_level"),
            _reading("elsewhere", "2026-01-02T01:02:00Z", 55, region_code="540221"),
        ]
    )
    body = (await client.get("/api/v1/overview", params={"region_code": "540121"})).raise_for_status().json()
    monitor = body["monitoring"]["data"]
    assert body["scope"]["metric"] == "rain_10min"
    assert monitor["metrics"] == ["rain_10min", "river_level"]
    assert {station["station_id"]: station["lon"] for station in monitor["stations"]} == {"registered": 85.4, "unlocated": None}
    assert monitor["unlocated_count"] == 1
    assert [(row["station_id"], row["value"], row["quality_flag"]) for row in monitor["readings"]] == [
        ("unlocated", None, "missing"),
        ("registered", 0, "ok"),
    ]
    assert body["monitoring"]["as_of"] == "2026-01-02T01:01:00Z"
    assert body["map"]["data"]["features"][0] == {
        "kind": "station",
        "id": "registered",
        "region_code": "540121",
        "lon": 85.4,
        "lat": 28.3,
    }
    selected = await client.get("/api/v1/overview", params={"region_code": "540121", "station_id": "unlocated", "metric": "river_level"})
    data = selected.raise_for_status().json()["monitoring"]["data"]
    assert len(data["stations"]) == 2
    assert [row["value"] for row in data["readings"]] == [18]


async def test_overview_exact_catalog_station_is_visible_even_without_readings(
    client: httpx.AsyncClient, container: PlatformContainer
) -> None:
    for index in range(24):
        await container.store.upsert_station(f"station-{index:02d}", "540121", 85.4, 28.3, name_zh=f"雨量站 {index}")
    await container.store.upsert_station("elsewhere", "540221", 89.9, 28.1, name_zh="另一地区")

    body = (await client.get("/api/v1/overview", params={"region_code": "540121", "station_id": "station-23"})).raise_for_status().json()
    selected = body["monitoring"]["data"]
    assert len(selected["stations"]) == 20
    assert selected["stations_truncated"] is True
    assert not selected["readings"]
    assert selected["selected_station_status"] == "selected"
    assert selected["stations"][0]["name_zh"] == "雨量站 23"
    assert any(feature["id"] == "station-23" for feature in body["map"]["data"]["features"])

    mismatch = (await client.get("/api/v1/overview", params={"region_code": "540121", "station_id": "elsewhere"})).raise_for_status().json()
    assert mismatch["monitoring"]["data"]["selected_station_status"] == "outside_scope"
    assert not any(row["station_id"] == "elsewhere" for row in mismatch["monitoring"]["data"]["stations"])
    for key in ("alerts", "workflows"):
        assert mismatch["inbox"]["data"][key]["data"] == body["inbox"]["data"][key]["data"]


async def test_overview_counts_uncapped_actionable_alerts(client: httpx.AsyncClient, container: PlatformContainer) -> None:
    assert container.alerts is not None
    for index in range(205):
        await container.alerts.raise_from_broadcast(
            {"warning_id": f"wrn_{index:016x}", "risk_level": 2, "regions": ["540121"], "drill": index % 2 == 0}
        )
    rows = await container.alerts.list_alerts(limit=200)
    assert len(rows) == 200
    first = (await client.get("/api/v1/alerts?limit=200")).raise_for_status().json()
    assert first["total"] == 205
    assert first["urgent_counts"] == {"drill": 103, "unverified": 102}
    second = (await client.get("/api/v1/alerts", params={"limit": 200, "after": first["next_after"]})).raise_for_status().json()
    assert second["count"] == 5 and not second["next_after"]
    assert len({row["alert_id"] for row in [*first["items"], *second["items"]]}) == 205
    exact = (await client.get("/api/v1/alerts", params={"warning_id": second["items"][0]["warning_id"]})).raise_for_status().json()
    assert exact["items"] == second["items"][:1]
    ack_row, snooze_row = rows[0], rows[1]
    await container.alerts.ack(ack_row["alert_id"], "duty")
    await container.alerts.snooze(snooze_row["alert_id"], 15)
    await container.alerts.raise_from_broadcast({"warning_id": "wrn_noturgent01234", "risk_level": 3, "regions": ["540121"]})
    body = (await client.get("/api/v1/overview", params={"region_code": "540221"})).raise_for_status().json()
    drills = 103 - ack_row["drill"] - snooze_row["drill"]
    assert body["inbox"]["data"]["alerts"]["data"] == {
        "urgent_count": 203,
        "urgent_drill_count": drills,
        "field_level": None,
        "source_counts": {"field": 0, "drill": drills, "replay": 0, "unverified": 203 - drills},
    }
    preview = (await client.get("/api/v1/overview/inbox?kind=alerts&source=drill")).raise_for_status().json()
    assert preview["data"]["total"] == drills
    assert len(preview["data"]["items"]) == 5
    for item in preview["data"]["items"]:
        assert item["source"] == "drill"
        assert item["id"] not in (ack_row["warning_id"], snooze_row["warning_id"])


async def test_overview_mixed_sources_and_exact_warning(
    client: httpx.AsyncClient,
    container: PlatformContainer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert container.alerts is not None
    waiting = []
    for index, source in enumerate(("field", "drill", "replay", "unverified")):
        warning = WarningRecord(
            warning_id=f"wrn_{index:016x}",
            trace_id=f"trace-{index}",
            event_id=f"event-{index}",
            hazard_type="debris_flow",
            region_codes=["540121"],
            risk_level=RiskLevel.ORANGE,
            title_zh="监测预警",
            body_zh="监测记录",
            released_at="2026-02-01T12:01:00Z",
        )
        if source != "unverified":
            await container.store.record_chain(
                ChainResult(
                    trace_id=warning.trace_id,
                    event_id=warning.event_id,
                    warning=warning,
                    verdict=RiskVerdict(
                        hazard_type=HazardType.DEBRIS_FLOW,
                        region_code="540121",
                        risk_level=RiskLevel.ORANGE,
                        confidence=0.8,
                        rationale="实测依据",
                        data_provenance=DataProvenance(data_kind="observed", is_mock=False),
                    ),
                    stage_notes={"data.replay": source == "replay", "data.drill": source == "drill"},
                )
            )
        await container.alerts.raise_from_broadcast(
            {
                "warning_id": warning.warning_id,
                "risk_level": 2,
                "regions": ["540121"],
                "drill": source == "drill",
            }
        )
        waiting.append(
            {
                "instance_id": f"instance-{index}",
                "workflow_id": "wf",
                "trace_id": warning.trace_id,
                "title": "核签",
                "created_at": "2026-02-01T12:00:00Z",
                "payload": {"event_id": warning.event_id} if source != "unverified" else {},
            }
        )
    monkeypatch.setattr(container.workflow, "waiting_overview", lambda: waiting)
    snapshot = (await client.get("/api/v1/overview")).raise_for_status().json()
    assert snapshot["inbox"]["data"]["alerts"]["data"]["field_level"] == 2
    for kind in ("workflows", "alerts"):
        counts = snapshot["inbox"]["data"][kind]["data"]["source_counts"]
        assert counts == {"field": 1, "drill": 1, "unverified": 1, "replay": 1}
        for group in counts:
            response = await client.get("/api/v1/overview/inbox", params={"kind": kind, "source": group})
            group_data = response.raise_for_status().json()["data"]
            assert group_data["total"] == counts[group]
            assert [item["source"] for item in group_data["items"]] == [group]
    field_id = "wrn_0000000000000000"
    assert [row["id"] for row in snapshot["map"]["data"]["features"] if row["kind"] == "warning"] == [field_id]
    for n in range(201):
        other = f"other-{n:04d}"
        await container.store.warnings.put(warning.model_copy(update={"warning_id": other}))
        await container.alerts.raise_from_broadcast({"warning_id": other, "drill": True, "risk_level": 1, "regions": ["540121"]})
        if n >= 198:
            boundary = (await client.get("/api/v1/overview")).raise_for_status().json()
            assert boundary["map"]["data"]["warnings"]["data"]["items"][0]["warning_id"] == field_id
    default = (await client.get("/api/v1/overview")).raise_for_status().json()
    assert default["map"]["data"]["warnings"]["data"]["items"][0]["warning_id"] == field_id
    old_id = "wrn_0000000000000001"
    exact = (await client.get("/api/v1/overview", params={"warning_id": old_id})).raise_for_status().json()
    summary = exact["map"]["data"]["warnings"]["data"]
    assert summary["selected_status"] == "selected"
    assert summary["items"][0]["warning_id"] == old_id
    assert summary["items"][0]["source_scope"] == "drill"
    assert len(summary["items"]) == 8


async def test_overview_latest_risk_and_sections_degrade_independently(
    client: httpx.AsyncClient, container: PlatformContainer, monkeypatch: pytest.MonkeyPatch
) -> None:
    warning = WarningRecord(
        event_id="event-a",
        trace_id="trace-a",
        hazard_type="debris_flow",
        region_codes=["540121"],
        risk_level=RiskLevel.ORANGE,
        title_zh="站点预警",
        body_zh="持续复核",
    )
    await container.store.warnings.put(warning)
    for region, level in (("540121", RiskLevel.RED), ("540121", RiskLevel.ORANGE), ("540221", RiskLevel.RED), ("540221", RiskLevel.NONE)):
        verdict = RiskVerdict(
            hazard_type=HazardType.DEBRIS_FLOW,
            region_code=region,
            risk_level=level,
            confidence=0.73121,
            rationale="区域最新研判",
            data_provenance=DataProvenance(is_mock=True, disclaimer="演练"),
        )
        await container.store.chains.add(
            ChainResult(
                trace_id="trace-test",
                event_id="event-test",
                verdict=verdict,
                warning=warning if level == RiskLevel.ORANGE else None,
                degradations=["使用规则兜底"],
            )
        )
    monkeypatch.setattr(container, "alerts", None)
    body = (await client.get("/api/v1/overview")).raise_for_status().json()
    alerts = body["inbox"]["data"]["alerts"]
    assert alerts["status"] == "unavailable"
    assert alerts["as_of"] is None
    assert alerts["data"] is None
    assert body["map"]["data"]["warnings"]["data"]["items"][0]["warning_id"] == warning.warning_id
    assert body["risk"]["data"]["items"] == []
    (risk,) = body["risk"]["data"]["drill_items"]
    assert (risk["region_code"], risk["risk_level"], risk["confidence"]) == ("540121", 2, 0.7312)
    assert (risk["warning_id"], risk["is_mock"], risk["degraded"], risk["disclaimer"]) == (warning.warning_id, True, True, "演练")


async def test_drill_window_cannot_replace_or_evict_field_risk(client: httpx.AsyncClient, container: PlatformContainer) -> None:
    for index in range(26):
        is_drill = index > 0
        await container.store.chains.add(
            ChainResult(
                trace_id=f"trace-{index}",
                event_id=f"event-{index}",
                verdict=RiskVerdict(
                    hazard_type=HazardType.DEBRIS_FLOW,
                    region_code="540121",
                    risk_level=RiskLevel.NONE if is_drill else RiskLevel.RED,
                    confidence=0.8,
                    rationale="test",
                    data_provenance=DataProvenance(data_kind="mock" if is_drill else "observed", is_mock=is_drill),
                ),
            )
        )
    await container.store.chains.add(
        ChainResult(
            trace_id="legacy-unknown",
            event_id="legacy-event",
            verdict=RiskVerdict(
                hazard_type=HazardType.DEBRIS_FLOW,
                region_code="540121",
                risk_level=RiskLevel.NONE,
                confidence=0.8,
                rationale="legacy",
            ),
        )
    )
    result = (await client.get("/api/v1/overview")).raise_for_status().json()["risk"]["data"]
    assert [row["trace_id"] for row in result["items"]] == ["trace-0"]
    assert result["drill_items"] == []
    assert result["unverified_regions"] == 1


async def test_overview_caps_large_rows_and_preserves_exact_delivery_totals(
    client: httpx.AsyncClient, container: PlatformContainer
) -> None:
    long_text = '"\\\n地' * 300
    long_id = "s" * 121
    for index in range(20):
        station_id = f"{long_id}{index:02d}"
        region_code = f"54{index:022d}"
        await container.store.upsert_station(
            station_id, region_code, 85.40123456789, 28.30123456789, name_zh=long_text, hazard_focus=[long_text] * 20
        )
        await container.store.telemetry.add(
            [
                _reading(station_id, "2026-01-02T01:01:00Z", 7, region_code=region_code, metric="m" * 64).model_copy(
                    update={"source": "weather_api", "unit": long_text}
                )
            ]
        )
        await container.store.chains.add(
            ChainResult(
                trace_id=f"trace{index:02d}" + long_id,
                event_id=f"event{index:02d}" + long_id,
                verdict=RiskVerdict(
                    hazard_type=HazardType.DEBRIS_FLOW,
                    region_code=region_code,
                    risk_level=RiskLevel.RED,
                    confidence=0.8,
                    rationale=long_text,
                    data_provenance=DataProvenance(data_kind="observed", is_mock=False, disclaimer=long_text[:500]),
                ),
            )
        )
    for index in range(9):
        await container.store.warnings.put(
            WarningRecord(
                warning_id=f"wrn_{index:03d}" + long_id,
                event_id=f"event{index:02d}" + long_id,
                trace_id=f"trace{index:02d}" + long_id,
                released_at="2026-01-02T01:00:00Z",
                hazard_type="debris_flow",
                region_codes=[f"54{code:022d}" for code in range(30)],
                risk_level=RiskLevel.RED,
                title_zh=long_text,
                body_zh=long_text,
                body_bo=long_text,
                audiences=[long_text] * 30,
                channels=[long_text] * 30,
                deliveries=[DeliveryAttempt(channel=long_text, audience_count=7, status="delivered") for _ in range(30)],
            )
        )

    response = (await client.get("/api/v1/overview")).raise_for_status()
    body = response.json()
    assert len(response.content) <= 100 * 1024
    assert len(body["risk"]["data"]["items"]) == 20
    assert len(body["monitoring"]["data"]["readings"]) == 20
    assert len(body["map"]["data"]["features"]) == 200
    assert body["map"]["data"]["truncated"] is True
    warnings = body["map"]["data"]["warnings"]["data"]["items"]
    assert len(warnings) == 8
    assert warnings[0]["deliveries_truncated"] is True
    assert warnings[0]["reach_summary"]["attempts"] == 30
    assert warnings[0]["reach_summary"]["audienceCount"] == 210
