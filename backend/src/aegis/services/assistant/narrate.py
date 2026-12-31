"""事实叙述：认知镜像的确定性部分。

这里是"无 LLM 也能出完整答复"的一半：所有句子都由动作返回的事实拼成，措辞层（`polish`）
只能改写这些句子，不能新增数字。把叙述与动作放在同一个包里，是为了让"一个动作该怎么说"
和"它做了什么"改在一起——分开放迟早会出现动作加了字段、叙述还在读旧键。
"""

from __future__ import annotations

import re
from datetime import timedelta, timezone
from typing import Any

from aegis.domain.enums import HAZARD_CN, HazardType, RiskLevel
from aegis.domain.messages import parse_iso

_BEIJING = timezone(timedelta(hours=8))
_STAGE_CN = {"perceive": "感知", "assess": "研判", "plan": "计划", "execute": "执行", "feedback": "反馈"}
_MODE_CN = {"local": "平台", "agent": "智能体", "hybrid": "混合", "skipped": "跳过"}
_NUMBER = r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_RULE_REF = re.compile(
    rf"(?P<station>[\w.-]{{1,80}}):(?P<metric>[a-z][a-z0-9_]{{0,63}})="
    rf"(?P<value>{_NUMBER})(?P<op>>=|<=|==|!=|>|<)(?P<threshold>{_NUMBER})"
)
_METRICS = {
    "rain_10min": "10 分钟降雨",
    "rain_cumulative_24h": "24 小时降雨",
    "precip_mm_h": "小时降水",
    "debris_level": "沟道泥位",
    "displacement_mm": "位移",
    "lake_level_m": "湖面水位",
    "dam_seepage_turbidity_ntu": "坝体渗流浊度",
    "new_snow_cm": "新增积雪",
    "wind_speed_ms": "风速",
    "air_temperature_c": "气温",
    "snow_water_equivalent_mm": "积雪水当量",
    "crack_aperture_mm": "裂缝开度",
    "freeze_thaw_cycles": "冻融次数",
}
_ROLE_CN = {
    "agent": "智能体",
    "human_commander": "指挥员",
    "monitor_officer": "监测员",
    "field_inspector": "现场巡查员",
    "broadcaster": "信息发布员",
    "platform": "平台",
}


def _time_label(value: str) -> str:
    try:
        dt = parse_iso(value)
    except ValueError:
        return value
    return dt.astimezone(_BEIJING).strftime("%Y-%m-%d %H:%M:%S 北京时间") if dt.tzinfo else value


def _rule_comparisons(risk: dict[str, Any]) -> list[dict[str, str]]:
    """只识别触发引擎写入的结构化引用。聚合可能是变化率，不能套用原始传感器单位。"""
    comparisons: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref in risk.get("evidence_refs") or []:
        if not isinstance(ref, str) or len(ref) > 192 or ref in seen:
            continue
        match = _RULE_REF.fullmatch(ref)
        if match and match["metric"] in _METRICS:
            seen.add(ref)
            comparisons.append({**match.groupdict(), "label": _METRICS[match["metric"]]})
    return comparisons


