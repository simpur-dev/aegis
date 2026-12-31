"""Only portable read filters cross a work-scope boundary. No session, IDs or write verbs."""

from __future__ import annotations

import re
from typing import Any

from aegis.services.assistant.actions.research_filters import project_query_draft
from aegis.services.assistant.intent import Intent, IntentClassifier


def duty_read(action: str | None, args: dict[str, Any]) -> str | None:
    if not args:
        return {"agent.list": "查询在线智能体", "metric.report": "查询指标量测"}.get(action or "")
    if args.keys() - {"region_code", "limit"}:
        return None
    region = args.get("region_code", "")
    if region and not re.fullmatch(r"[0-9]{6}", region):
        return None
    area = region + " 的" if region else ""
    if action == "history.query" and region and "limit" not in args:
        return f"查询 {area}历史灾害画像"
    label = {"warning.list": "预警", "chain.list": "处置链路", "station.list": "站点台账", "warning.pending": "待确认告警"}.get(
        action or ""
    )
    count = args.get("limit")
    if not label or type(count) is not int or not 1 <= count <= 50:
        return None
    return f"查询{area}最近 {count} 条{label}"


def portable_read(steps: list[tuple[str, Intent]], index: int) -> tuple[str, int] | None:
    """Rebuild a standalone query, carrying only adjacent, supported dependencies."""
    intent = steps[index][1]
    if intent.dependency or intent.warning_position is not None:
        return None
    research = intent.action == "research.query"
    text = project_query_draft(intent.args) if research else duty_read(intent.action, intent.args)
    if not text:
        return None
    count = 1
    comparison = bool(intent.args.get("compare"))
    for _, child in steps[index + 1 :]:
        dep = child.dependency
        if not dep and child.warning_position is None:
            break
        if not research or not dep or dep.operation or dep.position:
            return None
        if dep.kind == "compare" and not comparison:
            text += "，对比这两次研究的输入和结果"
            comparison = True
        elif dep.kind == "receipts" and comparison:
            text += "，再查看差异回执"
        else:
            return None
        count += 1
    return text, count


def read_plan(classifier: IntentClassifier, question: str, research: bool) -> list[tuple[str, Intent]]:
    """Re-parse without history, carry-over, LLM or write fallback, in the destination scope."""
    steps = classifier.read_steps(question) or [(question, classifier.classify(question))]
    if (steps[0][1].action == "research.query") != research or portable_read(steps, 0) != (question, len(steps)):
        return []
    return steps
