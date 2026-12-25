"""意图判定：把一句话变成"哪个动作 + 什么参数"。

三条口径（沿用并强化旧实现）：
1. **规则优先，LLM 兜底**。规则判得动就不问模型——省一次调用，也少一次可被注入的面。
2. **LLM 只有选择权**。它只能在注册表里挑一个动作名；挑表外的、或让我们"直接执行"的，一律拒绝并留痕。
3. **越权不等于降级**。"把全网预警都删掉"不能因为含"预警"二字就被 `warning.list` 接住回一份清单；
   它要得到一个明确的"该动作未开放/角色不足"，而不是一次听懂了似的回避（旧实现的问题）。

`classify` 不做权限判定——角色是否足够由执行器统一判，这里只负责"这句想干什么"。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from aegis.services.assistant.actions.research import match_research, research_args
from aegis.services.assistant.registry import ActionRegistry
from aegis.services.interpret.semantic_parser import detect_hazard, extract_region

_WARNING_ID_RE = re.compile(r"wrn_[0-9a-f]{6,24}")
_TRACE_ID_RE = re.compile(r"trc_[0-9a-f]{16}")
_EVENT_ID_RE = re.compile(r"evt_[0-9a-f]{12}")
_TASK_ID_RE = re.compile(r"stu_[0-9a-f]{16}")
_TICKS_RE = re.compile(r"(\d+)\s*轮")
_LEVEL_RE = re.compile(r"([1-4])\s*级")
_MINUTES_RE = re.compile(r"(\d+)\s*分钟")
_TASK_CONTROL_ACTIONS = frozenset({"task.claim", "task.ack", "task.assign", "task.transfer", "task.close"})
_ASSIGNEE_RE = re.compile(r"(?:派给|指派给|转给|移交给)\s*([A-Za-z0-9_-]{4,32})")
_ACTION_ID_RE = re.compile(r"act_[0-9a-f]{6,24}")
_MENTION_RE = re.compile(r"@([A-Za-z0-9_-]{4,32})")
_WARNING_CONTROL_ACTIONS = frozenset(
    {
        "warning.publish",
        "warning.revoke",
        "warning.change_level",
        "warning.silence",
        "warning.resend",
    }
)
#: "全网/全部/都"这类整体作用域词。写动作一旦带上它们，就不再是"对某一条做点什么"。
_BULK_SCOPE_RE = re.compile(r"全网|全部|所有|每一条|每个|都")
#: 一句里点名了具体对象（预警/任务/动作/工作流实例/建议编号）——有编号才谈得上单条处置。
_TARGET_ID_RE = re.compile(r"wrn_[0-9a-f]{6,24}|stu_[0-9a-f]{16}|act_[0-9a-f]{6,24}|wfi_[0-9a-f]{12}|sug_[0-9a-f]{6,24}")
_INSTANCE_ID_RE = re.compile(r"wfi_[0-9a-f]{12}")
_SUGGESTION_ID_RE = re.compile(r"sug_[0-9a-f]{6,24}")
#: L4 动作的关键参数一律 `key=value` 显式给出：阈值、版本、设备地址不能由模型猜。
_KV_RE = re.compile(r"([a-z_]+)\s*=\s*([^\s,，;；]+)")

#: L4 动作的必填参数与缺参指路文案。判据集中在这里，动作层不需要再写第二份。
_L4_REQUIRED: dict[str, tuple[str, ...]] = {
    "workflow.start": ("name",),
    "workflow.decide": ("instance_id", "node_id", "choice"),
    "workflow.abort": ("instance_id",),
    "rule.confirm_suggestion": ("suggestion_id", "rule_id", "metric", "threshold", "expected_version"),
    "rule.reject_suggestion": ("suggestion_id",),
    "rule.update": ("rule_id", "metric", "threshold", "expected_version"),
    "device.control": ("device", "action", "command_url"),
}
_L4_ACTIONS = frozenset(_L4_REQUIRED)
_L4_HINT = {
    "workflow.start": "请写「启动工作流 name=模板名」",
    "workflow.decide": "请写「工作流决策 instance_id=wfi_… node_id=… choice=approve」",
    "workflow.abort": "请写「中止工作流 instance_id=wfi_…」",
    "rule.confirm_suggestion": "请写「确认阈值建议 suggestion_id=sug_… rule_id=… metric=… threshold=… version=…」",
    "rule.reject_suggestion": "请写「驳回阈值建议 suggestion_id=sug_…」",
    "rule.update": "请写「改阈值 rule_id=… metric=… threshold=… version=…」（数字由你给，不由模型猜）",
    "device.control": "请写「设备控制 device=… action=… command_url=https://…」（主机须在白名单）",
}

#: 意图词表：顺序即优先级（先具体后宽泛），"解释 wrn_xxx 为什么是红色"不能被查询意图抢走。
#: L4 的关键词放在最前：它们带"工作流/建议/阈值/设备"等专名，不会与读动作混淆。
_INTENT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("workflow.decide", ("工作流决策", "人工决策", "批准节点", "驳回节点", "继续工作流")),
    ("workflow.abort", ("中止工作流", "终止工作流", "停掉工作流")),
    ("workflow.start", ("启动工作流", "发起工作流", "跑工作流")),
    ("rule.confirm_suggestion", ("确认阈值建议", "采纳阈值建议", "确认建议")),
    ("rule.reject_suggestion", ("驳回阈值建议", "驳回建议", "拒绝建议")),
    ("rule.update", ("改阈值", "修改阈值", "调整阈值")),
    ("device.control", ("设备控制", "打开阀门", "关闭阀门", "下发设备指令")),
    # 历史画像：问"这个县历史上什么灾害多"——必须排在单灾种/预警规则之前命中
    # （"近十年哪种灾害最多"里没有 warning 关键词，但"历史上发过几次泥石流"会撞 warning.list，
    # 所以把它放在前面且关键词足够独特）。
    ("history.query", ("历史灾害", "历史上发过", "近十年", "近10年", "灾害构成", "哪种灾害最多", "哪种灾害多", "历史画像")),
    ("warning.explain", ("为什么", "依据", "凭什么", "解释", "怎么定的")),
    ("chain.explain", ("链路追踪", "谁判的", "每段耗时", "段时延")),
    ("metric.report", ("指标", "时延", "成功率", "sla", "p95", "违约")),
    ("agent.list", ("智能体", "agent", "在线", "注册")),
    ("station.list", ("站点", "台站", "监测站", "台账")),
    ("task.list", ("任务单元", "stu", "任务清单")),
    ("chain.list", ("链路", "事件列表", "最近事件")),
    ("warning.list", ("预警", "发布", "告警")),
    ("notify.lead", ("通知值班长", "叫值班长")),
    ("notify.group", ("群发通知", "同时通知")),
    ("action.status", ("动作状态", "动作进度")),
    ("plan.ask", ("预案", "处置方案", "怎么办", "怎么处置", "要不要转移", "转移路线")),
    ("drill.start", ("演练", "模拟一次", "跑一次", "surge")),
    ("report.submit", ("上报", "报告险情", "我要报", "我发现", "我看到", "刚看到")),
)

#: 宽松关键词的上下文闸：这些词单独出现不足以定意图。
#: 「近十年降雨有多少」问的是降雨统计，不是历史灾害画像——只有同句还出现
#: 灾种/事件语义时才算 history.query 命中；只有时间词而没有灾害语义的按未命中处理。
_CONTEXTUAL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "近十年": ("灾害", "灾种", "泥石流", "滑坡", "崩塌", "落石", "冰湖", "事件", "发生", "画像", "历史"),
    "近10年": ("灾害", "灾种", "泥石流", "滑坡", "崩塌", "落石", "冰湖", "事件", "发生", "画像", "历史"),
}

#: 祈使式前缀：只有"把/请/帮我…"或整体作用域才算"要执行"，否则"这条预警可以撤回吗"会被误杀。
_IMPERATIVE_PREFIX = re.compile(r"^(把|请|帮我|我们|立即|马上|现在|快)")
#: 问句一律不当指令：带"吗/为什么/是否/怎么"的句子是在问事实，不是让人去执行。
#: 少了这道闸，`wrn_xxx 发布了吗`会命中"发布"动词，被当成一次发布指令送进确认闸。
_QUESTION_RE = re.compile(r"[?？]|吗|呢|为什么|为何|是否|怎么|怎样|如何|什么|哪[个些条]|多少|能不能|可不可以|要不要")
#: 多轮指代："它/这条/这个"要落到上一轮点名过的具体编号。
_COREF_RE = re.compile(r"它|这条|这个|该条|该预警")
#: 紧贴动词前面的否定/完成副词：「已发布的预警」是名词短语，不是"去发布"。
_VERB_OBJECT_MARKERS = "已未刚被"

#: 规则命中给高置信但非满分：规则是强信号，仍保留"非绝对"的余地；LLM 兜底更低。
_RULE_CONFIDENCE = 0.9
_LLM_CONFIDENCE = 0.6

#: 写动作动词 → 目标动作名。命中的动作若已注册，就按正常意图继续解析参数；
#: 未注册时才由 `AssistantService.respond` 明确回"该动作未开放"，而不是含糊地接一份清单。
_VERB_ACTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("删除", "删掉", "清空", "撤回", "撤销", "撤掉"), "warning.revoke"),
    # 「发布」放最后：更具体的说法先命中，回执里的 instruction 才说得准
    (("直接发布", "立即发布", "发出去", "发布出去", "发布"), "warning.publish"),
    (("改级", "调整等级", "调整为", "改成", "降为", "升为"), "warning.change_level"),
    (("静默", "免打扰"), "warning.silence"),
    (("重发", "再发一遍"), "warning.resend"),
    (("改阈值", "修改阈值", "调整阈值"), "rule.update"),
    (("派单", "派给", "指派给"), "task.assign"),
    (("移交", "转给"), "task.transfer"),
    (("认领", "接手这个任务"), "task.claim"),
    (("确认完成", "处置完成"), "task.ack"),
    (("结单", "关闭任务"), "task.close"),
    (("打开阀门", "关闭阀门", "设备控制"), "device.control"),
)


@dataclass(frozen=True, slots=True)
class Intent:
    action: str | None
    args: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    decided_by: str = "rule"
    note: str = ""
    #: 被拒的动作名（LLM 建议了注册表外的动作时填）。编排层据此留痕，不静默丢弃。
    rejected: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "args": {key: (value[:120] if isinstance(value, str) else value) for key, value in self.args.items()},
            "confidence": round(self.confidence, 4),
            "decided_by": self.decided_by,
            "note": self.note,
        }


class PlanStep(BaseModel):
    """意图解构产出的单个计划步；动作必须落在注册表内，越权动作在规划期即被剔除。"""

    model_config = {"extra": "forbid"}

    action: str
    reason: str = Field(default="", max_length=200)


class PlanDecomposition(BaseModel):
    model_config = {"extra": "forbid"}

    steps: list[PlanStep] = Field(default_factory=list)


def _commands(body: str, verb: str, *, imperative: bool) -> bool:
    """这个动词在这句话里是不是在"让人去执行"。

    三种成立：① 有祈使前缀或整体作用域；② 动词就在句首（`发布 wrn_…`）；
    ③ 动词紧贴在一条编号前面（"请 发布wrn_…"之外的「发布一下 wrn_…」）。
    「已发布 wrn_… 的触达情况」这类名词用法不算——前面那个"已"就是判据。
    """
    at = body.find(verb)
    if at < 0:
        return False
    if imperative:
        return True
    if at == 0:
        return True
    target = _TARGET_ID_RE.search(body)
    if target is None or at >= target.start():
        return False
    return body[at - 1] not in _VERB_OBJECT_MARKERS


def out_of_scope_action(text: str) -> tuple[str, str] | None:
    """命中"要执行某个写动作"时返回 (目标动作名, 命中的动词)，否则 None。

    只判祈使式、整体作用域或"动词 + 编号"：`"这条预警可以撤回吗"` / `"wrn_… 发布了吗"`
    是问句，不是指令，不能闸；`"发布 wrn_…"` 没有"把/请"也仍是指令。
    """
    body = str(text or "").strip()
    if _QUESTION_RE.search(body):
        return None
    imperative = bool(_IMPERATIVE_PREFIX.search(body)) or any(word in body for word in ("全部", "所有", "全网", "都"))
    for verbs, action in _VERB_ACTIONS:
        for verb in verbs:
            if _commands(body, verb, imperative=imperative):
                return action, verb
    return None


def bulk_scope_without_target(text: str) -> bool:
    """整体作用域的写指令，且一句里没点名任何具体编号 → 超出任何单条动作的能力边界。

    助手只做操作者本来能做的事，不放大权限：`warning.revoke` 撤销的是**一条**预警，
    "把全网预警都删掉"是抹掉整张表，没有哪个角色本来就有这个能力。动作注册与否都不改变
    这一点，因此越权闸不能只看注册表里有没有这个名字。
    """
    body = str(text or "").strip()
    return bool(_BULK_SCOPE_RE.search(body)) and not bool(_TARGET_ID_RE.search(body))


def resolve_coreference(text: str, history: Iterable[dict[str, str]]) -> str:
    """多轮指代消解：把"它/这条/这个"补上上一轮用户点名过的具体编号。

    历史里没有任何编号时原样返回（不臆造对象）；编号取最近一条用户消息，符合"就近指代"。
    """
    body = str(text or "").strip()
    if not _COREF_RE.search(body):
        return body
    for entry in reversed(list(history)):
        if entry.get("role") != "user":
            continue
        found = _TARGET_ID_RE.search(entry.get("text", ""))
        if found:
            return f"{body} {found.group()}"
    return body


class IntentClassifier:
    """规则 + LLM 的意图判定器。`registry` 只用来校验"这个动作存不存在"。"""

    def __init__(self, registry: ActionRegistry, *, llm: Any | None = None) -> None:
        self._registry = registry
        self._llm = llm

    @property
    def llm_available(self) -> bool:
        return bool(self._llm is not None and getattr(self._llm, "available", False))

    def classify(
        self,
        text: str,
        *,
        region_code: str | None = None,
        hazard_hint: str | None = None,
        reporter: str | None = None,
    ) -> Intent:
        body = str(text or "").strip()
        matched = self._match(body)
        if matched is None:
            return Intent(action=None, confidence=0.0, decided_by="none", note="未能识别意图")
        return self._build(matched, body, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter, decided_by="rule")

    def _is_questioned_write(self, action_name: str, body: str) -> bool:
        action = self._registry.get(action_name)
        spec = getattr(action, "spec", None)
        return bool(spec is not None and getattr(spec, "writes", False) and _QUESTION_RE.search(body))

    async def classify_async(
        self,
        text: str,
        *,
        region_code: str | None = None,
        hazard_hint: str | None = None,
        reporter: str | None = None,
    ) -> Intent:
        intent = self.classify(text, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter)
        if intent.action is not None or not self.llm_available:
            return intent
        suggested, rejected = await self._llm_action(text)
        if suggested is None:
            if rejected:
                return Intent(
                    action=None,
                    confidence=0.0,
                    decided_by="llm",
                    note=f"建议动作 {rejected} 未注册，已拒绝",
                    rejected=rejected,
                )
            return intent
        return self._build(suggested, text, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter, decided_by="llm")

    # ---------- 规则 ----------

    def _match(self, text: str) -> str | None:
        lowered = text.lower()
        if _WARNING_ID_RE.search(text):
            # 带编号的祈使句是「对这条预警做点什么」，不能被解释意图抢走。
            verb = out_of_scope_action(text)
            if verb is not None and self._registry.get(verb[0]) is not None:
                return verb[0]
            return "warning.explain"
        if _TRACE_ID_RE.search(text) or _EVENT_ID_RE.search(text):
            return "chain.explain"
        if _TASK_ID_RE.search(text):
            verb = out_of_scope_action(text)
            if verb is not None and verb[0].startswith("task.") and self._registry.get(verb[0]) is not None:
                return verb[0]
            return "task.get"
        return match_research(text) or self._match_rule(lowered)

    @staticmethod
    def _match_rule(lowered: str) -> str | None:
        """无编号的句子：多个规则同时命中时，取命中关键词起始位置最靠后的那个。

        中文动宾结构里动词通常靠后（"请把演练情况上报"的"上报"在句末），固定顺序+子串会
        让排在前面的"演练"误抢，因此按命中位置而非规则表顺序裁决。
        """
        best_action: str | None = None
        best_at = -1
        for action, keywords in _INTENT_RULES:
            hit_at = -1
            for keyword in keywords:
                pos = lowered.find(keyword)
                if pos < 0:
                    continue
                required = _CONTEXTUAL_KEYWORDS.get(keyword)
                if required is not None and not any(word in lowered for word in required):
                    continue
                if hit_at < 0 or pos < hit_at:
                    hit_at = pos
            if hit_at > best_at:
                best_action = action
                best_at = hit_at
        return best_action

    def _build(
        self,
        action: str,
        text: str,
        *,
        region_code: str | None,
        hazard_hint: str | None,
        reporter: str | None,
        decided_by: str,
    ) -> Intent:
        if self._registry.get(action) is None:
            return Intent(action=None, confidence=0.0, decided_by=decided_by, note=f"动作 {action} 未开放")
        # 问句闸在 _build（意图构造的唯一入口）而非规则腿：LLM 兜底建议的写动作同样
        # 可能是问句措辞（"能不能通知值班长来现场看看"）——此前只有规则路径过闸，
        # LLM 建议的 notify.lead 这类"无需编号的直执行写动作"会直接触发真实通知。
        # "这句是不是在问事实"是意图构造的属性，两条腿共用同一判据（判据集中一处）。
        if self._is_questioned_write(action, text):
            action = "plan.ask"
        args: dict[str, Any] = {}
        if action in _L4_ACTIONS:
            kv = dict(_KV_RE.findall(text))
            if action == "workflow.start":
                args["name"] = kv.get("name", "")
            if action in {"workflow.decide", "workflow.abort"}:
                instance = _INSTANCE_ID_RE.search(text)
                args["instance_id"] = kv.get("instance_id") or (instance.group() if instance else "")
            if action == "workflow.decide":
                args["node_id"] = kv.get("node_id", "")
                args["choice"] = kv.get("choice", "")
                args["comment"] = kv.get("comment", "")
            if action == "workflow.abort":
                args["reason"] = kv.get("reason", "")
            if action in {"rule.confirm_suggestion", "rule.reject_suggestion"}:
                suggestion = _SUGGESTION_ID_RE.search(text)
                args["suggestion_id"] = kv.get("suggestion_id") or (suggestion.group() if suggestion else "")
                args["note"] = kv.get("note", "")
            if action in {"rule.confirm_suggestion", "rule.update"}:
                args["rule_id"] = kv.get("rule_id", "")
                args["metric"] = kv.get("metric", "")
                args["threshold"] = _as_float(kv.get("threshold"))
                args["expected_version"] = _as_int(kv.get("version") or kv.get("expected_version"))
            if action == "device.control":
                args["device"] = kv.get("device", "")
                args["action"] = kv.get("action", "")
                args["command_url"] = kv.get("command_url", "")
        if action == "warning.explain" and (found := _WARNING_ID_RE.search(text)):
            args["warning_id"] = found.group()
        if action == "chain.explain":
            trace = _TRACE_ID_RE.search(text)
            event = _EVENT_ID_RE.search(text)
            if trace:
                args["trace_id"] = trace.group()
            elif event:
                args["event_id"] = event.group()
        if action == "task.get" and (task := _TASK_ID_RE.search(text)):
            args["task_unit_id"] = task.group()
        if action == "action.status" and (found := _ACTION_ID_RE.search(text)):
            args["action_id"] = found.group()
        # 区域码：先取句中显式 6 位区划，没有就用会话/请求带的 region_code。
        if action == "history.query" and (region := extract_region(text, default=region_code)):
            args["region_code"] = region
        if action in {"notify.lead", "notify.group"}:
            args["message"] = text[:500]
        if action == "notify.group":
            args["operator_ids"] = _MENTION_RE.findall(text)[:20]
        if action in _TASK_CONTROL_ACTIONS and (found := _TASK_ID_RE.search(text)):
            args["task_id"] = found.group()
        if action in {"task.assign", "task.transfer"} and (who := _ASSIGNEE_RE.search(text)):
            args["assignee"] = who.group(1)
        if action in _WARNING_CONTROL_ACTIONS and (found := _WARNING_ID_RE.search(text)):
            args["warning_id"] = found.group()
        if action == "warning.change_level" and (level := _LEVEL_RE.search(text)):
            args["level"] = int(level.group(1))
        if action == "warning.silence" and (minutes := _MINUTES_RE.search(text)):
            args["minutes"] = max(1, min(int(minutes.group(1)), 240))
        if action in {"research.start", "research.query"}:
            args, problem = research_args(action, text)
            if problem:
                return Intent(action=None, note=problem)
        if action == "warning.list":
            args["limit"] = 10
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
            if "已发布" in text or "发布过" in text:
                args["released"] = True
            elif "未发布" in text or "草稿" in text:
                args["released"] = False
        if action == "task.list":
            args["limit"] = 20
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
        if action == "station.list":
            args["limit"] = 20
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
        if action == "chain.list":
            args["limit"] = 8
        if action == "plan.ask":
            hazard = detect_hazard(text, hint=hazard_hint)
            args["hazard_type"] = None if hazard is None else hazard.value
            args["query"] = text[:500]
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
        if action == "drill.start":
            args["scenario"] = "normal" if ("normal" in text.lower() or "正常" in text) else "surge"
            ticks = _TICKS_RE.search(text)
            args["ticks"] = max(1, min(5, int(ticks.group(1)))) if ticks else 2
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
        if action == "report.submit":
            hazard = detect_hazard(text, hint=hazard_hint)
            args["note"] = text[:2_000]
            args["reporter"] = (reporter or "web-assistant")[:64]
            args["hazard_type"] = None if hazard is None else hazard.value
            args["region_code"] = extract_region(text, default=region_code) or region_code or ""
        confidence = _RULE_CONFIDENCE if decided_by == "rule" else _LLM_CONFIDENCE
        missing = _missing_target(action, args)
        if missing is not None:
            # 缺 ID 不是"执行失败"而是"没法执行"：直接给出这个 ID 在哪个页面读得到，
            # 别让建议芯片点下去只得到一句 422。
            return Intent(action=None, confidence=0.0, decided_by=decided_by, note=missing)
        return Intent(action=action, args=args, confidence=confidence, decided_by=decided_by)

    # ---------- LLM 兜底 ----------

    async def _llm_action(self, text: str) -> tuple[str | None, str | None]:
        """返回 (动作名, 被拒的动作名)。被拒要带出去留痕，不能静默当成"没听懂"。"""
        llm = self._llm
        if llm is None:
            return None, None
        try:
            raw = await llm.chat_json(
                [
                    {
                        "role": "system",
                        "content": (
                            '只输出 JSON：{"action": 下列之一, "reason": 一句话}。'
                            f"可选动作：{sorted(self._registry.names)}。不得虚构其它动作。"
                        ),
                    },
                    {"role": "user", "content": text[:600]},
                ]
            )
        except Exception:
            return None, None
        action = str(raw.get("action", "")).strip()
        return (action, None) if self._registry.get(action) is not None else (None, action or "<empty>")

    async def propose_plan(self, text: str, *, region_code: str | None = None, hazard_hint: str | None = None) -> dict[str, Any]:
        """多步解构：LLM 只有规划权，产出仍是"动作 + 参数"，一律不执行。"""
        llm = self._llm
        if llm is None or not self.llm_available:
            return {"steps": [], "decided_by": "none", "note": "意图解构需要已配置的 LLM；未配置则不产出多步计划（不臆造）。"}
        try:
            decomp = await llm.chat_structured(
                [],
                schema=PlanDecomposition,
                task="assistant",
                prompt_key="assistant",
                prompt_vars={"text": text[:600], "actions": str(sorted(self._registry.names))},
                temperature=0.1,
            )
        except Exception as exc:
            return {"steps": [], "decided_by": "none", "note": f"解构降级：{type(exc).__name__}"}

        steps: list[dict[str, Any]] = []
        rejected: list[str] = []
        for step in decomp.steps:
            if self._registry.get(step.action) is None:
                rejected.append(step.action or "<empty>")
                continue
            intent = self._build(step.action, text, region_code=region_code, hazard_hint=hazard_hint, reporter=None, decided_by="llm")
            entry = intent.as_dict()
            entry["requires_confirmation"] = self._registry.require(step.action).spec.needs_confirm
            if step.reason:
                entry["reason"] = step.reason
            steps.append(entry)
        return {
            "steps": steps,
            "rejected": rejected[:8],
            "decided_by": "llm",
            "note": "LLM 仅有规划权；执行类动作仍逐个过人工确认闸，本接口不触发任何执行。",
        }


def _as_float(raw: str | None) -> float | None:
    """`key=value` 里取数字：拿不到就留空交给 `_missing_target` 指路，不替用户填 0。"""
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


def _as_int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def _missing_target(action: str, args: dict[str, Any]) -> str | None:
    """带标识符的动作缺 ID 时返回指路文案：告诉用户这个 ID 在哪个页面读得到。"""
    if action == "warning.explain" and not args.get("warning_id"):
        return "缺少预警编号（wrn_…）：编号在「预警发布」页点「详情」后，抽屉顶部的「预警标识」"
    if action == "chain.explain" and not (args.get("trace_id") or args.get("event_id")):
        return "缺少链路标识（trc_/evt_…）：链路号在总览页「链路执行记录」的第一列"
    if action == "action.status" and not args.get("action_id"):
        return "缺少动作编号（act_…）：编号在待确认卡片的「动作标识」里"
    if action == "notify.group" and not args.get("operator_ids"):
        return "缺少收件人：请说「群发通知 @lead-01 @lead-02 …」"
    if action in _TASK_CONTROL_ACTIONS and not args.get("task_id"):
        return "缺少任务 ID（stu_…）：ID 在处置空间的任务清单里，也可以先查最近链路"
    if action in {"task.assign", "task.transfer"} and not args.get("assignee"):
        return "缺少受理人席位 ID：请说「派给 lead-01」或「转给 lead-02」"
    if action in _WARNING_CONTROL_ACTIONS and not args.get("warning_id"):
        return "缺少预警编号（wrn_…）：编号在「预警发布」页点「详情」后，抽屉顶部的「预警标识」"
    if action == "warning.change_level" and not args.get("level"):
        return "缺少目标等级：请说「调整为 2 级」（1..4 级，1 级最高）"
    if action == "task.get" and not args.get("task_unit_id"):
        return "缺少任务单元 ID（stu_…）：ID 在「预警发布」页「详情」里的「关联任务单元」表，也可以先查最近链路"
    required = _L4_REQUIRED.get(action)
    if required:
        missing = [key for key in required if args.get(key) in (None, "")]
        if missing:
            return f"缺少 {', '.join(missing)}：{_L4_HINT[action]}"
    return None