def evidence_brief(scope: str, chain: dict[str, Any] | None, warning: dict[str, Any] | None = None) -> dict[str, Any]:
    """保留完整事实原文，另外给人看的摘要只从可追溯的台账字段取值。"""
    if not chain:
        return {}
    risk = chain.get("risk") or {}
    comparisons = _rule_comparisons(risk)
    reviews = [note for note in chain.get("degradations") or [] if isinstance(note, str) and note.startswith("因子引擎与主研判分歧")]
    if risk.get("human_review_suggested") and not reviews:
        reviews.append("研判记录建议人工核签。")
    if not reviews and not comparisons and not any(step.get("latency_ms") is not None for step in chain.get("stages") or []):
        return {}
    source = warning or risk
    code = str(source.get("hazard_type") or "unknown")
    level = source.get("risk_level")
    title = [scope, HAZARD_CN.get(code, code)]
    if level in (1, 2, 3, 4, 5):
        title.append(RiskLevel(level).cn)
    regions = source.get("region_codes") or [risk.get("region_code")]
    title.extend(str(region) for region in regions if region)
    if warning:
        title.append(
            "已撤销"
            if warning.get("revoked_at")
            else ("已登记" if scope == "演练记录" else "已发布")
            if warning.get("released_at")
            else "未发布"
        )
    elif chain.get("ok") is False:
        title.append("处置链运行失败")
    lines = [" · ".join(title)]
    if warning and (stamp := warning.get("revoked_at") or warning.get("released_at") or warning.get("generated_at")):
        lines.append(_time_label(str(stamp)))
    elif chain.get("finished_at"):
        lines.append(_time_label(str(chain["finished_at"])))
    reason = str(risk.get("rationale") or "").strip()
    if comparisons:
        lines.append(f"研判引用了 {len(comparisons)} 项规则比较结果。")
    elif reason:
        excerpt = reason.split("。", 1)[0].split("；", 1)[0]
        lines.append("定级依据 · " + (excerpt[:160] + "…" if len(excerpt) > 160 else excerpt))
    elif chain.get("acted") is False and chain.get("ok"):
        lines.append("本次未生成风险结论。")
    else:
        lines.append("该记录没有提供定级依据。")
    flags = [f"{len(chain[key])} 项{label}" for key, label in (("errors", "异常"), ("degradations", "降级")) if chain.get(key)]
    if flags:
        detail = "、".join(flags) + "，详见记录。"
        if comparisons:
            lines[-1] += detail
        else:
            lines.append(detail)
    stages = [
        {
            "name": _STAGE_CN.get(item["name"], item["name"]),
            "mode": _MODE_CN.get(item.get("mode"), item.get("mode")),
            "ok": item.get("ok"),
            "latency_ms": item.get("latency_ms"),
            "note": item.get("note"),
            "agent": item["model_info"].get("agent") if isinstance(item.get("model_info"), dict) else None,
        }
        for item in chain.get("stages") or []
        if item.get("name")
    ]
    receipts = [{"channel": item.get("channel"), "status": item.get("status")} for item in (warning or {}).get("deliveries") or []]
    return {
        "brief": "\n".join(lines),
        "evidence": {"stages": stages, "receipts": receipts, "comparisons": comparisons, "reviews": reviews},
    }


def narrate_warning(record: dict[str, Any], chain: dict[str, Any] | None = None, *, drill: bool = False) -> str:
    code = str(record.get("hazard_type") or "unknown")
    hazard = HAZARD_CN.get(code, code)
    level = record.get("risk_level")
    grade = f"{RiskLevel(level).cn}（{level} 级）" if level in (1, 2, 3, 4, 5) else "等级未提供"
    lines = [
        f"{hazard} · {grade} · 区划 {'、'.join(record.get('region_codes') or []) or '未提供'}",
        f"预警 {record.get('warning_id', '')}",
    ]
    for key, label in (("generated_at", "生成"), ("released_at", "演练登记" if drill else "发布"), ("revoked_at", "已撤销")):
        if value := record.get(key):
            lines.append(f"{label} · {_time_label(str(value))}")
    if not record.get("released_at") and not record.get("revoked_at"):
        lines.append("尚未发布")
    deliveries = record.get("deliveries") or []
    if deliveries:
        rendered = "；".join(
            f"{item.get('channel')}={item.get('status')}" + (f"({item.get('provider_msg_id')})" if item.get("provider_msg_id") else "")
            for item in deliveries
            if isinstance(item, dict)
        )
        if rendered:
            lines.append("通道回执 · " + rendered)
    if record.get("translation_pending"):
        lines.append("藏文译文待生成，正文以中文为准。")
    if chain:
        lines.append(narrate_chain(chain))
    return "\n".join(lines)


