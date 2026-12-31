"""One-turn, project-bound research verification. No model, scheduling or write actions."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from aegis.services.assistant.actions.research_filters import (
    ResearchQueryParams,
    project_query_draft,
    query_args,
    region_names,
)
from aegis.services.assistant.dependencies import inspect_receipts

_LOG = logging.getLogger(__name__)
_ASK = re.compile(r"(?:科研查证[：:\s]*|(?:为什么|为何)(?:会)?有差异|差异(?:的)?原因|为什么(?:结果)?不同)")
_TAIL = re.compile(
    r"[，,。？?\s]*(?:如果)?(?:现有|已有)(?:资料|证据)(?:足够|够用|充分)(?:就)?(?:直接)?(?:给我)?(?:列出|提供)?出处"
    r"(?:[，,。？?\s]*(?:确有缺口|确实需要)(?:的话)?再(?:告诉我是否需要)?补做(?:研究)?)?[。？?\s]*$"
)
_NEED_SCOPE = "请指定一个县、一个灾种和最近两次离线研究，或提供两个不同的研究编号。"
_QUERY = "research.query"


@dataclass(frozen=True)
class Goal:
    filters: dict[str, Any]
    clarify: str = ""
    supplement: bool = False

    def handoff(self) -> str | None:
        if self.clarify or not (question := project_query_draft(self.filters)):
            return None
        return "科研查证 " + question.removeprefix("对比")


def parse_goal(text: str, region_code: str | None = None) -> Goal | None:
    """Keep ordinary S3 comparisons and parallel requests on their original paths."""
    if not _ASK.search(text) or not re.search(r"科研|研究", text):
        return None
    scope = _ASK.sub("", _TAIL.sub("", text))
    if re.search(r"预警|处置链|工单|遥测|并查询|同时查询|再查询|数据处理", scope):
        return None
    try:
        args, error = query_args("对比" + scope, region_code)
        if error:
            return Goal({}, error)
        query = ResearchQueryParams.model_validate(args)
    except (ValueError, OverflowError):
        return Goal({}, _NEED_SCOPE)
    if query.study_kind == "live":
        return Goal({}, "只查证离线科研结果，请指定历史或地形研究。")
    if not query.run_id and not (query.region and query.hazard_type):
        return Goal({}, _NEED_SCOPE)
    if query.region and len(region_names(query.region)) == 1:
        return Goal({}, "无法唯一确认研究区划，请填写县名或两个完整研究编号。")
    return Goal(args, supplement="补做" in text)


@dataclass(frozen=True)
class Decision:
    reason: str
    candidates: tuple[str, ...]
    state: str = "reading"
    text: str = ""
    receipts: tuple[dict, ...] = ()

    @property
    def choice(self) -> str:
        # The server prioritizes the first applicable check. No client-supplied aliases.
        return self.candidates[0]

    def public(self) -> dict:
        return {"reason": self.reason, "choice": self.choice, "state": self.state}


def stop(reason: str, text: str, state: str = "partial") -> Decision:
    return Decision(reason, ("stop",), state, text)


def candidates(diff: dict) -> tuple[str, ...]:
    """Order eligible local projections. Never infer unchanged inputs from a truncated display."""
    if diff.get("state") != "verified" or len(diff.get("runs", [])) != 2:
        return ("stop",)
    a, b = diff["runs"]
    changes = diff["changes"]
    if len(changes) != diff["change_count"] or len(diff["metrics"]) != diff["metric_count"]:
        return ("stop",)
    options = []
    if any(a[key] != b[key] for key in ("version", "manifest", "batches")) or any(c["fields"] != ["citation"] for c in changes):
        options.append("inputs")
    if any("citation" in c["fields"] for c in changes):
        options.append("citations")
    if any(s["changed"] for s in diff["stages"]) or any(m["changed"] for m in diff["metrics"]) or a.get("outcome") != b.get("outcome"):
        options.append("stages")
    return tuple(options) or ("conclude",)


def record(decision: Decision, *, mode: str, turn: str, step: int, attempts: int, started: float) -> None:
    _LOG.info(
        "assistant.verify mode=%s turn=%s step=%d candidates=%s choice=%s reason=%s state=%s attempts=%d elapsed_ms=%d model_calls=0",
        mode,
        turn,
        step,
        ",".join(decision.candidates),
        decision.choice,
        decision.reason,
        decision.state,
        attempts,
        (time.monotonic() - started) * 1000,
    )


def observe(diff: dict, turn: str, started: float) -> None:
    """No extra reads, response changes or raw study data in shadow telemetry."""
    try:
        options = candidates(diff)
    except (KeyError, IndexError, TypeError, AttributeError):
        options = ("stop",)
    record(Decision("fixed_result", options, "observed"), mode="shadow", turn=turn, step=1, attempts=1, started=started)


def _evidence(data: dict) -> Decision:
    diff = data["comparison"]
    options = candidates(diff)
    if options == ("stop",):
        return stop("evidence_gap", diff["summary"] if diff.get("state") == "incomplete" else "差异清单不完整，请核对原报告。")
    runs = diff["runs"]
    notes = []
    receipts = []
    incomplete = not diff["metrics"] or not all(row.get("outcome") for row in runs)
    if "inputs" in options:
        versions = [row["version"] for row in runs]
        if versions[0] != versions[1]:
            notes.append(f"登记版本分别为 {versions[0][:10]} 和 {versions[1][:10]}。")
        for side, row in enumerate(runs, 1):
            if not row["sources"] or len(row["batches"]) != 1:
                raise ValueError
            for item in row["sources"]:
                receipts.append(
                    {
                        **item,
                        "side": side,
                        "run_id": row["run_id"],
                        "version": row["version"],
                        "batch_id": row["batches"][0],
                        "change": "核对历史输入",
                    }
                )
        files = [{(s["dataset_id"], s["file"], s["sha256"]) for s in row["sources"]} for row in runs]
        notes.append("两次实际使用的原件清单和摘要一致。" if files[0] == files[1] else "实际使用的原件清单或摘要有变化。")
        if not all(all(row["quality"].get(k) is not None for k in ("total_input", "total_output", "duplicates_removed")) for row in runs):
            incomplete = True
            notes.append("部分清洗统计未登记。")
    if "citations" in options:
        if not receipts:
            receipts, _ = inspect_receipts(data, None)
        for change in diff["changes"]:
            if "citation" not in change["fields"]:
                continue
            pages = []
            for row, group, positions in zip(runs, change["citations"], change["positions"], strict=True):
                if not group or len(group) != len(positions):
                    raise ValueError
                for citation, ref in zip(group, positions, strict=True):
                    source = row["sources"][ref["index"]]
                    if (
                        ref["index"] < 0
                        or ref["fingerprint"] != source["fingerprint"]
                        or source["fingerprint"] != citation["excerpt_sha256"]
                        or source["file"] != change["file"]
                        or source["step"] != "literature.retrieve"
                        or source["dataset_id"] != change["dataset_id"]
                    ):
                        raise ValueError
                pages.append("、".join(c["locator"] or f"第 {c['page']} 页" for c in group))
            title = change["file"].rsplit(".", 1)[0]
            notes.append(f"《{title}》分别引用{'和'.join(pages)}。")
        notes.append("引用段落变化不能单独证明风险变化。")
    if options[0] == "stages" or any(m["changed"] for m in diff["metrics"]) or runs[0]["outcome"] != runs[1]["outcome"]:
        incomplete = True
        methods = [r["method"] or "未知" for r in runs]
        notes.append(f"研究方法分别为{'和'.join(methods)}。模型版本与完整计算配置未核实，无法确定单一原因。")
    if options[0] == "conclude":
        notes.append("已核实的输入与可比产物中没有发现差异。")
    if any(s["changed"] is None for s in diff["stages"]) or any(m["changed"] is None for m in diff["metrics"]):
        incomplete = True
        notes.append("缺失项不参与判断。")
    if len(receipts) > 64:
        return stop("truncated", "输入回执超出单次核对范围，请缩小查证范围。")
    # Separate the verified difference from causal attribution.
    state = "partial" if incomplete else "verified"
    if options[0] == "citations" and not incomplete:
        row = data["research_runs"][0]
        notes.insert(
            0,
            f"{row['region']}两次{row['hazard_label']}研究的 {diff['metric_count']} 项可比指标都相同。"
            f"核对的 {diff['input_count']} 项输入中，只有引用段落变化。",
        )
    else:
        notes.append(diff["summary"])
    return Decision(options[0], options, state, "\n".join(notes), tuple(receipts))


@dataclass
class Verification:
    """Single-use steps. Only IDs just returned in this scope can become the second call."""

    goal: Goal
    scope_id: str
    step: int = 0
    attempts: int = 0
    started: float = field(default_factory=time.monotonic)
    _prior: tuple[tuple[str, str | None], ...] = ()
    _pending: dict | None = None
    _finished: bool = False

    def next_args(self, scope_id: str) -> dict:
        if self._finished or self._pending is not None or self.step >= 2 or self.scope_id != scope_id or self.goal.clarify:
            raise ValueError("stale verification")
        args = dict(self.goal.filters)
        if self._prior:
            args.update(run_id=self._prior[0][0], other_run_id=self._prior[1][0])
        elif not args.get("run_id"):
            args.pop("compare")
        self._pending = ResearchQueryParams.model_validate(args).model_dump(mode="json", exclude_none=True)
        self.step += 1
        return dict(self._pending)

    def resolve(self, scope_id: str, result: dict) -> Decision:
        if self._finished or self._pending is None or self.scope_id != scope_id:
            raise ValueError("stale verification")
        args, self._pending = self._pending, None
        self._finished = True
        try:
            outcome = self._check(args, result)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            return stop("invalid", "研究编号、版本或回执不一致，已停止查证。")
        self._finished = outcome.state != "reading"
        return outcome

    def _check(self, args: dict, data: dict) -> Decision:
        if data["action"] != _QUERY:
            raise ValueError
        rows = data["research_runs"]
        if len(rows) > 2:
            raise ValueError
        for r in rows:
            if not re.fullmatch("run_[a-f0-9]{16}", r["run_id"]):
                raise ValueError
            if args.get("region") and r["region"] not in region_names(args["region"]):
                raise ValueError
            if any(k in args and r.get(k) != args[k] for k in ("hazard_type", "study_kind", "status")):
                raise ValueError
        if args["compare"] and [r["run_id"] for r in rows] != [args["run_id"], args["other_run_id"]]:
            return stop("unavailable", "当前项目内无法完整核实指定研究，未替换样本。")
        if any(r["status"] in {"pending", "running"} for r in rows):
            return stop("pending", "已有研究尚未完成，请从原任务查看进度，无需重复提交。")
        if len(rows) < 2:
            return stop(
                "single" if rows else "empty",
                "仅找到一次符合条件的研究，缺少第二份可比报告。" if rows else "当前项目内没有符合条件的研究。",
            )
        if any(r["status"] != "completed" for r in rows):
            return stop("unfinished", "有研究未完整完成，请先核对原任务状态。")
        a, b = rows
        if a["run_id"] == b["run_id"] or not a.get("study_kind") or a.get("study_kind") == "live" or not a.get("hazard_type"):
            raise ValueError
        mismatch = [label for key, label in (("hazard_type", "灾种"), ("study_kind", "研究类型")) if a.get(key) != b.get(key)]
        if b["region"] not in region_names(a["region"]):
            mismatch.append("地区")
        if mismatch:
            return stop("incomparable", f"两项研究的{'、'.join(mismatch)}不同，请指定相同范围的研究。", "clarify")
        pins = tuple((r["run_id"], r.get("input_version")) for r in rows)
        if self._prior and self._prior != pins:
            raise ValueError
        if not args["compare"]:
            self._prior = pins
            return Decision("pair", ("compare",))
        diff = data["comparison"]
        if diff["state"] == "verified":
            for (rid, version), row in zip(pins, diff["runs"], strict=True):
                if row["run_id"] != rid or (version and version != row["version"]):
                    raise ValueError
        return _evidence(data)
