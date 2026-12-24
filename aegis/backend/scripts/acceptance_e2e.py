"""端到端验收（阶段 18 第六步）：四个场景**真实跑一遍**，不注入 Mock、不改数据。

场景（产品验收口径）：
  S1 单灾种        波密县滑坡
  S2 多灾种        波密县滑坡 + 泥石流（各灾种独立结论）
  S3 跨区域参考    参考达沃斯雪崩案例研究雪崩危险因素（跨区参考必须标注、不得当本地）
  S4 证据不足      S4a 可定位但基本没有数据的区域；S4b 区域无法定位（必须明确提示）

运行：
    cd backend && ./.venv/Scripts/python.exe scripts/acceptance_e2e.py

产物：`data/validation/acceptance_e2e.json`（逐场景的结构化事实 + 机器可判的检查项）。
**只记录事实**：本脚本不修改任何交付物、不补结论；检查项是"读结果判真假"，
不是"为了让检查通过而调整结果"。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "src"))

try:  # 部署面的 .env（灾种大模型密钥等）；没装 dotenv 时按环境变量已有值跑
    from dotenv import load_dotenv

    load_dotenv(BACKEND / ".env")
except ImportError:  # pragma: no cover
    pass

import httpx  # noqa: E402

from aegis.api.app import create_app  # noqa: E402
from aegis.config import Settings  # noqa: E402
from aegis.container import create_container  # noqa: E402

BASE = "http://testserver"
OUTPUT = BACKEND / "data" / "validation" / "acceptance_e2e.json"

SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "S1_single_landslide",
        "title": "单灾种：波密县滑坡",
        "endpoint": "/api/v1/hazards/workflow",
        "body": {
            "hazard_type": "landslide",
            "task_type": "full_analysis",
            "region": "西藏自治区林芝市波密县",
            "user_request": "分析波密县滑坡的形成条件、危险因素与历史活动证据",
        },
    },
    {
        "id": "S2_multi_landslide_debris",
        "title": "多灾种：波密县滑坡 + 泥石流",
        "endpoint": "/api/v1/hazards/workflow/multi",
        "body": {
            "hazard_types": ["landslide", "debris_flow"],
            "task_type": "full_analysis",
            "region": "西藏自治区林芝市波密县",
            "user_request": "同时研判波密县滑坡与泥石流风险",
        },
    },
    {
        "id": "S3_cross_region_avalanche",
        "title": "跨区域参考：参考达沃斯雪崩案例",
        "endpoint": "/api/v1/hazards/workflow",
        "body": {
            "hazard_type": "avalanche",
            "task_type": "full_analysis",
            "region": "西藏自治区林芝市波密县",
            "user_request": "参考瑞士达沃斯（SLF）雪崩案例，研究波密县雪崩的危险因素",
        },
    },
    {
        "id": "S4a_insufficient_evidence",
        "title": "证据不足：可定位但基本无数据的区域",
        "endpoint": "/api/v1/hazards/workflow",
        "body": {
            "hazard_type": "landslide",
            "task_type": "full_analysis",
            "region": "西藏自治区那曲市尼玛县",
            "user_request": "评估尼玛县滑坡风险",
        },
    },
    {
        "id": "S4b_region_unresolved",
        "title": "证据不足：区域无法定位（必须明确提示，不得退化成全国目录）",
        "endpoint": "/api/v1/hazards/workflow",
        "body": {
            "hazard_type": "landslide",
            "task_type": "full_analysis",
            "region": "西藏自治区",
            "user_request": "评估西藏自治区滑坡风险",
        },
    },
]


def _dig(payload: dict, *path: str, default: Any = None) -> Any:
    node: Any = payload
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node


def _summarize_run(payload: dict) -> dict:
    """把一次闭环结果压成"能判真假"的结构化事实（只读）。"""
    final = payload.get("final_report") or {}
    evidence = final.get("evidence_summary") or {}
    data = payload.get("data_result") or {}
    processed = data.get("processed_data") or {}
    region_filter = processed.get("region_filter") or payload.get("region_filter") or {}
    historical = data.get("historical_evidence") or {}
    research = payload.get("research_result") or {}
    classes = research.get("evidence_classes") or {}
    risk = payload.get("risk_result") or {}
    qualitative = risk.get("qualitative") or {}
    conditions = qualitative.get("conditions") or []
    feedback = payload.get("feedback_result") or {}
    advice = final.get("response_advice") or {}
    document = final.get("report_document") or {}

    status_count: dict[str, int] = {}
    for item in conditions:
        key = str(item.get("status") or "unknown")
        status_count[key] = status_count.get(key, 0) + 1

    cross_cases = list((classes.get("cross_region") or {}).get("cases") or [])
    analogs = list(historical.get("cross_region_analogs") or [])
    advice_items = list(advice.get("advice") or [])
    advice_kinds: dict[str, int] = {}
    for item in document.get("sections", []) if isinstance(document, dict) else []:
        if isinstance(item, dict) and item.get("id") == "advice":
            for entry in item.get("items") or []:
                kind = str(entry.get("kind") or "未分类")
                advice_kinds[kind] = advice_kinds.get(kind, 0) + 1

    return {
        "task_status": payload.get("task_status"),
        "agent_status": payload.get("agent_status") or {},
        "error_message": payload.get("error_message", ""),
        "error_history": [
            {"agent": item.get("agent"), "error_type": item.get("error_type"), "message": str(item.get("message", ""))[:160]}
            for item in (payload.get("error_history") or final.get("error_history") or [])[:6]
            if isinstance(item, dict)
        ],
        "human_review_required": bool(payload.get("human_review_required")),
        "region_filter": {
            "mode": region_filter.get("mode"),
            "matched": region_filter.get("matched"),
            "text_matched": region_filter.get("text_matched"),
            "text_matched_outside_area": region_filter.get("text_matched_outside_area"),
            "unresolved_reason": region_filter.get("unresolved_reason", ""),
        },
        "historical": {
            "case_count": historical.get("case_count"),
            "region_scope": historical.get("region_scope") or {},
            "cross_region_analog_count": len(analogs),
        },
        "research": {
            "status": research.get("status"),
            "local_available": bool((classes.get("local") or {}).get("available")),
            "cross_region_count": len(cross_cases),
            "academic_count": (classes.get("academic") or {}).get("count"),
            "unverified_count": (classes.get("unverified") or {}).get("count"),
            "criteria": [item.get("id") for item in (research.get("criteria") or [])],
            "gaps": research.get("gaps") or [],
        },
        "risk": {
            "assessment_path": risk.get("assessment_path"),
            "formal_risk_level": risk.get("formal_risk_level") or _dig(risk, "professional_assessment", "risk_level"),
            "evidence_sufficiency": risk.get("evidence_sufficiency") or qualitative.get("evidence_sufficiency"),
            "level_reason": risk.get("level_reason") or qualitative.get("level_reason", ""),
            "condition_status_count": status_count,
            "decisive_missing": qualitative.get("decisive_missing") or [],
            "revision_response": risk.get("revision_response") or {},
        },
        "feedback": {
            "status": feedback.get("status"),
            "issue_count": _dig(feedback, "summary", "issue_count", default=0),
            "categories": sorted({str(item.get("category")) for item in (feedback.get("feedback_items") or [])}),
        },
        "advice": {
            "count": len(advice_items),
            "generated_by": advice.get("generated_by"),
            "kinds_in_document": advice_kinds,
        },
        "report_document": {
            "sections": [section.get("id") for section in (document.get("sections") or []) if isinstance(section, dict)],
            "error": document.get("error", ""),
        },
        "checks": _checks(payload, region_filter, historical, classes, cross_cases, analogs, risk, qualitative, document),
    }


def _checks(payload, region_filter, historical, classes, cross_cases, analogs, risk, qualitative, document) -> dict:
    """机器可判的检查项（True/False + 说明），只读结果。"""
    scope_mode = str((historical.get("region_scope") or {}).get("mode") or "unspecified")
    cross_all_flagged = all(item.get("is_local") is False for item in cross_cases) and all(
        item.get("is_local") is False for item in analogs
    )
    decisive_unknown = [
        item.get("label")
        for item in (qualitative.get("conditions") or [])
        if item.get("role") == "decisive" and item.get("status") == "unknown"
    ]
    formal = str(risk.get("formal_risk_level") or _dig(risk, "professional_assessment", "risk_level") or "undetermined")
    sections = [section.get("id") for section in (document.get("sections") or []) if isinstance(section, dict)]
    return {
        "region_not_silently_national": {
            "ok": str(region_filter.get("mode") or "") != "" and (
                region_filter.get("mode") == "spatial" or bool(region_filter.get("unresolved_reason"))
            ),
            "detail": f"mode={region_filter.get('mode')}; unresolved_reason={region_filter.get('unresolved_reason', '')}",
        },
        "local_evidence_requires_spatial_scope": {
            "ok": (not (classes.get("local") or {}).get("available")) or scope_mode == "spatial",
            "detail": f"local.available={(classes.get('local') or {}).get('available')}; region_scope={scope_mode}",
        },
        "cross_region_all_marked_non_local": {
            "ok": cross_all_flagged,
            "detail": f"research_cross={len(cross_cases)}; data_analogs={len(analogs)}",
        },
        "unknown_never_becomes_low": {
            "ok": not (decisive_unknown and formal in {"low", "none", "无", "低"}),
            "detail": f"formal={formal}; decisive_unknown={decisive_unknown}",
        },
        "formal_level_undetermined_without_quantitative": {
            "ok": formal in {"undetermined", "unknown", ""} or "quantitative" in str(risk.get("assessment_path") or ""),
            "detail": f"formal={formal}; path={risk.get('assessment_path')}",
        },
        "report_document_has_eight_sections": {
            "ok": len(sections) == 8,
            "detail": f"sections={sections}",
        },
    }


async def _run_scenario(client: httpx.AsyncClient, scenario: dict) -> dict:
    started = time.monotonic()
    record: dict[str, Any] = {
        "id": scenario["id"],
        "title": scenario["title"],
        "endpoint": scenario["endpoint"],
        "request": scenario["body"],
    }
    try:
        response = await client.post(scenario["endpoint"], json=scenario["body"], timeout=900)
        record["http_status"] = response.status_code
        record["elapsed_s"] = round(time.monotonic() - started, 1)
        payload = response.json()
        if response.status_code != 200:
            record["error"] = payload
            return record
        if scenario["endpoint"].endswith("/multi"):
            record["hazard_types"] = payload.get("hazard_types")
            record["hazard_resolution"] = payload.get("hazard_resolution")
            record["aggregate"] = payload.get("aggregate")
            record["runs"] = [_summarize_run(item) for item in payload.get("results") or []]
        else:
            record["runs"] = [_summarize_run(payload)]
    except Exception as exc:  # 失败如实记录，不改写
        record["elapsed_s"] = round(time.monotonic() - started, 1)
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


async def main() -> int:
    settings = Settings(agent_runtime="real")
    container = create_container(settings)
    await container.start()
    app = create_app(settings, container=container)
    transport = httpx.ASGITransport(app=app)
    results: list[dict] = []
    try:
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            for scenario in SCENARIOS:
                print(f"[acceptance] {scenario['id']} …", flush=True)
                record = await _run_scenario(client, scenario)
                results.append(record)
                print(f"[acceptance] {scenario['id']} → {record.get('http_status')} ({record.get('elapsed_s')}s)", flush=True)
    finally:
        await container.shutdown()

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        json.dumps(
            {
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "agent_runtime": "real",
                "note": "真实链路验收；检查项只读结果，不修改任何交付物。",
                "scenarios": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[acceptance] 结果已写入 {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