def narrate_chain(chain: dict[str, Any]) -> str:
    lines = [f"链路 {chain['trace_id']}"] if chain.get("trace_id") else []
    if chain.get("acted") is False and chain.get("ok") is True:
        lines.append("本次没有生成风险结论。")
    for item in chain.get("stages") or []:
        name, mode = item.get("name", ""), item.get("mode", "")
        fields = [_STAGE_CN.get(name, name), _MODE_CN.get(mode, mode)]
        if item.get("ok") is False:
            fields.append("失败")
        if (elapsed := item.get("latency_ms")) is not None:
            fields.append(f"{elapsed} ms")
        if item.get("note"):
            fields.append(str(item["note"]))
        lines.append(" · ".join(field for field in fields if field))
    risk = chain.get("risk") or {}
    if risk:
        if rationale := risk.get("rationale"):
            source = f"（{risk['assessed_by']}）" if risk.get("assessed_by") else ""
            lines.append(f"定级依据 · {rationale}{source}")
        if risk.get("human_review_suggested"):
            lines.append("建议人工核签。")
        references = [ref for ref in risk.get("evidence_refs") or [] if isinstance(ref, str) and ref.strip()]
        if references:
            lines.append("证据引用\n" + "\n".join(dict.fromkeys(references)))
    if chain.get("degradations"):
        lines.append("降级记录 · " + "、".join(str(item) for item in chain["degradations"]))
    if chain.get("errors"):
        lines.append("异常 · " + "、".join(str(item) for item in chain["errors"]))
    if chain.get("reference_cases"):
        lines.append("参考案例 · " + "、".join(str(item) for item in chain["reference_cases"]))
    return "\n".join(lines)


def narrate_plan(hazard: HazardType | None, steps: list[dict[str, Any]], cases: list[dict[str, Any]]) -> str:
    title = f"{hazard.cn}处置要点" if hazard and hazard != HazardType.UNKNOWN else "通用处置要点（灾种未定）"
    lines = [title] + [
        f"{index + 1}. {step['objective']}（{_ROLE_CN.get(step['owner_role'], step['owner_role'])}，时限 {step['sla_seconds']} 秒）"
        for index, step in enumerate(steps)
    ]
    if cases:
        lines.append("参考案例")
        lines.extend(_case_line(case) for case in cases[:3])
    else:
        lines.append("参考案例无命中，以上步骤来自平台预案。")
    return "\n".join(lines)


def _case_line(case: dict[str, Any]) -> str:
    label = case.get("title") or case.get("case_id") or case.get("source") or "案例"
    summary = str(case.get("summary") or case.get("text") or "")[:160]
    return f"- {label} · {summary}" if summary else f"- {label}"


