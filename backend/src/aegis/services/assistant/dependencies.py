"""Resolve bounded, read-only follow-ups from a single completed step in this turn."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from aegis.services.assistant.actions.query import _verified_batches
from aegis.services.assistant.actions.research_filters import region_names
from aegis.services.interpret.text_guard import number_tokens


@dataclass(frozen=True, slots=True)
class Dependency:
    kind: Literal["compare", "trace", "task", "receipts"]
    position: int = 0
    operation: str | None = None


# Only split explicit continuations. Never strip arbitrary trailing text from a command.
_CONTINUATION = re.compile(
    r"(?:[，,；;。？?\n]\s*(?:并且|并|再|然后|接着|最后)?|然后|接着|再)"
    r"(?=\s*(?:再)?(?:选择|选取|选出|对比|比较|核对|追溯|打开|查看|查询|查找|定位|追踪|解释)(?:其中|这两|它们|上述|前两|最近|最新|对应|关联|相关|第|其|这条|该|处理|本次|原始|清洗|导入|回放|数据处理|差异|变化|有变化|存在差异|发生变化|输入差异|结果差异|使用的|引用的|这批|所用))"
)
_PAIR = re.compile(
    r"(?:选择|选出|选取|对比|比较|核对)(?:其中|上述|它们|这两项中)?(?:最近|最新|前|这)?(?:两|2)(?:项|个|次|份|条)"
    r"(?:已完成|完成|成功|的|同类|同类型|同一类型|同灾种|研究|科研|任务|报告|数据集|使用|所用|输入|文献|引用|对比|比较|和|与|及|结果|差异|变化|资料|依据|情况)*"
)
_BATCH = re.compile(
    r"(?:查看|查询|打开|定位|核对|追溯|查找|解释)(?:这两次|它们|这条|该|其|上述|本次|这批|关联|相关|对应|的|所用|使用的|存在差异|发生变化|有变化|变化|差异|输入|原始|数据)*"
    r"(?P<operation>清洗|导入|回放)?(?:处理)?(?:记录|回执|批次|来源|依据|溯源|处理步骤)"
)
_TASK = re.compile(
    r"(?:查看|查询|打开|核对|追踪|解释)(?:其|这条|该|关联|对应|的)*第([0-9一二三四五六七八九十两]+)(?:项|条|个)(?:推演|关联|处置)?任务(?:单元|详情)?"
)
_TRACE = re.compile(r"(?:查看|查询|打开|追溯|追踪|解释|核对)(?:这条|该|其|对应|关联|的|预警|事件)*(?:处置链路|处置链|链路)")


def split_continuations(text: str) -> list[str]:
    parts: list[str] = []
    for part in _CONTINUATION.split(text):
        part = part.strip().removeprefix("再").rstrip("。？?")
        if not part:
            continue
        if (
            parts
            and _PAIR.fullmatch(parts[-1])
            and re.fullmatch(r"(?:比较|对比|解释|核对)(?:使用的|所用|引用的|数据集|和|与|文献|输入|结果|差异|变化|资料)+", part)
        ):
            parts[-1] += part.replace("解释", "比较")
        else:
            parts.append(part)
    return parts


def continuation(part: str) -> Dependency | None:
    text = re.sub(r"\s+", "", part).rstrip("。？?")
    if _PAIR.fullmatch(text):
        return Dependency("compare")
    if match := _TASK.fullmatch(text):
        number = match[1]
        position = next(iter(number_tokens(number)), 0) if len(number) < 5 else 0
        return Dependency("task", int(position))
    if _TRACE.fullmatch(text):
        return Dependency("trace")
    if match := _BATCH.fullmatch(text):
        return Dependency("receipts", operation={"清洗": "clean", "导入": "import", "回放": "replay"}.get(match["operation"]))
    return None


def select_pair(rows: list[dict]) -> list[str]:
    """Never substitute an older pair for a failed lookup or choose between competing scopes."""
    candidates = [row for row in rows if row.get("status") == "completed" and row.get("study_kind") not in (None, "live")]
    if len(candidates) < 2:
        return []
    head = candidates[0]
    region = head.get("region")
    if not region or not head.get("hazard_type"):
        return []
    names = region_names(region)
    if any(
        row.get("region") not in names or row.get("hazard_type") != head["hazard_type"] or row.get("study_kind") != head["study_kind"]
        for row in candidates
    ):
        return []
    ids = [row["run_id"] for row in candidates[:2] if isinstance(row.get("run_id"), str)]
    return ids if len(ids) == 2 and all(re.fullmatch(r"run_[a-f0-9]{16}", rid) for rid in ids) and ids[0] != ids[1] else []


def resolve(ref: Dependency, parent: dict) -> tuple[str, dict]:
    if ref.kind == "compare" and parent["action"] == "research.query" and not parent.get("comparison"):
        ids = select_pair(parent.get("research_runs") or [])
        if ids:
            return "research.query", {"compare": True, "limit": 2, "status": "completed", "run_id": ids[0], "other_run_id": ids[1]}
        rows = parent.get("research_runs") or []
        if sum(row.get("status") == "completed" for row in rows) < 2 and any(row.get("status") == "partial" for row in rows):
            notes = dict.fromkeys(row["partial_summary"] for row in rows if row.get("partial_summary"))
            raise ValueError("已完成的同类研究不足两项，部分完成的任务不参与对比。" + " ".join(notes)[:240])
        raise ValueError("上一步没有两项范围明确、同类且已完成的研究。请限定地区、灾种和研究类型或指定两个编号。")
    if parent["action"] in ("warning.explain", "chain.explain", "task.get") and parent.get("found") is not False:
        if ref.kind == "trace":
            trace = parent.get("trace_id")
            if re.fullmatch(r"trc_[a-f0-9]{16}", trace or ""):
                return "chain.explain", {"trace_id": trace}
        if ref.kind == "task":
            ids = parent.get("task_unit_ids") or []
            if 0 < ref.position <= len(ids) and re.fullmatch("stu_[a-f0-9]{16}", ids[ref.position - 1] or ""):
                return "task.get", {"task_unit_id": ids[ref.position - 1]}
            raise ValueError("上一步没有该序号的关联任务，请核对序号。")
    raise ValueError("上一步没有可唯一关联的记录，请先核对查询对象。")


def linked(ref: Dependency, parent: dict, result: dict) -> bool:
    if ref.kind == "compare":
        ids = select_pair(parent.get("research_runs") or [])
        return bool(ids) and [r["run_id"] for r in (result.get("comparison") or {}).get("runs", [])] == ids
    if ref.kind == "task":
        row = result.get("task") or {}
        if row.get("task_unit_id") != parent["task_unit_ids"][ref.position - 1]:
            return False
        if row.get("event_id") != parent.get("event_id") or not row.get("event_id"):
            return False
    if ref.kind == "trace" and result.get("trace_id") != parent.get("trace_id"):
        return False
    return all(not parent.get(k) or not result.get(k) or result[k] == parent[k] for k in ("event_id", "trace_id", "warning_id"))


def inspect_receipts(parent: dict, operation: str | None) -> tuple[list[dict], str]:
    """Project only frozen references already delivered to the current scope."""
    if parent["action"] == "research.query":
        diff = parent.get("comparison") or {}
        if operation or diff.get("state") != "verified" or len(diff.get("runs", [])) != 2:
            raise ValueError("需要先完成同类研究的输入对比，才能定位差异回执。")
        if diff.get("change_count") == 0:
            return [], "两次研究的已核验输入一致，没有差异批次。"
        if len(diff["changes"]) != diff["change_count"]:
            raise ValueError("差异超出可核对的范围，请逐项查看原任务回执。")
        records = []
        for change in diff["changes"]:
            for side, (run, positions) in enumerate(zip(diff["runs"], change["positions"], strict=True), 1):
                for entry in positions:
                    records.append(
                        {
                            "side": side,
                            "run_id": run["run_id"],
                            "version": run["version"],
                            "batch_id": run["batches"][0],
                            "input_index": entry["index"],
                            "fingerprint": entry["fingerprint"],
                            "file": change["file"],
                            "dataset_id": change["dataset_id"],
                            "step": change["step"],
                            "change": change["change"],
                        }
                    )
        if not records:
            raise ValueError("差异记录无法定位到原输入。")
        return records, f"已定位 {len(records)} 份差异输入回执，可打开原始处理步骤。"
    report = parent.get("lineage") or {}
    links = report.get("links") or []
    if parent["action"] not in ("warning.explain", "chain.explain", "task.get") or len(links) != 1 or not _verified_batches(report):
        raise ValueError("没有完整且可核实的处理批次，不补用当前版本。")
    link = links[0]
    task = parent.get("task") or {}
    if (
        not link.get("trace_id")
        or link.get("source_scope") not in {"field", "drill", "replay"}
        or report.get("truncated")
        or any(parent.get(k) and parent[k] != link.get(k) for k in ("trace_id", "warning_id", "event_id"))
        or (task and (task["task_unit_id"] not in link["task_unit_ids"] or task.get("event_id") != link.get("event_id")))
        or any(row.get("trace_id") != link["trace_id"] for row in report["items"])
    ):
        raise ValueError("批次与当前处置链路不一致，请复核。")
    refs = {
        (row["dataset_id"], row["version"], bid) for row in report["items"] for bid in [row["batch_id"], *(row.get("batch_refs") or [])]
    }
    batches = []
    for batch in report["batches"]:
        if operation and batch["operation"] != operation:
            continue
        if (batch["dataset_id"], batch["version"], batch["batch_id"]) not in refs or not batch.get("steps"):
            raise ValueError("原始批次缺少关联或步骤记录。")
        batches.append({key: batch[key] for key in ("dataset_id", "version", "batch_id", "operation", "steps")})
    if not batches:
        raise ValueError("本条链路未登记该类型的处理批次。")
    return batches, f"已核实 {len(batches)} 个关联批次，含 {sum(len(b['steps']) for b in batches)} 个处理步骤。"
