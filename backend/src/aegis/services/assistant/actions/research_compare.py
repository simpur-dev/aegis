"""Read only pinned snapshots. Neither re-run agents nor substitute today's catalog."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import PurePosixPath

from aegis.agents.hazards import terrain_catalog
from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME
from aegis.services.assistant.actions.research_filters import region_names
from aegis.services.runs.evidence import digest, recorded_sources
from aegis.services.runs.store import RunStore


def _gap(reason: str) -> dict:
    return {"state": "incomplete", "summary": reason}


def _metrics(report: dict) -> dict:
    """Only take scalars from the hashed research output. Never pair across units."""
    values = {}
    study = (report.get("research_result") or {}).get("study") or {}
    for row in study.get("metrics") or []:
        key = (row.get("label"), row.get("unit") or "")
        value = row.get("value")
        if not isinstance(key[0], str) or not key[0] or not isinstance(key[1], str):
            continue
        # A duplicate label has no unambiguous counterpart.
        values[key] = value if key not in values and type(value) in (int, float) and math.isfinite(value) else None
    return values


def _snapshot(store: RunStore, run_id: str, *, verification: bool = False) -> dict:
    # Both reads go through RunStore's project visibility guard. report() would
    # overlay later human reviews, invalidating the original output fingerprints.
    run = store.get(run_id)
    receipt = store.evidence(run_id)
    if not run or not receipt:
        return _gap("当前项目内无法核实这两项任务。")
    request = run.get("request") or {}
    report = run.get("result") or {}
    if run["status"] != "completed" or not report:
        return _gap("有任务尚未完整完成，请选择两项已完成研究。")
    if report.get("region") != run["region"] or report.get("hazard_type") != run["hazard_type"] or run["run_id"] != run_id:
        return _gap("登记的区域、灾种或编号与报告不一致。")
    if not request.get("study_kind") or request["study_kind"] == "live":
        return _gap("只对比有明确研究类型的离线研究。")
    version = request.get("input_version")
    if (
        receipt.get("status") != "verified"
        or not version
        or receipt.get("input_version") != version
        or receipt.get("run_id") != run_id
        or report.get("run_id") != run_id
        or not receipt.get("inputs")
        or not receipt.get("outputs")
    ):
        return _gap("任务、报告或输入回执的编号与版本未能完整核实。")
    inputs: dict[tuple, list] = defaultdict(list)
    batches = set()
    # The run pins the whole registry. Each consumed file pins the manifest
    # within that registry, also captured by the agent at research time.
    study = (report.get("research_result") or {}).get("study") or {}
    final = (report.get("final_report") or {}).get("study") or {}
    # The manager may add an audit. The displayed numbers and citations must
    # still be those of the research output covered by the receipt hash.
    if (
        not study
        or study.get("kind") != request["study_kind"]
        or study.get("region") != run["region"]
        or study.get("hazard") != HAZARD_CN_NAME[run["hazard_type"]]
        or any(
            study.get(k) != final.get(k)
            for k in (
                "kind",
                "version",
                "region",
                "hazard",
                "metrics",
                "sources",
                "citations",
                "citation_status",
                "terrain_window",
                "terrain_manifest",
            )
        )
    ):
        return _gap("研究产物与最终报告的范围、指标或引用不一致。")
    manifest = study.get("version")
    window = study.get("terrain_window") or {}
    # Older verified runs store their footprint only in the hashed data-agent output.
    # Never infer it from the current region dictionary or a newly installed tile.
    terrain = (report.get("data_result") or {}).get("terrain") or {}
    coverage = terrain.get("coverage") or {}
    footprint = coverage.get("requested_bbox")
    if request["study_kind"] in terrain_catalog.KINDS and (
        not terrain.get("available")
        or coverage.get("clipped") is not False
        or coverage.get("coverage_ratio") != 1
        or not footprint
        or set(footprint) != {"lat_min", "lat_max", "lon_min", "lon_max"}
        or (coverage.get("mosaic") or {}) != window
    ):
        return _gap("原始数据回执没有可核实的完整地形窗口。")
    if window and (
        window.get("requested_bbox") != footprint
        or window.get("coverage_ratio") != 1
        or window.get("missing_tiles")
        or window.get("valid") != window["width"] * window["height"]
        or {source["file"]: source["sha256"] for source in study["sources"] if source["file"].endswith(".hgt.gz")}
        != {name + ".hgt.gz": row["sha256"] for name, row in window["tiles"].items()}
    ):
        return _gap("研究窗口覆盖或高程来源不完整，无法比较地形。")
    refs = recorded_sources(report)
    sources = []
    if not manifest or len(refs) != len(receipt["inputs"]):
        return _gap("原报告缺少可逐项核对的输入清单。")
    for index, (item, (agent, tool, source)) in enumerate(zip(receipt["inputs"], refs, strict=True)):
        artifact = "literature.sqlite" if tool == "literature.retrieve" else "index.sqlite"
        if source.get("supplement"):
            artifact = terrain_catalog.ARTIFACT
            if not source["file"].endswith(".hgt.gz") or item.get("artifact_sha256") != study.get("terrain_manifest"):
                return _gap("补充地形清单与报告中的登记版本不一致。")
        if (
            item.get("version") != manifest
            or not all(item.get(k) for k in ("dataset_id", "file", "batch_id", "agent", "step"))
            or agent != item["agent"]
            or tool != item["step"]
            or source.get("sha256") != item.get("sha256")
            or source.get("file") not in (item["file"], PurePosixPath(item["file"]).name)
            or (
                tool == "literature.retrieve"
                and (not item.get("page") or any(item.get(k) != source.get(k) for k in ("page", "excerpt_sha256")))
            )
            or not all(re.fullmatch("[a-f0-9]{64}", item.get(k) or "") for k in ("sha256", "artifact_sha256"))
            or not item.get("steps")
            or item["steps"][-1].get("tool") != tool
            or item.get("artifact") != artifact
            or not re.fullmatch(r"register_[a-f0-9]{32}", item["batch_id"])
        ):
            return _gap("输入版本、文件摘要或处理批次缺失或不一致。")
        batches.add(item["batch_id"])
        if verification:
            tools = [step.get("tool") for step in item["steps"]]
            if not all(isinstance(t, str) and 0 < len(t) <= 160 for t in tools):
                return _gap("历史处理步骤缺少工具名称。")
            sources.append(
                {
                    "input_index": index,
                    "fingerprint": item.get("excerpt_sha256") or item["sha256"],
                    "file": PurePosixPath(item["file"]).name,
                    "dataset_id": item["dataset_id"],
                    "step": item["step"],
                    "tools": tools,
                    "sha256": item["sha256"],
                    "artifact_sha256": item["artifact_sha256"],
                }
            )
        citation = None
        if tool == "literature.retrieve":
            if not re.fullmatch("[a-f0-9]{64}", item.get("excerpt_sha256") or ""):
                return _gap("文献摘录缺少可核对的摘要。")
            citation = {k: source.get(k) for k in ("page", "locator", "section", "topic", "excerpt_sha256")}
        inputs[item["dataset_id"], item["file"], item["agent"], item["step"]].append(
            {
                "sha256": item["sha256"],
                "artifact_sha256": item["artifact_sha256"],
                "steps": digest(item["steps"]),
                "citation": citation,
                "index": index,
            }
        )
    if len(batches) != 1:
        return _gap("登记版本对应多个原始批次，无法确定来源。")
    outputs = {
        key.removesuffix("_result") + "_agent": digest(value)
        for key, value in report.items()
        if key.endswith("_result") and isinstance(value, dict) and value
    }
    expected = {entry.get("agent"): entry.get("sha256") for entry in receipt["outputs"]}
    if len(expected) != len(receipt["outputs"]) or outputs != expected:
        return _gap("智能体产物与已登记的输出摘要不一致，无法确认差异。")
    outcome = (report.get("final_report") or {}).get("assessment_outcome") or {}
    fields = {
        name.removesuffix("_result") + "_agent": {k: digest(v) for k, v in value.items()}
        for name, value in report.items()
        if name.endswith("_result") and isinstance(value, dict)
    }
    cleaning = ((report.get("data_result") or {}).get("processed_data") or {}).get("cleaning_report") or {}
    return {
        "run_id": run_id,
        "metrics": _metrics(report),
        "region": run["region"],
        "hazard": run["hazard_type"],
        "study": request["study_kind"],
        "manifest": manifest,
        "window": footprint if request["study_kind"] in terrain_catalog.KINDS else None,
        "quality": {key: cleaning.get(key) for key in ("total_input", "total_output", "duplicates_removed")},
        "version": version,
        "sources": sources,
        "radius": study.get("radius_km"),
        "analysis_time": request.get("analysis_time") or None,
        "method": (report.get("research_result") or {}).get("method"),
        "batches": sorted(batches),
        "inputs": inputs,
        "outputs": outputs,
        "fields": fields,
        "statuses": report.get("agent_status") or {},
        "outcome": str(outcome.get("label") or "")[:100],
        "reason": str(outcome.get("reason") or "")[:240],
    }


def _input_diff(key: tuple, first: list, second: list) -> dict | None:
    # Keep positions for navigation. Order alone is not a scientific difference.
    def signatures(rows: list) -> list:
        return sorted(digest({k: v for k, v in row.items() if k != "index"}) for row in rows)

    if signatures(first) == signatures(second):
        return None
    row: dict = {"dataset_id": key[0], "file": PurePosixPath(key[1]).name, "agent": key[2], "step": key[3]}
    row["positions"] = [
        [{"index": item["index"], "fingerprint": (item["citation"] or {}).get("excerpt_sha256") or item["sha256"]} for item in group]
        for group in (first, second)
    ]
    if not first or not second:
        row.update(change="仅第一项" if first else "仅第二项", fields=["presence"])
        return row
    fields = {"sha256": "原件内容", "artifact_sha256": "索引产物", "steps": "处理步骤", "citation": "引用段落"}
    different = [k for k in fields if {digest(r[k]) for r in first} != {digest(r[k]) for r in second}]
    if len(first) != len(second):
        different.append("count")
        fields["count"] = "读取次数"
    if not different:
        # Same set but different frequency or assignment of input records.
        different = ["association"]
        fields["association"] = "记录关联"
    row.update(change="、".join(fields[k] for k in different) + "不同", fields=different)
    if "citation" in different:
        row["citations"] = [[r["citation"] for r in group if r["citation"]][:3] for group in (first, second)]
    return row


def compare_runs(store: RunStore, run_ids: list[str], *, verification: bool = False) -> dict:
    if len(run_ids) != 2 or len(set(run_ids)) != 2:
        return _gap("当前条件下不足两项可访问的研究任务，请调整范围或指定两个编号。")
    try:
        left, right = (_snapshot(store, rid, verification=verification) for rid in run_ids)
    except (ValueError, KeyError, AttributeError, TypeError, IndexError, OverflowError):
        return _gap("研究回执结构异常，无法确认差异。")
    for item in (left, right):
        if item.get("state") == "incomplete":
            return item
    if not left["region"] or right["region"] not in region_names(left["region"]) or not left["hazard"] or left["hazard"] != right["hazard"]:
        return _gap("地区或灾种不一致，请选择同一范围的两项研究。")
    if left["study"] != right["study"]:
        return _gap("两次研究的目标不同，不能直接比较。请选择同一种研究类型。")
    if verification:
        if left["analysis_time"] != right["analysis_time"] or (left["study"] == "reconstruction" and not left["analysis_time"]):
            return _gap("两次研究的分析时刻不一致或事件日期缺失，请先核对时间口径。")
        if left["radius"] != right["radius"] or not left["radius"]:
            return _gap("研究半径不同或未登记，请先核对空间范围。")
    if left["window"] != right["window"] or (left["study"] in terrain_catalog.KINDS and not left["window"]):
        return _gap("两次研究的高程窗口不同或未登记，不能比较地形。")
    a, b = left["inputs"], right["inputs"]
    keys = sorted(a.keys() | b.keys())
    changes = [changeset for key in keys if (changeset := _input_diff(key, a.get(key, []), b.get(key, [])))]
    if left["version"] == right["version"] and (
        left["manifest"] != right["manifest"]
        or left["batches"] != right["batches"]
        or any({"sha256", "artifact_sha256"} & set(c["fields"]) for c in changes)
    ):
        return _gap("同一登记版本中的批次、清单或文件校验和存在冲突，请复核原回执。")
    stages = []
    for agent in sorted(set(left["outputs"]) | set(right["outputs"]) | set(left["statuses"]) | set(right["statuses"])):
        first, second = left["fields"].get(agent, {}), right["fields"].get(agent, {})
        stages.append(
            {
                "agent": agent,
                "first": left["statuses"].get(agent),
                "second": right["statuses"].get(agent),
                "fields": [k for k in sorted(first.keys() | second.keys()) if first.get(k) != second.get(k)][:10]
                if first and second
                else [],
                "changed": left["outputs"][agent] != right["outputs"][agent]
                if agent in left["outputs"] and agent in right["outputs"]
                else None,
            }
        )
    labels = {
        "data_agent": "数据",
        "research_agent": "研究",
        "feedback_agent": "反馈",
        "risk_agent": "风险",
        "simulation_agent": "模拟",
        "warning_agent": "预警",
    }
    changed = [labels.get(s["agent"], s["agent"]) for s in stages if s["changed"]]
    m1, m2 = left["metrics"], right["metrics"]
    metrics = [
        {
            "label": k[0],
            "unit": k[1],
            "first": m1.get(k),
            "second": m2.get(k),
            "changed": m1[k] != m2[k] if m1.get(k) is not None and m2.get(k) is not None else None,
        }
        for k in dict.fromkeys([*m1, *m2])
    ]
    summary = f"核对 {len(keys)} 项输入，{len(changes)} 项不同。"
    if changes and all(c["fields"] == ["citation"] for c in changes):
        summary += "原件与索引相同，选用的文献段落不同。"
    elif changes:
        summary += "差异涉及" + "、".join(dict.fromkeys(c["file"] for c in changes[:3])) + "。"
    if left["version"] != right["version"] or left["batches"] != right["batches"] or left["manifest"] != right["manifest"]:
        summary += "版本或批次不同。"
    if metrics:
        known = [m for m in metrics if m["changed"] is not None]
        summary += f"{len(known)} 项可比指标中 {sum(m['changed'] for m in known)} 项数值不同。"
        if len(known) != len(metrics):
            summary += f"另有 {len(metrics) - len(known)} 项缺少可比数值。"
    summary += "、".join(changed) + "环节的产物摘要不同。" if changed else "已核对的产物摘要一致。"
    if left["outcome"] and right["outcome"]:
        summary += "报告结论标签相同。" if left["outcome"] == right["outcome"] else "报告结论标签不同。"
    else:
        summary += "报告结论标签不全。"
    if any(s["changed"] is None for s in stages):
        summary += "部分环节缺少可比产物。"
    result: dict = {
        "state": "verified",
        "summary": summary,
        "input_count": len(keys),
        "change_count": len(changes),
        "changes": changes[:12],
        "stages": stages,
        "metrics": metrics[:20],
        "metric_count": len(metrics),
        "runs": [
            {key: r[key] for key in ("run_id", "version", "manifest", "quality", "batches", "outcome", "reason")} for r in (left, right)
        ],
    }
    if verification:
        for row, snapshot in zip(result["runs"], (left, right), strict=True):
            row["sources"] = snapshot["sources"]
            row["method"] = str(snapshot["method"] or "")[:100]
            row["radius_km"] = snapshot["radius"]
            row["analysis_time"] = snapshot["analysis_time"]
    return result