def narrate_result(action: str, result: dict[str, Any]) -> str:
    if "error" in result:
        return str(result["error"])
    if result.get("found") is False:
        # 「没找到」必须说出口。`_brief` 会滤掉假值字段，于是 explain 落空时那句话只剩
        # `warning_id=wrn_…`——读起来像查到了，而 `found: False` 这个事实被丢了（真机量过）。
        ident = str(result.get("warning_id") or result.get("trace_id") or "").strip()
        note = str(result.get("note") or "").strip()
        reason = note or "请核对编号后重试。"
        return f"没找到 {ident}。{reason}" if ident else f"没找到这条记录。{reason}"
    if action == "metric.report":
        metrics = result.get("metrics") or {}
        lines = []
        for name, stats in metrics.items():
            if name == "collaboration" or not isinstance(stats, dict) or "count" not in stats:
                continue
            if not stats["count"]:
                lines.append(f"{name} 暂无样本")
                continue
            unit = stats.get("unit") or ""
            times = [str(stats[key]) + unit if stats.get(key) is not None else "缺测" for key in ("p50", "p95")]
            breaches = stats.get("breaches")
            lines.append(f"{name} n={stats['count']} p50={times[0]} p95={times[1]} 违约={breaches if breaches is not None else '未统计'}")
        return "\n".join(lines) or "尚无时延样本"
    if action == "agent.list":
        agents = result.get("agents") or {}
        items = agents.get("items") or []
        return f"在线智能体 {agents.get('online', len(items))} 个：" + "、".join(
            str(item.get("agent_id", item)) for item in items[:10] if isinstance(item, dict)
        )
    if action in {"warning.list", "chain.list", "station.list", "task.list"}:
        items = result.get("items") or []
        if not items:
            return "没有查到记录（读视图为空）"
        return f"共 {result.get('count', len(items))} 条，前 {len(items)} 条：" + "\n" + "\n".join(_brief(item) for item in items)
    if action == "task.get":
        if result.get("scope") == "replay" and result.get("published") is False and result.get("facts"):
            return str(result["facts"])
        task = result.get("task")
        return "未找到该任务单元" if task is None else _brief(task)
    if action == "drill.start":
        return "演练已完成：" + _brief(result.get("drill") or {})
    if action == "report.submit":
        return "上报已受理：" + _brief(result.get("report") or {})
    if action in {"task.claim", "task.ack", "task.assign", "task.transfer", "task.close"}:
        task = result.get("task") or {}
        return (
            f"任务 {task.get('task_id', '')}：状态 {task.get('status', '')}，"
            f"责任人 {task.get('assignee') or '未指派'}，版本 {task.get('version', '')}"
        )
    if action in {"warning.publish", "warning.revoke", "warning.change_level", "warning.resend", "warning.silence"}:
        warning = result.get("warning") or {}
        head = f"预警 {warning.get('warning_id', '')} 当前状态 {warning.get('status', '')}，等级 {warning.get('risk_level', '')} 级"
        extras: list[str] = []
        if result.get("before_level") is not None:
            extras.append(f"等级 {result['before_level']} → {result['after_level']}")
        if result.get("minutes"):
            extras.append(f"提醒静默 {result['minutes']} 分钟")
        return head + ("；" + "；".join(extras) if extras else "")
    if action in {"notify.lead", "notify.group"}:
        if action == "notify.group":
            return f"已通知 {result.get('count', 0)} 个席位"
        item = result.get("notification") or {}
        return f"已通知 {item.get('recipient', '')}：{item.get('message', '')}"
    if action == "action.status":
        return _brief(result.get("action") or {})
    if action in {"workflow.start", "workflow.decide", "workflow.abort"}:
        instance = result.get("instance") or {}
        head = f"工作流实例 {instance.get('instance_id', '')}：状态 {instance.get('status', '')}"
        if result.get("node_id"):
            head += f"，节点 {result['node_id']} 决策 {result.get('choice', '')}"
        if result.get("reason"):
            head += f"，原因 {result['reason']}"
        return head
    if action in {"rule.confirm_suggestion", "rule.reject_suggestion", "rule.update"}:
        suggestion = result.get("suggestion") or {}
        head = f"阈值建议 {suggestion.get('suggestion_id', '')}：状态 {suggestion.get('status', '')}"
        if result.get("new_version") is not None:
            head += f"，规则新版本 v{result['new_version']}"
        if result.get("engine_loaded") is not None:
            head += f"，引擎已装载={result['engine_loaded']}"
        return head
    if action == "device.control":
        return f"设备 {result.get('device', '')} 已下发「{result.get('action', '')}」：{_brief(result.get('response') or {})}"
    return _brief(result)


def _brief(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item)[:200]
    keys = (
        "warning_id",
        "event_id",
        "trace_id",
        "task_unit_id",
        "station_id",
        "agent_id",
        "hazard_type",
        "risk_level",
        "region_code",
        "title_zh",
        "objective",
        "status",
        "ok",
    )
    return "；".join(f"{key}={item[key]}" for key in keys if item.get(key) not in (None, "", [], {}))[:400]


def trim_metrics(report: dict[str, Any]) -> dict[str, Any]:
    """指标答复只给分位数与违约数，不给 store 快照：状态面里的东西不必全塞进对话框。"""
    metrics = report.get("metrics") if isinstance(report, dict) else None
    trimmed: dict[str, Any] = {}
    for name, stats in (metrics or {}).items():
        if isinstance(stats, dict):
            trimmed[name] = {key: stats[key] for key in ("count", "unit", "p50", "p95", "p99", "max", "breaches") if key in stats}
    trimmed["collaboration"] = report.get("collaboration") if isinstance(report, dict) else None
    return trimmed
