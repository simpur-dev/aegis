"""Do not invent a citation or replay when several tasks share a duty chain."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from aegis.domain.chain import STAGE_ORDER
from aegis.integrations.dataset_lineage import _batches, _drill_source, assemble
from aegis.integrations.dataset_workbench import DatasetWorkbench
from aegis.services.assistant.actions.query import ChainExplain, ChainExplainParams
from aegis.services.assistant.base import ActionContext, ResolvedTargets

TRACE = "trc_0000000000000001"
EVENT = "evt_000000000001"
OTHER = "evt_000000000002"
WARN = "wrn_00000000000000000001"
TASK = "stu_0000000000000001"
SIBLING = "stu_0000000000000002"


def link(event=EVENT, warning=WARN, **more):
    return {
        "trace_id": TRACE,
        "event_id": event,
        "warning_id": warning,
        "task_unit_ids": [TASK, SIBLING],
        "source_scope": "drill",
        "stages": [
            {"name": "perceive", "ok": True, "mode": "local", "latency_ms": 0},
            {"name": "execute", "mode": "skipped", "ok": True, "latency_ms": 0},
        ],
        **more,
    }


def receipt(status="answered", stage="perceive", agent="real", **evidence):
    return {
        "dataset_id": "precip-daily",
        "version": "abc",
        "outcome": status,
        "stage": stage,
        "agent": agent,
        "trace_id": TRACE,
        "evidence": {"output": {}, **evidence},
    }


def report(links, rows, **kwargs):
    return assemble(links, rows, **{"trace": None, "event": None, "warning": None, "task": None, "limit": 20, **kwargs})


def test_drill_requires_every_stage_and_the_matching_original():
    ref = {
        "record_id": "nasa-glc:1",
        "event_date": "2010-05-04",
        "hazard_type": "landslide",
        "csv_record": 1,
        "file": "source.csv",
        "sha256": "a" * 64,
        "quality": "ok",
        "suggested_level": 2,
        "case_ids": ["case-a"],
    }
    chain = link(ok=True, acted=True, stages=[{"name": s, "ok": True, "recorded": True} for s in STAGE_ORDER])
    batches = [{"dataset_id": "nasa-glc", "version": "v", "batch_id": k, "operation": k} for k in ("clean", "import")]
    rows = []
    for stage in STAGE_ORDER:
        meta = {"event_id": EVENT, "import_batch_id": "import", "drill_source": ref.copy()}
        base = {"stage": stage, "trace_id": TRACE, "version": "v", "batch_refs": ["clean", "import"], "batch_status": "verified"}
        rows.append(dict(**base, dataset_id="nasa-glc", batch_id="clean", record_ids=["nasa-glc:1"], evidence=meta, usage="platform"))
        rows.append(dict(**base, dataset_id="knowledge-cases", record_ids=["case-a"], evidence={"event_id": EVENT}, usage="linked"))
    assert _drill_source(chain, rows, batches)["record_id"] == "nasa-glc:1"
    assert _drill_source(dict(chain, source_scope="unverified"), rows, batches) is None
    assert _drill_source(dict(chain, source_scope="field"), rows, batches) is None
    assert _drill_source(chain, rows[:-1], batches) is None
    assert _drill_source(chain, rows, batches[:1]) is None
    for change in ({"version": "other"}, {"record_ids": ["nasa-glc:2"]}, {"usage": "unverified"}, {"batch_status": "missing"}):
        assert _drill_source(chain, [dict(rows[0], **change), *rows[1:]], batches) is None
    rows[2]["evidence"]["event_id"] = OTHER
    assert _drill_source(chain, rows, batches) is None


def test_legacy_rule_hits_and_execution_are_not_dataset_receipts():
    hit = {"rule_id": "R-TEST", "evidence_refs": ["private"], "region_code": "540000"}
    original = {"instance_id": "wfi_old", "status": "succeeded", "version": 1}
    result = report([link(recorded_hits=[hit], executions=[original])], [], warning=WARN)
    assert result["state"] == "missing" and not result["batches"] and not result["items"]
    assert result["links"][0]["workflow_receipt"] == original
    assert "private" not in str(result)
    ambiguous = report([link(recorded_hits=[hit], executions=[original, original])], [], warning=WARN)
    assert "workflow_receipt" not in ambiguous["links"][0]


async def test_drill_receipt_requires_matching_region_chain_and_event():
    class Connection:
        async def fetch(self, query, ids):
            if "dataset_telemetry_rounds" not in query:
                return []
            sample = {"trace_id": TRACE, "event_id": EVENT}
            return [
                {
                    "id": "round",
                    "detail": {"stages": [{"key": "drill_chain", "status": "ok", "duration_ms": 1, "result_samples": [sample]}]},
                }
            ]

    item = {**receipt(event_id=EVENT), "dataset_id": "drills", "version": "runtime", "batch_id": "round"}
    assert await _batches(Connection(), [item])
    assert not await _batches(Connection(), [{**item, "evidence": {"event_id": OTHER}}])
    assert not await _batches(Connection(), [{**item, "dataset_id": "telemetry"}])


async def test_archive_replay_explanation_is_read_only_and_exact():
    from aegis.services.assistant.actions.query import TaskGet, TaskGetParams, WarningExplain, WarningExplainParams

    archive = {
        "record_id": "nasa-glc:668",
        "event_date": "2008-07-25",
        "suggested_level": 2,
        "hazard_type": "landslide",
        "region_code": "540000",
        "case_ids": ["x"],
        "published": False,
        "secret": "private",
        "tasks": [{"task_unit_id": TASK, "objective": "核对原件"}, {"task_unit_id": "not-in-this-chain", "objective": "private"}],
    }

    class Ledger:
        async def lineage_report(self, **keys):
            return report([link(archive=archive, source_scope="replay")], [receipt(event_id=EVENT, input="private")], **keys)

    ctx = ActionContext(session_id="s2")
    for action, params in [
        (WarningExplain({}, None, Ledger()), WarningExplainParams(warning_id=WARN)),
        (TaskGet({}, None, Ledger()), TaskGetParams(task_unit_id=TASK)),
    ]:
        result = await action.execute(ResolvedTargets(), params, ctx)
        assert result.data["scope"] == "replay" and result.data["published"] is False
        assert "未发布" in result.summary and "nasa-glc:668" in result.data["brief"]
        assert "private" not in str(result.data)
    archive["published"] = True
    value = await WarningExplain({}, None, Ledger()).execute(ResolvedTargets(), WarningExplainParams(warning_id=WARN), ctx)
    assert not value.data["found"]


def test_multi_stage_receipts_preserve_zero_missing_skip_and_failure():
    rows = [
        receipt("platform", agent=None),
        receipt("answered", "assess"),
        receipt("linked", "execute"),
        receipt("failed", "feedback"),
        receipt("cited", "plan", doc_id="D", output={"citations": ["D"]}),
        receipt("cited", "plan", doc_id="D", output={"citations": ["E"]}),
        receipt("answered", agent=None),
    ]
    result = report([link()], rows, warning=WARN)
    assert [row["usage"] for row in result["items"]] == ["platform", "answered", "linked", "failed", "cited", "unverified", "unverified"]
    stages = result["links"][0]["stages"]
    assert [s["name"] for s in stages] == list(STAGE_ORDER)
    assert stages[0]["latency_ms"] == 0 and stages[0]["recorded"] is True
    assert stages[1]["latency_ms"] is None and stages[1]["recorded"] is False
    assert stages[2]["receipt_indexes"] == [4, 5] and stages[2]["outcomes"] == {"cited": 1, "unverified": 1}
    assert stages[3]["mode"] == "skipped"
    assert len(report([link()], rows, warning=WARN, limit=1)["items"]) == 1
    assert report([link()], rows, warning=WARN, limit=1)["truncated"]


def test_warning_never_inherits_sibling_events_or_ambiguous_trace_only_receipts():
    first = link(shared_trace=True)
    second = link(OTHER, "wrn_00000000000000000002", shared_trace=True)
    rows = [receipt(), receipt(event_id=EVENT), receipt(event_id=OTHER), receipt(event_id=OTHER, warning_id=WARN)]
    result = report([first], rows, warning=WARN)
    assert len(result["items"]) == 1 and result["items"][0]["evidence"]["event_id"] == EVENT
    assert result["items"][0]["relation"] == "chain"
    both = report([first, second], rows, trace=TRACE)
    assert [group["stages"][0]["receipt_indexes"] for group in both["links"]] == [[0], [1]]
    assert len(report([first], rows, trace=TRACE, event=EVENT)["items"]) == 1
    assert report([first], [receipt()], warning=WARN)["state"] == "missing"


def test_same_task_in_two_traces_and_plan_wide_citation_are_distinct():
    used = receipt("cited", "plan", doc_id="A", task_unit_ids=[TASK], output={"citations": ["A"]})
    old = receipt("cited", "plan", doc_id="B", output={"citations": ["B"]})
    other_trace = "trc_0000000000000002"
    links = [link(), link(trace_id=other_trace)]
    rows = [used, old, {**used, "trace_id": other_trace}]
    report_a = report(links, rows, task=TASK)
    assert [item["usage"] for item in report_a["items"]] == ["cited", "linked", "cited"]
    assert [group["stages"][2]["receipt_indexes"] for group in report_a["links"]] == [[0, 1], [2]]
    report_b = report(links, rows, task=SIBLING)
    assert len(report_b["items"]) == 1
    assert report_b["items"][0]["usage"] == "linked" and report_b["items"][0]["relation"] == "chain"
    assert "明确引用" not in report_b["summary"]


async def test_batch_lookup_checks_trace_version_and_telemetry_sample():
    batch = str(uuid4())
    source = str(uuid4())
    good = {
        "dataset_id": "precip-daily",
        "version": "abc",
        "input_version": "abc",
        "operation": "replay",
        "id": batch,
        "steps": [{"id": "replay-query", "kept": 0, "input": "private"}],
        "trace_id": TRACE,
    }
    ingest = {
        "id": "round",
        "detail": {"stages": [{"key": "live_chain", "status": "ok", "duration_ms": 0, "result_samples": [{"trace_id": TRACE}]}]},
    }

    class Conn:
        async def fetch(self, sql, values):
            if "dataset_telemetry_rounds" in sql:
                return [ingest]
            return [good, {**good, "operation": "import", "id": source}]

    first = {**receipt(), "batch_id": batch, "source_batch_id": source}
    read = {**receipt(), "batch_id": "round", "dataset_id": "telemetry", "version": "runtime"}
    rows = [first, {**first, "trace_id": "unknown"}, {**first, "version": "missing"}, read, {**read, "trace_id": "other"}]
    batches = await _batches(Conn(), rows)
    assert [b["operation"] for b in batches] == ["replay", "import", "ingest"]
    assert batches[0]["steps"][0]["kept"] == 0 and "input" not in batches[0]["steps"][0]
    assert [r["batch_refs"] for r in rows] == [[batch, source], [source], [], ["round"], []]


async def test_replay_can_be_explained_by_event_after_restart_without_raw_evidence():
    class Ledger:
        def get_chain(self, key):
            return None

    class Replays:
        async def lineage_report(self, **keys):
            assert keys["event"] == EVENT
            return report(
                [link(source_scope="replay", warning=None, acted=False, ok=True)], [receipt(event_id=EVENT, input="private")], event=EVENT
            )

    value = await ChainExplain(Ledger(), Replays()).execute(
        ResolvedTargets(), ChainExplainParams(event_id=EVENT), ActionContext(session_id="s2")
    )
    assert value.data["scope"] == "replay" and value.data["trace_id"] == TRACE and value.data["warning_id"] is None
    assert "智能体已答复" in value.data["brief"] and "precip-daily" in value.data["evidence"]["stages"][0]["note"]
    assert "历史回放" in value.summary and "智能体已答复" in value.summary and "private" not in str(value.data)


async def test_memory_role_boundary_missing_and_unavailable(tmp_path):
    wb = DatasetWorkbench(root=tmp_path)
    wb.assets = {"precip-daily": SimpleNamespace(research_only=False), "restricted": SimpleNamespace(research_only=True)}
    wb._memory_receipts.extend([receipt(event_id=EVENT), {**receipt(event_id=EVENT), "dataset_id": "restricted"}])
    assert len((await wb.lineage_report(event=EVENT))["items"]) == 1
    assert (await wb.lineage_report(event=OTHER))["state"] == "missing"
    with pytest.raises(ValueError):
        await wb.lineage_report(trace=TRACE, warning=WARN)
    assert (await DatasetWorkbench(store=object(), root=tmp_path).lineage_report(trace=TRACE))["state"] == "unavailable"
