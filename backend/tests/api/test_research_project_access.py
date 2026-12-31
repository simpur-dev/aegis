"""Project boundaries in the research repository and tools, independent of HTTP authentication."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from aegis.agents.hazards import user_image
from aegis.agents.hazards.manager_agent.dispatcher import AGENT_FEEDBACK, bus_request_for
from aegis.api.deps import get_container
from aegis.api.routers import hazards, hazards_image, hazards_review
from aegis.services.access import Access, request_access
from aegis.services.assistant import ActionContext, ResolvedTargets
from aegis.services.assistant.actions import research
from aegis.services.assistant.base import ActionError
from aegis.services.review import store as reviews
from aegis.services.runs import RunService, RunStore, evidence
from aegis.services.runs import service as runs
from aegis.services.runs.submission import submit_research_run

BASE = "/api/v1/hazards"
STUDY = {"hazard_type": "debris_flow", "user_request": "发起波密县泥石流易发性研究", "region": "波密县"}
VERSION = "1" * 64


@contextmanager
def identity(project, *, write=True, export=True, revalidate=None):
    token = request_access.set(
        Access(
            operator_id="assigned",
            person_id="person",
            project_id=project,
            revision="1",
            can_start=write,
            can_export=export,
            revalidate=revalidate or AsyncMock(return_value=True),
        )
    )
    try:
        yield
    finally:
        request_access.reset(token)


@pytest.fixture
async def isolated(tmp_path, monkeypatch):
    ledger = RunStore(tmp_path / "runs.sqlite")
    review = reviews.ReviewStore(tmp_path / "reviews.sqlite")
    service = RunService(ledger)
    monkeypatch.setattr(runs, "_service", service)
    monkeypatch.setattr(reviews, "_review_store", review)
    monkeypatch.setenv("AEGIS_HAZARD_IMAGE_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(user_image, "_image_store", {})
    monkeypatch.setattr(runs, "input_version", lambda kind=None: VERSION)
    monkeypatch.setattr(research, "input_version", lambda kind=None: VERSION)
    app = FastAPI()
    for router in (hazards, hazards_review, hazards_image):
        app.include_router(router.build_router())
    ctn = SimpleNamespace(gateway=SimpleNamespace(dispatch=AsyncMock(return_value=SimpleNamespace(payload={"task_status": "completed"}))))
    app.dependency_overrides[get_container] = lambda: ctn
    service.bind(ctn)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            yield client, service, review, ctn
    finally:
        await asyncio.gather(*service._tasks.values())
        ledger.close()
        review.close()


def insert(store, **fields):
    key = store.create(request=fields, hazard_type="debris_flow", region="波密县")["run_id"]
    store.append_event(key, {"type": "planned"})
    store.set_result(key, {"final_report": {"report_document": {"sections": [{"title": "test"}]}}})
    store.set_status(key, "completed")
    return key


@pytest.mark.asyncio
async def test_summary_memo_respects_access_and_both_sqlite_change_counters(isolated):
    from aegis.services.runs.store import RunFilters

    _, service, _, _ = isolated
    store = service.store
    filters = RunFilters(include_outcome=True)
    with identity("a"):
        alpha = insert(store)
    with identity("b"):
        beta = insert(store)
        service.list(1, filters=filters)[0]["run_id"] = "poisoned"
        assert service.list(1, filters=filters)[0]["run_id"] == beta
    with identity("a"):
        assert service.list(1, filters=filters)[0]["run_id"] == alpha
        assert not service.list(1, filters=RunFilters(include_outcome=True, regions=("吉隆县",)))
        second = insert(store)
        assert service.list(2, filters=filters)[0]["run_id"] == second
        assert {r["run_id"] for r in service.list(1, filters=filters)} == {second}
        other = sqlite3.connect(store._path)
        try:
            with other:
                other.execute("UPDATE research_ownership SET project_id='b' WHERE object_id=?", (second,))
        finally:
            other.close()
        assert service.list(1, filters=filters)[0]["run_id"] == alpha


@pytest.mark.asyncio
async def test_scope_precedes_recent_limit_and_report_status(isolated):
    client, service, _, _ = isolated
    store = service.store
    public = insert(store)
    spoof = insert(store, project_id="a")
    with identity("a"):
        key = insert(store)
    with identity("b"):
        for _ in range(10):
            foreign = insert(store)
    with identity("a"):
        assert [row["run_id"] for row in service.list(1)] == [key]
        assert service.status(key)["events"]
        assert not store.events(foreign)
        assert store.evidence(key)["status"] == "unavailable"
        assert (await client.get(f"{BASE}/runs/{key}/export?format=json")).status_code == 200
        args, problem = research.research_args("research.query", "查询本项目波密最近的泥石流研究任务")
        assert not problem
        query = research.ResearchQuery()
        answer = await query.execute(ResolvedTargets(), research.ResearchQueryParams(**args), ActionContext(session_id="test"))
        assert [row["run_id"] for row in answer.data["research_runs"]] == [key]
        for other in (public, foreign, spoof):
            for suffix in ("", "/evidence", "/deliverables", "/report", "/export"):
                assert (await client.get(f"{BASE}/runs/{other}{suffix}")).status_code == 404
            answer = await query.execute(ResolvedTargets(), research.ResearchQueryParams(run_id=other), ActionContext(session_id="test"))
            assert not answer.data["research_runs"]
    with identity("a", write=False, export=False):
        assert (await client.get(f"{BASE}/runs/{key}/export")).status_code == 403
        assert (await client.post(f"{BASE}/runs", json=STUDY)).status_code == 403
    with identity(None):
        assert store.get(key) is None and not store.list()
    assert store.get(key) is None and [row["run_id"] for row in service.list()] == [public]


@pytest.mark.asyncio
async def test_scoped_images_reviews_and_server_reviewer(isolated):
    client, _, review, _ = isolated
    images = BASE + "/images"
    queue = BASE + "/reviews"

    def draft():
        return review.create(region="波密", hazard_type="debris_flow", event_id="", ai_analysis={}, ai_advice={})["review_id"]

    old = draft()
    with identity("a"):
        key = draft()
        draft()
        response = await client.post(images, files={"file": ("one.png", b"\x89PNG\r\n\x1a\n_test", "image/png")})
        image = response.json()["image_id"]
        assert "_project" not in response.json()
        assert (await client.get(images)).json()["count"] == 1
        assert not user_image.build_image_evidence([image])["count"]
        assert (await client.get(f"{queue}/{old}")).status_code == 404
        assert (await client.post(f"{BASE}/runs", json={**STUDY, "image_ids": [image]})).status_code == 422
    body = {"action": "approve", "reviewer": "client-not-trusted"}
    with identity("b"):
        for _ in range(6):
            draft()
        assert (await client.get(images)).json()["items"] == []
        assert (await client.get(f"{images}/{image}")).status_code == 404
        assert (await client.delete(f"{images}/{image}")).status_code == 404
        assert (await client.get(f"{queue}/{key}")).status_code == 404
        assert (await client.post(f"{queue}/{key}/actions", json=body)).status_code == 404
    with identity("a", write=False):
        assert (await client.post(f"{queue}/{key}/actions", json=body)).status_code == 403
        assert (await client.delete(f"{images}/{image}")).status_code == 403
    with identity("a"):
        page = (await client.get(queue, params={"limit": 1})).json()
        assert page["total"] == 2 and len(page["items"]) == 1
        next_page = (await client.get(queue, params={"limit": 1, "after": page["next_after"]})).json()
        assert next_page["total"] == 2 and next_page["items"][0]["review_id"] != page["items"][0]["review_id"]
        item = (await client.post(f"{queue}/{key}/actions", json=body)).json()
        assert item["reviewer"] == "assigned"
        assert (await client.delete(f"{images}/{image}")).status_code == 200
    assert [r["review_id"] for r in review.list()] == [old]


@pytest.mark.asyncio
async def test_project_rejects_unbounded_modes_before_dispatch(isolated):
    client, service, _, ctn = isolated
    with identity("a"):
        for options in (
            {"project_id": "other"},
            {"_approved_version": VERSION},
            {"event_id": "evt_aaaaaaaaaaaa"},
            {"study_kind": "live"},
            {"study_kind": "standard"},
            {"task_type": "warning_only"},
            {"require_simulation": True},
            {"preset_scenario_configs": [{"project_id": "other"}]},
        ):
            assert (await client.post(BASE + "/runs", json={**STUDY, **options})).status_code == 422
        for route in ("/workflow", "/workflow/multi", "/reports/export"):
            assert (await client.post(BASE + route, json=STUDY)).status_code == 403
        assert not service.list()
    ctn.gateway.dispatch.assert_not_awaited()
    with pytest.raises(ValueError, match="停止复核"):
        bus_request_for(AGENT_FEEDBACK, {"study_kind": "susceptibility"})


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["version", "membership", "none"])
async def test_recheck_after_queue_before_dispatch(isolated, monkeypatch, change):
    client, service, _, ctn = isolated
    semaphore = asyncio.Semaphore(0)
    service._semaphore = semaphore
    valid = AsyncMock(side_effect=[True, change != "membership"])
    with identity("a", revalidate=valid):
        response = await client.post(BASE + "/runs", json=STUDY)
        row = response.json()["runs"][0]
        key = row["run_id"]
        assert row["input_version"] == VERSION
        assert service.store.get(key)["request"]["input_version"] == VERSION
        if change == "version":
            monkeypatch.setattr(runs, "input_version", lambda kind=None: "2" * 64)
        semaphore.release()
        await asyncio.gather(*service._tasks.values())
        if change == "none":
            assert service.status(key)["status"] == "completed"
            payload = ctn.gateway.dispatch.await_args.args[2]
            assert payload["study_kind"] == "susceptibility"
            assert not {"project_id", "input_version", "person_id", "operator_id"}.intersection(payload)
        else:
            assert service.status(key)["status"] == "failed"
            ctn.gateway.dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_approved_study_cannot_use_a_replaced_index(isolated, monkeypatch):
    _, service, _, ctn = isolated
    action = research.ResearchStart(lambda req: submit_research_run(ctn, req), lambda area: area)
    params = research.ResearchStartParams(**STUDY)
    with identity("a"):
        monkeypatch.setattr(runs, "input_version", lambda kind=None: "3" * 64)
        with pytest.raises(ActionError):
            await action.execute(ResolvedTargets(), params, ActionContext(session_id="test", input_version=VERSION))
        assert not service.list()
    ctn.gateway.dispatch.assert_not_awaited()


def test_evidence_binds_actual_files_and_immutable_outputs(monkeypatch):
    registry = {
        "artifacts": {"manifest": "dataset-v1", "indexes": {"index.sqlite": "i", "literature.sqlite": "l"}},
        "batch_id": "abc",
        "registered_at": "2026-01-01T00:00:00Z",
        "steps": [{"tool": "verify"}],
        "sources": {
            "a/data.csv": {"dataset_id": "dataset", "sha256": "d"},
            "a/guide.pdf": {"dataset_id": "doc", "sha256": "s", "document": "guide", "excerpts": {"e": 3}},
        },
    }
    monkeypatch.setattr(evidence, "_registry", lambda kind=None: (VERSION, registry))
    study = {
        "version": "dataset-v1",
        "sources": [{"file": "data.csv", "sha256": "d"}],
        "citation_status": "ready",
        "citations": [{"file": "guide.pdf", "sha256": "s", "excerpt_sha256": "e", "page": 3}],
    }
    result = {"research_result": {"value": 0}, "final_report": {"study": study}}
    receipt = evidence.build_receipt("run", result, VERSION)
    assert receipt["status"] == "verified" and [i["dataset_id"] for i in receipt["inputs"]] == ["dataset", "doc"]
    assert receipt["outputs"][0]["sha256"] == evidence.digest(result["research_result"])
    assert not evidence.build_receipt("run", result, "obsolete")["inputs"]
    study["citations"][0]["page"] = 4
    partial = evidence.build_receipt("run", result, VERSION)
    assert partial["status"] == "partial" and len(partial["inputs"]) == 1
    study["sources"][0]["sha256"] = "wrong"
    assert evidence.build_receipt("run", result, VERSION)["status"] == "unavailable"
