"""正式报告导出（阶段 19 / P6）。

【为什么】
  原来只有 JSON（完整）与一段不完整的 Markdown，浏览器打印是临时方案。这里把八段式
  报告文档渲染成**可交付的 Markdown / HTML**，并把"AI 草稿 vs 已审核 vs 已发布"
  的状态如实印在建议段上——未经人工审核的建议永远不会被导出成"正式建议"。

【红线】
  · 只渲染 `report_document` 里的事实，不新增结论、不补等级；
  · 建议段的状态来自审核单（`ai_draft` / `reviewed` / `published`），不得美化；
  · 证据不足处保留原文（"未定级"），不为了文档好看改写。
"""

from __future__ import annotations

import html
from typing import Any

_STATUS_TEXT = {
    "ai_draft": "AI 草稿（未经人工审核，**不是正式建议**）",
    "unavailable": "审核记录不可用（未经核实）",
    "reviewed": "已人工审核（尚未发布）",
    "published": "已发布（正式建议）",
    "pending_more_evidence": "待补充证据",
    "rejected": "已驳回",
}


def _section(document: dict, section_id: str) -> dict:
    for section in document.get("sections") or []:
        if isinstance(section, dict) and section.get("id") == section_id:
            return section
    return {}


def _text(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    return str(value)


def _advice_status(document: dict, review: dict | None) -> str:
    status = str((review or {}).get("status") or "")
    if not status:
        advice = _section(document, "advice")
        status = str(advice.get("review_status") or "ai_draft")
    return _STATUS_TEXT.get(status, status or "AI 草稿（未经人工审核）")


def render_markdown(document: dict, *, review: dict | None = None) -> str:
    """八段式报告 → Markdown（可直接存档/转 PDF）。"""
    lines: list[str] = []
    overview = _section(document, "overview")
    study = _section(document, "study")
    if study:
        lines.append(f"# {_text(study.get('region'))} · {_text(study.get('hazard'))} · 研究报告")
    else:
        lines.append(f"# 研判报告（{_text(overview.get('hazard_type'))}｜{_text(overview.get('region'))}）")
    lines.append("")
    lines.append(f"> {document.get('disclaimer') or '本报告只重排上游交付物中的事实，不新增结论。'}")
    lines.append("")

    for section in document.get("sections") or []:
        if not isinstance(section, dict):
            continue
        sid = section.get("id")
        if study and sid == "export":
            continue
        lines.append(f"## {section.get('title') or sid}")
        lines.append("")
        if sid == "study":
            lines.append(f"{section.get('label')} · {section.get('summary')}")
            lines.append("")
            if section.get("date"):
                lines.append(f"- 目标日期　{section['date']}")
            if section.get("radius_km"):
                lines.append(f"- 研究区中心半径　{section['radius_km']} km")
            for m in section.get("metrics") or []:
                lines.append(f"- {m['label']}　{m['value']} {m['unit']}")
            for note in section.get("findings") or []:
                lines.append(f"- {note}")
            for event in section.get("timeline") or []:
                lines.append(
                    f"- {event.get('time') or '日期未知'} · {event.get('event_id')} · "
                    f"{event.get('longitude')}°, {event.get('latitude')}° · {event.get('source_name') or '历史目录'}"
                )
            rain = section.get("rain") or {}
            for point in rain.get("series", []):
                values = ", ".join(str(v) if v is not None else "缺测" for v in point["values"])
                lines.append(f"- {rain['source']} · {point['name']} · 北京时间 00–24 时逐小时累计（mm）　{values}")
            for z in section.get("zones", []):
                lines.append(
                    f"- {z['area_id']} · {z['area_label']} · 关联事件 {'、'.join(map(str, z.get('historical_event_ids') or [])) or '无'}"
                )
            for item in section.get("inventory", []):
                ids = "、".join(r["id"] for r in item["nearest"])
                lines.append(f"- 辅助清单（不计入事件数）　{item['title']} · {item['count']} 条 · {item['license']} · 最近记录 {ids}")
            for note in section.get("limitations") or []:
                lines.append(f"- 研究限制　{note}")
            if section.get("citation_note"):
                lines.extend(["", "## 文献与方法依据", "", section["citation_note"], ""])
            for cite in section.get("citations") or []:
                doi = f" · DOI {cite['doi']}" if cite.get("doi") else ""
                lines.extend(
                    [
                        f"[{cite['number']}] {cite['topic']}　{cite['application']}",
                        "",
                        f"> {cite['excerpt']}",
                        "",
                        f"- 《{cite['title']}》 · {cite['publication']}{doi}",
                        f"- {cite['locator']} · {cite['section']} · {cite['extraction']}",
                        f"- {cite['file']} · SHA-256 {cite['sha256']}",
                        "",
                    ]
                )
            if section.get("version"):
                lines.extend(["", "## 资料与复核", "", f"- 导入清单 SHA-256 {section['version']}"])
            for ref in section.get("bibliography", []):
                lines.append(f"- 延伸阅读（仅登记，未引用正文）　{ref['file']} · SHA-256 {ref['sha256']}")
            for source in section.get("sources") or []:
                lines.append(f"- {source['file']} · SHA-256 {source['sha256']}")
            for check in section.get("audit") or []:
                lines.append(f"- {check['label']} · {'通过' if check['passed'] else '待核实'}")
        elif sid == "overview":
            lines.append(f"- 研究目标：{_text(section.get('research_goal'))}")
            lines.append(f"- 任务状态：{_text(section.get('task_status'))}；完成时间：{_text(section.get('finished_at'))}")
            lines.append(f"- 需人工复核：{'是' if section.get('human_review_required') else '否'}")
            for point in section.get("key_points") or []:
                lines.append(f"- {point}")
        elif sid == "study_area":
            if study:
                location = section.get("location") or {}
                center = (section.get("map") or {}).get("center") or {}
                lines.append(
                    f"- 研究中心　{center.get('longitude')}°, {center.get('latitude')}° · {location.get('source_name') or '本地点表'}"
                )
                for warning in location.get("warnings") or []:
                    lines.append(f"- {warning}")
                lines.append("")
                continue
            region_filter = section.get("region_filter") or {}
            lines.append(
                f"- 区域口径：{_text(region_filter.get('mode'))}；区内 {_text(region_filter.get('matched'))} 条 / "
                f"文本命中 {_text(region_filter.get('text_matched'))} "
                f"条（区外 {_text(region_filter.get('text_matched_outside_area'))} 条已剔除）"
            )
            location = section.get("location") or {}
            lines.append(
                f"- 定位精度：{_text(location.get('precision'))}（{_text(location.get('note'))}）"
                f"；来源：{_text(location.get('source_name'))}"
            )
            for warning in location.get("warnings") or []:
                lines.append(f"  - ⚠ {warning}")
            map_block = section.get("map") or {}
            lines.append(
                f"- 地图：{'可用' if map_block.get('available') else '不可用'}"
                + (f"（{_text(map_block.get('reason'))}）" if not map_block.get("available") else "")
            )
        elif sid == "hazard_assessment":
            outcome = section.get("assessment_outcome") or {}
            lines.append(f"- **结论状态：{_text(outcome.get('label'))}**（{_text(outcome.get('reason'))}）")
            lines.append(f"- 正式等级：{_text(section.get('formal_level'))}（{_text(section.get('formal_level_note'))}）")
            lines.append(f"- 证据充分度：{_text(section.get('evidence_sufficiency_label'))}；范围：{_text(section.get('scope'))}")
            conditions = section.get("conditions") or []
            if conditions:
                lines.append("")
                lines.append("| 条件 | 角色 | 状态 | 证据 | 判据依据 |")
                lines.append("|---|---|---|---|---|")
                for item in conditions:
                    lines.append(
                        f"| {_text(item.get('label'))} | {_text(item.get('role'))} | {_text(item.get('status'))} | "
                        f"{_text(item.get('evidence'))} | {_text(item.get('criterion_basis'))} |"
                    )
            for item in section.get("uncertainties") or []:
                lines.append(f"- 不确定性：{item}")
            for item in section.get("missing_key_data") or []:
                lines.append(f"- 待补数据：{item}")
        elif sid == "reasoning":
            for step in section.get("steps") or []:
                lines.append(f"1. [{_text(step.get('signal'))}] {_text(step.get('detail'))}")
            lines.append(f"- {_text(section.get('note'))}")
        elif sid == "advice":
            lines.append(f"- **建议状态：{_advice_status(document, review)}**")
            for item in section.get("items") or []:
                factors = "、".join(str(f) for f in (item.get("hazard_factors") or []))
                lines.append(
                    f"- 【{_text(item.get('kind'))}】{_text(item.get('text'))}"
                    f"（{_text(item.get('basis_label'))}" + (f"；对应危险因素：{factors}" if factors else "") + "）"
                )
            for note in section.get("notices") or []:
                lines.append(f"- 提示：{note}")
        elif sid == "evidence":
            local = section.get("local") or {}
            cross = section.get("cross_region") or {}
            lines.append(f"- 本地证据：{'有' if local.get('available') else '无'}（{_text(local.get('note'))}）")
            lines.append(f"- 跨区参考：{'有' if cross.get('available') else '无'}（{_text(cross.get('note'))}）")
            academic = section.get("academic") or {}
            unverified = section.get("unverified") or {}
            lines.append(f"- 学术/标准依据 {_text(academic.get('count'))} 条；未核实 {_text(unverified.get('count'))} 条（只作线索）")
            literature = section.get("literature") or {}
            if literature:
                lines.append(f"- 外部文献：{'有' if literature.get('available') else '无'}（scope={_text(literature.get('scope'))}）")
                for record in (literature.get("records") or [])[:10]:
                    lines.append(
                        f"  - {_text(record.get('title'))}（{_text(record.get('year'))}）"
                        f" DOI: {_text(record.get('doi'))}｜来源：{_text(record.get('source'))}"
                        f"｜摘要：{'有' if record.get('abstract_available') else '无'}"
                        f"｜全文：{'有开放获取链接' if record.get('full_text_available') else '无'}"
                    )
            for gap in section.get("gaps") or []:
                lines.append(f"- 缺口：{gap}")
        elif sid == "agent_records":
            lines.append("| 智能体 | 状态 | 次数 | 摘要 |")
            lines.append("|---|---|---|---|")
            for record in section.get("records") or []:
                lines.append(
                    f"| {_text(record.get('cn_name'))} | {_text(record.get('status'))} | "
                    f"{_text(record.get('attempts'))} | {_text(record.get('summary'))} |"
                )
        elif sid == "export":
            for item in section.get("formats") or []:
                lines.append(f"- {_text(item.get('label'))}")
        lines.append("")

    for limit in document.get("capability_limits") or []:
        lines.append(f"> 能力限制：{limit}")
    return "\n".join(lines).strip() + "\n"


def render_html(document: dict, *, review: dict | None = None) -> str:
    """八段式报告 → 打印友好的 HTML（可直接另存为 PDF）。"""
    markdown = render_markdown(document, review=review)
    body = []
    for block in markdown.split("\n\n"):
        stripped = block.strip()
        if not stripped:
            continue
        if stripped.startswith("# "):
            body.append(f"<h1>{html.escape(stripped[2:])}</h1>")
        elif stripped.startswith("## "):
            body.append(f"<h2>{html.escape(stripped[3:])}</h2>")
        elif stripped.startswith(">"):
            body.append(f"<blockquote>{html.escape(stripped.lstrip('> '))}</blockquote>")
        elif stripped.startswith("|"):
            rows = [line for line in stripped.split("\n") if line.startswith("|")]
            table = ["<table>"]
            for index, row in enumerate(rows):
                cells = [cell.strip() for cell in row.strip("|").split("|")]
                if all(set(cell) <= {"-", ":"} for cell in cells):
                    continue
                tag = "th" if index == 0 else "td"
                table.append("<tr>" + "".join(f"<{tag}>{html.escape(cell)}</{tag}>" for cell in cells) + "</tr>")
            table.append("</table>")
            body.append("".join(table))
        else:
            items = list(stripped.split("\n"))
            if all(line.startswith(("- ", "1. ", "  - ")) for line in items):
                body.append("<ul>" + "".join(f"<li>{html.escape(line.lstrip().split(' ', 1)[1])}</li>" for line in items) + "</ul>")
            else:
                body.append(f"<p>{html.escape(stripped)}</p>")
    title = "研究报告" if _section(document, "study") else "研判报告"
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>{title}</title>"
        "<style>body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;max-width:960px;margin:24px auto;"
        "line-height:1.6;color:#111;overflow-wrap:anywhere}table{border-collapse:collapse;width:100%;font-size:13px}"
        "th,td{border:1px solid #999;padding:6px 8px;text-align:left;vertical-align:top}"
        "blockquote{border-left:3px solid #999;padding-left:10px;color:#333}"
        "@media print{body{margin:0}}</style></head><body>" + "".join(body) + "</body></html>"
    )


__all__ = ["render_html", "render_markdown"]
