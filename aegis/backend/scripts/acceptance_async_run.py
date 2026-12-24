"""端到端验收（阶段 19 / P2）：异步研判任务**真实跑一遍**。

验证：
  1. 输入地区 + 研究任务 → 创建任务 → 拿到 run_id；
  2. 轮询看到的是**真实执行状态**（各 Agent 从"等待执行"到"正在执行"再到"已完成"）；
  3. 完成后能取到最终报告（含八段文档）；
  4. 页面刷新/进程重启后仍能凭 run_id 查回任务与报告；
  5. 任务失败时已完成 Agent 的交付物仍保留。

运行：cd backend && ./.venv/Scripts/python.exe scripts/acceptance_async_run.py
产物：data/validation/acceptance_async_run.json
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "src"))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND / ".env")
except ImportError:  # pragma: no cover
    pass

import httpx  # noqa: E402

from aegis.api.app import create_app  # noqa: E402
from aegis.config import Settings  # noqa: E402
from aegis.container import create_container  # noqa: E402

BASE = "http://testserver"
OUTPUT = BACKEND / "data" / "validation" / "acceptance_async_run.json"


async def main() -> int:
    settings = Settings(agent_runtime="real")
    container = create_container(settings)
    await container.start()
    app = create_app(settings, container=container)
    transport = httpx.ASGITransport(app=app)

    record: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "agent_runtime": "real"}
    try:
        async with httpx.AsyncClient(transport=transport, base_url=BASE, timeout=120) as client:
            created = await client.post(
                "/api/v1/hazards/runs",
                json={
                    "hazard_types": ["landslide"],
                    "task_type": "full_analysis",
                    "region": "西藏自治区林芝市波密县",
                    "user_request": "分析波密县滑坡的形成条件与危险因素",
                },
            )
            record["create_http_status"] = created.status_code
            body = created.json()
            record["create_response"] = body
            run_id = body["runs"][0]["run_id"]
            record["run_id"] = run_id

            # ---------- 轮询真实状态 ----------
            transitions: list[dict] = []
            last_signature = ""
            deadline = time.monotonic() + 900
            final_status = None
            while time.monotonic() < deadline:
                status = (await client.get(f"/api/v1/hazards/runs/{run_id}")).json()
                signature = json.dumps(
                    [(item["agent"], item.get("status")) for item in status.get("agents", [])],
                    ensure_ascii=False,
                )
                if signature != last_signature:
                    last_signature = signature
                    transitions.append(
                        {
                            "at": status.get("updated_at"),
                            "run_status": status.get("status"),
                            "agents": [(item["agent"], item.get("status")) for item in status.get("agents", [])],
                        }
                    )
                if status.get("status") not in {"pending", "running"}:
                    final_status = status
                    break
                await asyncio.sleep(1.0)

            record["transitions"] = transitions
            record["final_status"] = final_status

            # ---------- 最终报告 ----------
            report_response = await client.get(f"/api/v1/hazards/runs/{run_id}/report")
            record["report_http_status"] = report_response.status_code
            report = report_response.json() if report_response.status_code == 200 else {}
            record["task_status"] = report.get("task_status")
            document = (report.get("final_report") or {}).get("report_document") or {}
            record["report_document_sections"] = [s.get("id") for s in document.get("sections", []) if isinstance(s, dict)]
            record["agent_status"] = report.get("agent_status")
            record["error_message"] = report.get("error_message", "")

            # ---------- 阶段 19 的验收点 ----------
            final_report = report.get("final_report") or {}
            outcome = final_report.get("assessment_outcome") or {}
            research = final_report.get("research_evidence") or {}
            literature = research.get("literature") or {}
            record["checks"] = {
                "undetermined_never_low": {
                    "ok": outcome.get("is_low_risk") is False and outcome.get("outcome") != "no_significant_risk_evidence",
                    "detail": f"outcome={outcome.get('outcome')} label={outcome.get('label')}",
                },
                "literature_traceable": {
                    # 可追溯 = 每条都有来源链接；没有 DOI 的必须被标成"只能当线索"（citable=false），
                    # 且至少有一条能生成正式引文。
                    "ok": bool(literature.get("records"))
                    and all(bool(item.get("source_url")) for item in (literature.get("records") or []))
                    and all(
                        (not item.get("doi")) == bool(item.get("doi_missing")) for item in (literature.get("records") or [])
                    )
                    and all((not item.get("doi_missing")) or item.get("citable") is False for item in (literature.get("records") or []))
                    and any(item.get("citable") for item in (literature.get("records") or [])),
                    "detail": (
                        f"records={len(literature.get('records') or [])} "
                        f"citable={sum(1 for item in (literature.get('records') or []) if item.get('citable'))} "
                        f"sources={literature.get('sources')}"
                    ),
                },
                "location_precision_recorded": {
                    "ok": bool(((final_report.get("report_document") or {}).get("sections") or [{}])[0]) and any(
                        isinstance(section, dict) and section.get("id") == "study_area" and (section.get("location") or {}).get("precision")
                        for section in ((final_report.get("report_document") or {}).get("sections") or [])
                    ),
                    "detail": "研究区段带定位精度",
                },
                "second_opinion_not_in_report": {
                    # 闭环报告里不应出现平台因子腿的第二意见等级（那是另一条链路的东西）
                    "ok": "assess.factor_risk" not in json.dumps(final_report, ensure_ascii=False),
                    "detail": "闭环报告不含平台第二意见",
                },
            }

            # ---------- 导出 ----------
            export_md = await client.get(f"/api/v1/hazards/runs/{run_id}/export?format=markdown")
            record["export"] = {
                "http_status": export_md.status_code,
                "has_sections": all(
                    title in (export_md.json().get("content", "") if export_md.status_code == 200 else "")
                    for title in ("任务概览", "风险研判", "证据与数据来源")
                ),
            }

            # ---------- 人工审核单 ----------
            reviews = await client.get("/api/v1/hazards/reviews")
            items = reviews.json().get("items", []) if reviews.status_code == 200 else []
            record["review"] = {
                "count": len(items),
                "latest_has_evidence": bool(items and (items[0].get("ai_analysis") or {}).get("evidence_sources")),
                "latest_has_open_questions": bool(items and (items[0].get("ai_analysis") or {}).get("open_questions") is not None),
            }

            # ---------- 模拟"页面刷新 / 进程重启"：换一个新的服务实例读同一个库 ----------
            from aegis.services.runs import RunService, RunStore

            reopened = RunService(RunStore())
            record["recovery"] = {
                "status_after_reopen": (reopened.status(run_id) or {}).get("status"),
                "report_available_after_reopen": bool(reopened.report(run_id)),
                "listed_after_reopen": any(item["run_id"] == run_id for item in reopened.list(20)),
            }

            # ---------- 失败时保留已完成交付物（用阶段快照验证，不额外起一次失败任务） ----------
            deliverables = await client.get(f"/api/v1/hazards/runs/{run_id}/deliverables")
            record["deliverables_http_status"] = deliverables.status_code
            partial = deliverables.json().get("partial", {}) if deliverables.status_code == 200 else {}
            record["partial_agents"] = sorted(partial)
    finally:
        await container.shutdown()

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[async-acceptance] run_id={record.get('run_id')} task_status={record.get('task_status')}")
    print(f"[async-acceptance] transitions={len(record.get('transitions', []))} sections={len(record.get('report_document_sections', []))}")
    print(f"[async-acceptance] recovery={record.get('recovery')}")
    print(f"[async-acceptance] partial_agents={record.get('partial_agents')}")
    print(f"[async-acceptance] checks={ {k: v['ok'] for k, v in (record.get('checks') or {}).items()} }")
    print(f"[async-acceptance] export={record.get('export')} review={record.get('review')}")
    print(f"[async-acceptance] written to {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
