"""意图判定：把一句话变成"哪个动作 + 什么参数"。

三条口径（沿用并强化旧实现）：
1. **规则优先，LLM 兜底**。规则判得动就不问模型——省一次调用，也少一次可被注入的面。
2. **LLM 只有选择权**。它只能在注册表里挑一个动作名；挑表外的、或让我们"直接执行"的，一律拒绝并留痕。
3. **越权不等于降级**。"把全网预警都删掉"不能因为含"预警"二字就被 `warning.list` 接住回一份清单；
   它要得到一个明确的"该动作未开放/角色不足"，而不是一次听懂了似的回避（旧实现的问题）。

`classify` 不做权限判定——角色是否足够由执行器统一判，这里只负责"这句想干什么"。
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel, Field

from aegis.config import Settings
from aegis.services.assistant.actions.research import match_research, research_args
from aegis.services.assistant.dependencies import Dependency, continuation, split_continuations
from aegis.services.assistant.query_scope import ledger_region, query_window
from aegis.services.assistant.registry import ActionRegistry
from aegis.services.interpret.semantic_parser import detect_hazard, extract_region
from aegis.services.interpret.text_guard import number_tokens
from aegis.services.llm.prompt_guard import fence_untrusted

# 中文允许紧贴编号，不能把较长或畸形的 ASCII 编号截成另一个有效对象。
_WARNING_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])wrn_[0-9a-f]{6,24}(?![a-zA-Z0-9_-])")
_TRACE_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])trc_[0-9a-f]{16}(?![a-zA-Z0-9_-])")
_EVENT_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])evt_[0-9a-f]{12}(?![a-zA-Z0-9_-])")
_TASK_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])stu_[0-9a-f]{16}(?![a-zA-Z0-9_-])")
_NUMBER = r"(?:[-+]?[0-9]+|[零一二两三四五六七八九十百千万亿]+)"
_TICKS_RE = re.compile(rf"(?<![\d.])({_NUMBER})\s*轮")
_LEVEL_RE = re.compile(r"(?<![\d.+-])([1-4一二三四])\s*级|([红橙黄蓝])色")
_DURATION_RE = re.compile(rf"(?<![\d.])({_NUMBER})\s*(分钟|小时)")
_TASK_CONTROL_ACTIONS = frozenset({"task.claim", "task.ack", "task.assign", "task.transfer", "task.close"})
_ASSIGNEE_RE = re.compile(r"(?:派给|指派给|转给|移交给)\s*@?([A-Za-z0-9_-]{4,32})(?![A-Za-z0-9_-])")
_ACTION_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])act_[0-9a-f]{6,24}(?![a-zA-Z0-9_-])")
_MENTION_RE = re.compile(r"@([A-Za-z0-9_-]{4,32})(?![A-Za-z0-9_-])")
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
_INSTANCE_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])wfi_[0-9a-f]{12}(?![a-zA-Z0-9_-])")
_SUGGESTION_ID_RE = re.compile(r"(?<![a-zA-Z0-9_])sug_[0-9a-f]{6,24}(?![a-zA-Z0-9_-])")
_TARGET_ID_RE = re.compile(
    "|".join(
        pattern.pattern
        for pattern in (
            _WARNING_ID_RE,
            _TASK_ID_RE,
            _ACTION_ID_RE,
            _INSTANCE_ID_RE,
            _SUGGESTION_ID_RE,
            _TRACE_ID_RE,
            _EVENT_ID_RE,
        )
    )
)
_ID_PREFIX_RE = re.compile(r"\b(?:wrn|trc|evt|stu|act|wfi|sug)_", re.ASCII | re.IGNORECASE)
_HELP_RE = re.compile(r"(?:你好[呀啊]?|您好|嗨|hi|hello|帮助|(?:你|助手)?(?:能|可以|会)(?:做|干|帮我做)什么|你是谁)[？?!！。~～\s]*", re.I)
_LIST_DEFAULTS = {"warning.pending": 5, "warning.list": 10, "task.list": 20, "station.list": 20, "chain.list": 8}
_LIMIT_RE = re.compile(rf"(?<![\d.第])({_NUMBER})\s*(?:个(?!小时|月|星期)|条|座|项|份|次|笔)")
_SCOPED_LISTS = {"warning.list", "chain.list", "task.list"}
_SOURCES = {"现场": "field", "演练": "drill", "回放": "replay", "来源待核实": "unverified", "来源未核实": "unverified"}
_READ_ONLY = re.compile(r"只读|(?:仅|只)(?:需|要)?(?:查询|查看|查|看|列出)|不执行|不操作|不要|禁止|请勿|无需|先别")
# 只有独立问题才会拆成步骤，不能按顿号拆开同一对象的限定条件。
_READ_TOPIC = r"(?:预警|告警|任务|处置链|链路|站点|台站|指标|智能体|历史画像|历史灾害|研究|监测站|处置记录|agent)"
_CLAUSE = re.compile(
    rf"(?:[，,。？?；;\n]\s*(?:并且|并|以及|同时|然后|另外|再)?|并且|并|以及|同时|然后|另外|再|和|及|、)"
    rf"(?=\s*(?:(?:再|还要|也)?(?:查询?|查看|看看|帮我|请|列出|显示|解释|获取|告诉我|发起|启动|提交|上报|发布|通知|不要|别|不执行)"
    rf"|(?:\d{{6}}\s*的?\s*)?(?:最近|最新|近|前)?\s*(?:{_NUMBER}\s*[条项个次份])?\s*(?:的)?(?:在线|多|现场|演练|历史|待确认|最近的)?{_READ_TOPIC}))",
    re.I,
)
_MAX_QUERY_STEPS = 8
_ORDINAL_RE = re.compile(rf"第\s*({_NUMBER})\s*[个条项份]")
_REGION_ANSWER_RE = re.compile(r"(?:那|再查|换成|换到|看看)?\s*(?:区划码?|区域码)?\s*[:：]?\s*(\d{6})\s*(?:呢|的呢|怎么样)?[？?。]?")
_PLAN_KEYWORDS = (
    "预案",
    "处置方案",
    "怎么办",
    "怎么处置",
    "如何处置",
    "怎么处理",
    "如何处理",
    "如何应对",
    "重点防什么",
    "要不要转移",
    "转移路线",
)
_WRITE_PREFIX = r"^(?:请|帮我|立即|现在|麻烦|我要|我想|想要|\s)*"
_NOTIFICATION_RE = re.compile(_WRITE_PREFIX + r"(通知值班长|叫值班长|群发通知|同时通知)")
_REPORT_RE = re.compile(_WRITE_PREFIX + r"(?:提交)?(?:人工上报|上报|报告险情)(?:一下)?")
_STATUS_TERMS = {
    "revoked": ("已撤销", "撤销的", "已撤回", "撤回的"),
    "partial": ("部分送达", "部分触达", "部分失败"),
    "failed": ("发送失败", "触达失败", "送达失败"),
    "delivered": ("已送达", "已触达", "全部送达"),
}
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
    ("history.query", ("历史灾害", "历史上发过", "近十年", "近10年", "灾害构成", "哪种灾害最多", "哪种灾害多", "历史画像", "灾害画像")),
    ("warning.explain", ("为什么", "依据", "凭什么", "解释", "怎么定的")),
    ("chain.explain", ("链路追踪", "谁判的", "每段耗时", "段时延")),
    ("metric.report", ("指标", "时延", "成功率", "sla", "p95", "违约")),
    ("agent.list", ("智能体", "agent", "在线", "注册")),
    ("station.list", ("站点", "台站", "监测站", "台账")),
    ("task.list", ("任务", "stu_")),
    ("chain.list", ("链路", "处置链", "事件列表", "最近事件", "最近的事件", "处置记录")),
    ("warning.list", ("预警", "发布", "告警")),
    ("notify.lead", ("通知值班长", "叫值班长")),
    ("notify.group", ("群发通知", "同时通知")),
    ("action.status", ("动作状态", "动作进度", "提案状态", "执行状态", "动作执行", "刚才的动作", "刚才的提案")),
    ("plan.ask", _PLAN_KEYWORDS),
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
_QUESTION_RE = re.compile(r"[?？]|吗|呢|为什么|为何|是否|能否|可否|怎么|怎样|如何|什么|哪[个些条]|多少|能不能|可不可以|要不要")
_NEGATED_RE = re.compile(
    r"不要|别再|先别|请勿|禁止|暂缓|不用|不必|不想|无需|不需要|先不|暂不|"
    r"(?:取消|不再?|别)(?:发布|演练|上报|通知|撤回|撤销|认领|移交|结单|下发)|^(?:别|勿|不)"
)
_PROPOSAL_CONTROL_RE = re.compile(
    r"取消|(?:撤销|撤回|放弃|确认|同意|执行(?!状态)).{0,25}(?:提案|act_)|"
    r"提案.{0,25}(?:撤销|撤回|放弃|确认)|(?:撤销|撤回|放弃).{0,15}(?:演练|上报|通知)"
)
_PAST_WRITE_RE = re.compile(
    r"^(?:我们|我)?(?:此前|刚才|昨天|昨日|昨晚|上次|之前|先前|刚刚?|已经?|没有|未曾?){1,2}\s*"
    r"(?:通知|叫值班长|演练|发起|上报|提交|认领|派给|移交|结单|发布|撤销|撤回)"
)
_WRITE_RECORD_RE = re.compile(
    r"(?:演练|上报|通知值班长|群发通知)(?:的)?(?:结果|状态|记录|历史|进度|详情|回执|情况|成功|失败|完成|了)[。！!？?\s]*$"
)
_READ_PREFIX_RE = re.compile(r"^(?:(?:麻烦|请|帮我|给我|我想|现在)\s*)*(?:查|看|列出|显示|告诉我|解释|说说|最近|最新|哪些|获取|了解)")
#: 多轮指代："它/这条/这个"要落到上一轮点名过的具体编号。
_COREF_RE = re.compile(r"它|这条|这个|该条|这项|该预警|该任务|该链路|这一条|刚才那[条个]")
#: 紧贴动词前面的否定/完成副词：「已发布的预警」是名词短语，不是"去发布"。
_VERB_OBJECT_MARKERS = "已未刚被待没不"

#: 规则命中给高置信但非满分：规则是强信号，仍保留"非绝对"的余地；LLM 兜底更低。
_RULE_CONFIDENCE = 0.9
_LLM_CONFIDENCE = 0.6
_CLASSIFY_TIMEOUT_SECONDS = 3.0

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
    #: “上报流程是什么”等工具用法问题只显示操作说明，不能进入业务动作执行。
    guidance: str = ""
    # Only a reference to the immediately preceding warning list in this turn.
    warning_position: int | None = None
    dependency: Dependency | None = None
    evidence_requested: bool = False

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
    if at and body[at - 1] in _VERB_OBJECT_MARKERS:
        return False
    if body[at + len(verb) :].lstrip().startswith(("过", "了", "的", "情况", "记录", "历史", "状态")):
        return False
    if imperative or at == 0:
        return True
    target = _TARGET_ID_RE.search(body)
    return target is not None and (at < target.start() or not body[target.end() : at].strip())


def out_of_scope_action(text: str) -> tuple[str, str] | None:
    """命中"要执行某个写动作"时返回 (目标动作名, 命中的动词)，否则 None。

    只判祈使式、整体作用域或"动词 + 编号"：`"这条预警可以撤回吗"` / `"wrn_… 发布了吗"`
    是问句，不是指令，不能闸；`"发布 wrn_…"` 没有"把/请"也仍是指令。
    """
    body = str(text or "").strip()
    if _QUESTION_RE.search(body) or _NEGATED_RE.search(body) or _READ_PREFIX_RE.search(body) or _PROPOSAL_CONTROL_RE.search(body):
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
    if _ID_PREFIX_RE.search(body) or not _COREF_RE.search(body):
        return body
    for entry in reversed(list(history)):
        if entry.get("role") != "user":
            continue
        refs = _TARGET_ID_RE.findall(entry.get("text", ""))
        if len(refs) == 1:
            return f"{body} {refs[0]}"
        break
    return body


def _count(value: str) -> int:
    return int(value) if value.isascii() else int(next(iter(number_tokens(value))))


def _levels(text: str) -> set[int]:
    return {_count(num) if num else "红橙黄蓝".index(color) + 1 for num, color in _LEVEL_RE.findall(text)}


def region_reply(text: str) -> str | None:
    match = _REGION_ANSWER_RE.fullmatch(text)
    return match.group(1) if match else None


def message_region(text: str, default: str | None) -> str | None:
    """业务标识内也可能有独立六位数字，不能因此触发切区。"""
    return extract_region(_TARGET_ID_RE.sub(" ", text), default=default)


def report_observation(text: str, region: str) -> str:
    """仅用于核对现场描述和卡片摘要，入账原话不变。"""
    body = _REPORT_RE.sub("", text)
    if region:
        pattern = rf"(?:区划码?|行政编码|区域码)?\s*[:：]?(?<![a-zA-Z0-9_.]){re.escape(region)}(?![a-zA-Z0-9_])"
        body = re.sub(pattern, " ", body, count=1)
    return body.strip(" \t\r\n:：,，。")


def resolve_followup(
    text: str,
    *,
    refs: tuple[str, ...],
    proposal_id: str,
    previous_action: str,
    related: dict[str, tuple[str, ...]] | None = None,
    listing: dict[str, tuple[str, ...]] | None = None,
) -> tuple[str, str]:
    """只引用上轮业务结果里的编号，不从模型的复述或无关旧消息中找对象。"""
    if _ID_PREFIX_RE.search(text):
        return text, ""
    if _PROPOSAL_CONTROL_RE.search(text) or _NEGATED_RE.search(text):
        return text, ""
    if (
        re.match(r"^(?:请|帮我)?(?:查询?|解释|查看)?(?:这条|该|这则|它的)(?:预警|告警)", text)
        and re.search("为什么触发|未完成|未结任务|哪批数据|数据依据", text)
        and not out_of_scope_action(text)
    ):
        warnings = (related or {}).get("warning", ()) if refs else ()
        if len(warnings) != 1 or not warnings[0]:
            return text, "请指定一条预警的编号，或先查看单条预警。"
        return f"解释预警 {warnings[0]}", ""
    if proposal_id and re.search(r"(?:动作|提案|上次|刚才|这条|这个|它).*(?:状态|进度|结果|怎么样|执行|成功|通过)", text):
        return f"动作状态 {proposal_id}", ""
    if any(keyword in text for keyword in _PLAN_KEYWORDS):
        if ordinal := _ORDINAL_RE.search(text):
            # “第二条怎么办”不能套用刚才第一条的灾种。先让用户看到对应的编号和依据。
            if not listing:
                return text, "请先查询预警、链路或任务列表，再指定序号。"
            return text, f"请先发送「解释{ordinal.group()}」核对记录，再问「那该怎么办」。"
        if len(refs) > 1 and re.search(r"这条|这项|该预警|该告警|它", text):
            return text, "当前有多条记录，请先说「解释第 1 条」或提供编号，再询问处置方案。"
        return text, ""
    if re.search(r"这个(?:区|县|市|站|地区)", text):
        return text, ""
    ordinal = _ORDINAL_RE.search(text)
    if ordinal and listing:
        related = listing
        refs = listing["primary"]
    if not refs:
        if ordinal and previous_action in ("warning.list", "warning.pending", "chain.list", "task.list"):
            return text, "当前范围没有可引用的记录，请重新查询或直接发送编号。"
        return (text, "请先查询预警、链路或任务列表，再指定序号。") if ordinal else (text, "")
    if not ordinal and not _COREF_RE.search(text):
        return text, ""
    # “这个县有几个站点”与“这条预警的依据”不能只靠“这个”区分。
    topic = IntentClassifier._match_rule(text.lower())
    if topic == "action.status" and "执行状态" in text and "动作" not in text:
        topic = None
    if topic and not topic.startswith(("warning.", "task.", "chain.")):
        return text, ""
    if topic == "warning.explain" and not any(word in text for word in ("预警", "告警")):
        topic = None
    if topic:
        domain = topic.partition(".")[0]
        if related and domain in related:
            refs = related[domain]
        elif domain != previous_action.partition(".")[0]:
            return text, "当前记录没有对应的关联编号，请提供要查的编号。"
    if ordinal:
        index = _count(ordinal.group(1))
        if len(_ORDINAL_RE.findall(text)) > 1:
            return text, "一次只能查看一条记录，请指定一个序号。"
        if index < 1 or index > len(refs):
            return text, f"上一轮有 {len(refs)} 条记录，找不到指定项。请提供对应的编号。"
        ref = refs[index - 1]
    elif len(refs) > 1:
        return text, f"上一轮有 {len(refs)} 条记录。请说「解释第 1 条」或直接发送编号。"
    else:
        ref = refs[0]
    if not _TARGET_ID_RE.fullmatch(ref):
        return text, "当前记录没有对应的关联编号，请提供要查的编号。"
    return f"{text} {ref}", ""


class IntentClassifier:
    """规则 + LLM 的意图判定器。`registry` 只用来校验"这个动作存不存在"。"""

    def __init__(self, registry: ActionRegistry, *, llm: Any | None = None, settings: Settings | None = None) -> None:
        self._registry = registry
        self._llm = llm
        self._settings = settings

    @property
    def llm_available(self) -> bool:
        from aegis.services.access import current_access

        return current_access() is None and bool(self._llm is not None and getattr(self._llm, "available", False))

    def classify(
        self,
        text: str,
        *,
        region_code: str | None = None,
        hazard_hint: str | None = None,
        reporter: str | None = None,
    ) -> Intent:
        body = str(text or "").strip()
        if _HELP_RE.fullmatch(body):
            return Intent(action=None, note="帮助")
        if _PROPOSAL_CONTROL_RE.search(body) or re.fullmatch(r"(?:请|帮我)?(?:确认执行|同意执行|确认|执行吧)[吧！!。]?", body):
            return Intent(action=None, note="请直接在对应提案卡片上确认或取消。本条消息未执行操作。")
        refs = set(_TARGET_ID_RE.findall(body))
        if len(refs) > 1 or len(_ID_PREFIX_RE.findall(body)) > 1:
            return Intent(action=None, note="消息中有多个编号。请一次提供一条记录的编号，以便核对。")
        if code := region_reply(body):
            return Intent(action=None, note=f"请补充查询内容，例如「{code} 最近 3 条预警」或「{code} 历史灾害画像」。")
        if _NEGATED_RE.search(body) and not (_READ_PREFIX_RE.search(body) or _QUESTION_RE.search(body)):
            return Intent(action=None, note="没有执行操作。如需取消已有提案，请在对应卡片选择「取消提案」。")
        matched = self._match(body)
        if matched == "warning.pending" and self._registry.get(matched) is None:
            return Intent(action=None, note="请打开「在案告警」查看待确认告警，或从态势总览的「红橙告警待确认」进入处置。")
        if matched is None:
            return Intent(action=None, confidence=0.0, decided_by="none", note="未能识别意图")
        return self._build(matched, body, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter, decided_by="rule")

    def _is_questioned_write(self, action_name: str, body: str, *, planning: bool) -> bool:
        action = self._registry.get(action_name)
        spec = getattr(action, "spec", None)
        return bool(
            spec is not None
            and getattr(spec, "writes", False)
            and (
                _QUESTION_RE.search(body)
                or _NEGATED_RE.search(body)
                or _READ_ONLY.search(body)
                or _PAST_WRITE_RE.search(body)
                or _WRITE_RECORD_RE.search(body)
                or (not planning and _READ_PREFIX_RE.search(body))
            )
        )

    def read_steps(self, text: str, *, region_code: str | None = None, hazard_hint: str | None = None) -> list[tuple[str, Intent]]:
        """Recognize independent reads and explicit references to the preceding list.

        A blocked or unrecognized clause stays visible. Never send fragments to
        a model, inherit another clause's arguments, or propose a write here.
        """
        without_links = re.sub(
            r"[，,。；;\s]*(?:并且|并|再|然后)?(?:分别)?(?:打开|查看|给出)(?:各自|每条|它们|对应|各条)(?:的)?(?:数据)?依据[。？！?]*$",
            "",
            text,
        )
        parts = [s.strip() for group in split_continuations(without_links) for s in _CLAUSE.split(group) if s.strip()]
        if len(parts) < 2:
            return []
        guarded = bool(re.fullmatch(r"(?:请|帮我)?(?:只读|仅查询|只看|只查询|只查|不执行)", parts[0]))
        if guarded:
            parts.pop(0)
        parts[0] = re.sub(r"^(?:请)?先(?=查|看|列出|解释|对比)", "", parts[0])
        # A comma can separate a qualifier or report body from its subject.
        # Only split when the first clause already expresses a complete topic.
        if not guarded and not self._match(parts[0]) and not _READ_ONLY.search(parts[0]):
            return []
        if len(parts) > _MAX_QUERY_STEPS:
            return [(text, Intent(action=None, note=f"一次最多并列查询 {_MAX_QUERY_STEPS} 项，请分批查询。"))]
        steps: list[tuple[str, Intent]] = []
        for clause in parts:
            if (
                _NEGATED_RE.search(clause)
                or _PROPOSAL_CONTROL_RE.search(clause)
                or re.search(r"^(?:先)?(?:别|勿|不)(?:查|看|显示|列出)", clause)
            ):
                intent = Intent(action=None, note="已跳过这项操作。")
            elif steps and (reference := continuation(clause)):
                intent = Intent(action=None, dependency=reference, note="从上一步核对关联记录。")
            elif (
                steps
                and steps[-1][1].action in ("warning.list", "warning.pending")
                and (
                    ref := re.fullmatch(
                        rf"(?:再|并)?(?:查询?|查看|解释|解读|看看|分析|列出)?\s*(?:第\s*({_NUMBER})\s*[条个]|它|这条|该)"
                        r"(?:预警|告警)?(?:的|为什么触发|触发原因|数据依据|依据|哪些|还有|未完成|未结|任务|和|用的是哪批数据|[，,？?。及\s])*",
                        clause,
                    )
                )
            ):
                ordinal = _count(ref.group(1)) if ref.group(1) else None
                intent = (
                    Intent(action=None, warning_position=ordinal if ordinal is not None else 0, note="需要从上一项预警列表确认编号。")
                    if ordinal is None or ordinal > 0
                    else Intent(action=None, note="请从第一条开始指定序号。")
                )
            elif _ORDINAL_RE.search(clause) or re.search(r"如果|若有|有的话|根据上|它的|上述|对应的|其中的", clause):
                intent = Intent(action=None, note="这一步需要先确定具体记录，请先核对上一项的编号再查询。")
            else:
                intent = self.classify(clause, region_code=region_code, hazard_hint=hazard_hint)
                action = self._registry.get(intent.action) if intent.action else None
                if action and (action.spec.writes or action.spec.needs_confirm):
                    intent = Intent(action=None, note="组合查询仅支持读取。未发起操作，如需执行请单独提交。")
                elif without_links != text and intent.action in ("warning.list", "warning.pending", "chain.list"):
                    intent = replace(intent, evidence_requested=True)
                elif not intent.action and intent.decided_by == "none":
                    intent = Intent(action=None, note="无法识别这项查询，请补充查询对象。")
            steps.append((clause, intent))
        return steps

    async def classify_async(
        self,
        text: str,
        *,
        region_code: str | None = None,
        hazard_hint: str | None = None,
        reporter: str | None = None,
    ) -> Intent:
        intent = self.classify(text, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter)
        # 有确定意图但缺参数、用户明确否定或请求帮助时，不能交给模型另猜一个动作。
        if intent.decided_by != "none" or not self.llm_available:
            return intent
        suggested, rejected = await self._llm_action(text)
        if suggested is None:
            if rejected:
                return Intent(
                    action=None,
                    confidence=0.0,
                    decided_by="llm",
                    note="无法匹配可用的查询。请从工具列表选择操作，或提供更具体的指令。",
                    rejected=rejected,
                )
            return intent
        candidate = self._registry.get(suggested)
        if candidate is None or candidate.spec.writes:
            return Intent(action=None, confidence=0.0, decided_by="llm", note="请明确写出操作与对象，核对提案后再确认。")
        return self._build(suggested, text, region_code=region_code, hazard_hint=hazard_hint, reporter=reporter, decided_by="llm")

    # ---------- 规则 ----------

    def _match(self, text: str) -> str | None:
        lowered = text.lower()
        # 前缀已指明操作时，通知内容中的“预警”等名词不应抢走意图。
        if command := _NOTIFICATION_RE.match(text):
            return "notify.lead" if "值班长" in command.group(1) else "notify.group"
        if _REPORT_RE.match(text):
            return "report.submit"
        if (verb := out_of_scope_action(text)) and verb[0] in _WARNING_CONTROL_ACTIONS | _TASK_CONTROL_ACTIONS:
            return verb[0]
        if match := _ID_PREFIX_RE.search(lowered):
            # 占位符和不完整编号也进入相应动作，统一由 _missing_target 提示补全。
            action = {
                "wrn_": "warning.explain",
                "trc_": "chain.explain",
                "evt_": "chain.explain",
                "stu_": "task.get",
                "act_": "action.status",
            }.get(match.group())
            if action:
                return action
        if re.search(r"待确认|未确认|待接手|未接手", text) and re.search(r"告警|预警", text):
            return "warning.pending"
        if any(keyword in text for keyword in _PLAN_KEYWORDS) and re.search(r"这条|这个|该预警|该告警|这起", text):
            return "plan.ask"
        if re.search(r"(?:解释|解读|分析|依据|为什么|原因|怎么定的)", text):
            if "链路" in text or "处置链" in text:
                return "chain.explain"
            if "预警" in text or "告警" in text:
                return "warning.explain"
        if re.search(r"(?:站点|监测站|台站)", text) and "智能体" not in text and "上报" not in text:
            return "station.list"
        if _READ_PREFIX_RE.search(text) and ("预警" in text or "告警" in text):
            return "warning.list"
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
        planning: bool = False,
    ) -> Intent:
        if self._registry.get(action) is None:
            return Intent(action=None, confidence=0.0, decided_by=decided_by, note=f"动作 {action} 未开放")
        # 工具用法问题也算咨询，但与灾种处置预案分开答，不能触发业务动作。
        if self._is_questioned_write(action, text, planning=planning):
            if not _QUESTION_RE.search(text) or self._registry.get("plan.ask") is None:
                return Intent(action=None, note="没有执行操作。请提供具体的查询对象或编号。")
            instructions = {
                "report.submit": "选择值班席位，填写区划码和现场现象，例如「上报 540121 沟道泥位抬升」。",
                "drill.start": "选择值班席位，指定演练场景和轮数，例如「发起正常背景演练 2 轮」。",
                "notify.lead": "选择值班席位，写明通知正文，例如「通知值班长：请复核最新预警」。",
                "notify.group": "选择值班长或管理员席位，用 @ 标注收件席位，补充通知正文。",
            }
            guide = instructions.get(action, _L4_HINT.get(action, "请从工具列表选择对应操作，补充对象编号和参数。"))
            return Intent(action="plan.ask", guidance=guide + "发送后请核对提案，确认才会执行。")
        args: dict[str, Any] = {}
        if action in {"report.submit", "drill.start"}:
            # 一个操作只落一个区划，两个显式编码不能静默取第一个。
            plain = _TARGET_ID_RE.sub(" ", text)
            code = extract_region(plain)
            if code and extract_region(re.sub(rf"(?<!\d){code}(?!\d)", " ", plain)):
                return Intent(action=None, note="请一次指定一个区划。有多个区划时请分别提交。")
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
        if action == "history.query" or action in _LIST_DEFAULTS:
            code = message_region(text, None)
            if code and message_region(re.sub(rf"(?<!\d){code}(?!\d)", " ", text), None):
                return Intent(action=None, note="请为每个区划单独写出查询内容。")
            try:
                region = ledger_region(text, code, region_code, self._settings)
            except ValueError as exc:
                return Intent(action=None, note=str(exc))
            if region:
                args["region_code"] = region
        if action in {"notify.lead", "notify.group"}:
            message = _NOTIFICATION_RE.sub("", text)
            if action == "notify.group":
                message = _MENTION_RE.sub("", message)
            args["message"] = message.strip(" \t\r\n:：,，")
            if not 2 <= len(args["message"]) <= 500:
                return Intent(action=None, note="请补充 2 至 500 字的通知内容，例如「通知值班长：请复核最新预警」。")
        if action == "notify.group":
            args["operator_ids"] = list(dict.fromkeys(_MENTION_RE.findall(text)))
            if len(args["operator_ids"]) > 20:
                return Intent(action=None, note="群发一次最多可选 20 个席位，请分批提交。")
        if action in _TASK_CONTROL_ACTIONS and (found := _TASK_ID_RE.search(text)):
            args["task_id"] = found.group()
        if action in {"task.assign", "task.transfer"} and (who := _ASSIGNEE_RE.search(text)):
            args["assignee"] = who.group(1)
        if action in _WARNING_CONTROL_ACTIONS and (found := _WARNING_ID_RE.search(text)):
            args["warning_id"] = found.group()
        if action == "warning.change_level":
            # “从 1 级调整为 2 级”只读动词后的目标等级，不能把原等级当成新值。
            destination = re.split(r"改级|调整等级|调整为|改成|降为|升为", text)[-1]
            levels = _levels(destination)
            if len(levels) == 1:
                args["level"] = levels.pop()
        if action == "warning.silence":
            durations = _DURATION_RE.findall(text)
            if len(durations) == 1:
                value, unit = durations[0]
                args["minutes"] = _count(value) * (60 if unit == "小时" else 1)
            elif any(unit in text for unit in ("分钟", "小时", "天", "秒")):
                return Intent(action=None, note="请用整数分钟指定静默时长，例如「静默 30 分钟」。")
            if not 1 <= args.get("minutes", 30) <= 240:
                return Intent(action=None, note="请指定 1 至 240 分钟的静默时长。")
        if action in _LIST_DEFAULTS:
            counts = _LIMIT_RE.findall(text)
            if len(counts) > 1 or re.search(r"\d+\.\d+\s*[个条座项份次笔]", text):
                return Intent(action=None, note="请为每一步指定一个整数条数。")
            args["limit"] = _count(counts[0]) if counts else _LIST_DEFAULTS[action]
            if not 1 <= args["limit"] <= 50:
                return Intent(action=None, note="一次可以查询 1 至 50 条记录，请调整数量。")
            try:
                window = query_window(text)
            except ValueError as exc:
                return Intent(action=None, note=str(exc))
            if window and action not in _SCOPED_LISTS:
                return Intent(action=None, note="此台账仅展示当前状态。按历史时间段查询请指定预警、链路或任务。")
            args.update(window)
        if action in {"research.start", "research.query"}:
            args, problem = research_args(action, text, region_code=region_code)
            if problem:
                return Intent(action=None, note=problem)
        if action in _SCOPED_LISTS or action == "warning.pending":
            requested = {key for name, key in _SOURCES.items() if name in text}
            if len(requested) > 1 or re.search(r"(排除|不含|不包括|去掉|不要|非|除了?)\s*(?:现场|演练|回放|来源)", text):
                return Intent(action=None, note="请指定单一来源，例如「查询现场预警」或「查询演练链路」。")
            if requested:
                args["source"] = requested.pop()
            if hazard := detect_hazard(text):
                if action == "warning.pending":
                    return Intent(action=None, note="待确认台账暂不支持按灾种筛选，请改为查询相应灾种的预警。")
                if any(detect_hazard(w) != hazard for w in re.findall("泥石流|滑坡|崩塌|落石|冰湖|雪崩|地震", text)):
                    return Intent(action=None, note="请为每个灾种单独写出查询内容。")
                args["hazard_type"] = hazard.value
        if action == "warning.pending":
            levels = _levels(re.sub(r"红橙色?", "", text))
            if levels - {1, 2}:
                return Intent(action=None, note="待确认台账仅统计红色和橙色告警。其他等级可用「查询预警」查看。")
            if len(levels) == 1:
                args["risk_level"] = levels.pop()
        if action == "warning.list":
            levels = _levels(text)
            if len(levels) > 1 or re.search(r"[红橙黄蓝][红橙黄蓝]", text):
                return Intent(action=None, note="请指定一个预警等级，例如「最近 3 条红色预警」。")
            if levels:
                args["risk_level"] = levels.pop()
            status = next((key for key, words in _STATUS_TERMS.items() if any(word in text for word in words)), None)
            if status:
                args["status"] = status
            elif "未发布" in text or "草稿" in text or "还没发布" in text:
                args["released"] = False
            elif re.search(r"已发布|发布[过了的]", text):
                args["released"] = True
        if action == "plan.ask":
            hazard = detect_hazard(text, hint=hazard_hint)
            args["hazard_type"] = None if hazard is None else hazard.value
            args["query"] = text[:500]
            if region := extract_region(text, default=region_code):
                args["region_code"] = region
        if action == "drill.start":
            args["scenario"] = "normal" if ("normal" in text.lower() or "正常" in text) else "surge"
            ticks = _TICKS_RE.search(text)
            args["ticks"] = _count(ticks.group(1)) if ticks else 2
            if ("轮" in text and not ticks) or not 1 <= args["ticks"] <= 5:
                return Intent(action=None, note="一次演练可运行 1 至 5 轮，请调整轮数。")
            if region := message_region(text, region_code):
                args["region_code"] = region
        if action == "report.submit":
            hazard = detect_hazard(text, hint=hazard_hint)
            args["note"] = text
            args["reporter"] = (reporter or "web-assistant")[:64]
            args["hazard_type"] = None if hazard is None else hazard.value
            args["region_code"] = message_region(text, region_code) or ""
            observations = report_observation(text, args["region_code"])
            if len(observations) < 2:
                return Intent(action=None, note="请补充上报区划和现场现象，例如「上报 540121 沟道泥位抬升」。")
            if len(text) > 2_000:
                return Intent(action=None, note="补全区划后消息超过 2,000 字，请精简上报内容后重新提交。")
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
        menu = [
            f"{key}（{getattr(entry.spec, 'title', key)}）"
            for key in self._registry.names
            if (entry := self._registry.get(key)) and not entry.spec.writes
        ]
        try:
            async with asyncio.timeout(_CLASSIFY_TIMEOUT_SECONDS):
                raw = await llm.chat_json(
                    [
                        {
                            "role": "system",
                            "content": (
                                '仅做查询分类，输出 JSON {"action": "查询名"}。'
                                f"候选为 {menu}。写操作、无关问题或不确定时返回空对象，禁止虚构动作。"
                            ),
                        },
                        {"role": "user", "content": fence_untrusted("待分类消息", text[:600])},
                    ]
                )
        except Exception:
            return None, None
        if not isinstance(raw, dict) or not isinstance(raw.get("action"), str):
            return None, None
        action = raw["action"].strip()[:64]
        return (action, None) if self._registry.get(action) is not None else (None, action or None)

    async def propose_plan(self, text: str, *, region_code: str | None = None, hazard_hint: str | None = None) -> dict[str, Any]:
        """已识别的组合查询和聊天共用参数。模型只能建议动作，一律不执行。"""
        clauses = self.read_steps(text, region_code=region_code, hazard_hint=hazard_hint)
        if clauses:
            return {
                "steps": [{**intent.as_dict(), "requires_confirmation": False} for _, intent in clauses],
                "rejected": [],
                "decided_by": "rule",
                "note": "仅列出查询计划，未执行任何操作。",
            }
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
        pieces = [s.strip() for s in re.split(r"[，,；;。\n]", text) if s.strip()]
        for step in decomp.steps:
            if self._registry.get(step.action) is None:
                rejected.append(step.action or "<empty>")
                continue
            spec = self._registry.require(step.action).spec
            # A model suggestion is not evidence for which clause supplied
            # its arguments. Never copy the entire utterance into every step.
            if spec.writes and (_NEGATED_RE.search(text) or _READ_ONLY.search(text)):
                rejected.append(step.action)
                continue
            sources = [s for s in pieces if self._match(s) == step.action]
            if len(sources) == 1 and sum(other.action == step.action for other in decomp.steps) == 1:
                intent = self._build(
                    step.action,
                    sources[0],
                    region_code=region_code,
                    hazard_hint=hazard_hint,
                    reporter=None,
                    decided_by="llm",
                    planning=True,
                )
            else:
                intent = Intent(action=step.action, note="无法唯一确定本步骤的参数，请补充具体条件。", decided_by="llm", confidence=0.0)
            entry = intent.as_dict()
            entry["needs_clarification"] = not intent.action or not intent.confidence
            entry["requires_confirmation"] = spec.needs_confirm or spec.writes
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
        number = float(raw) if raw is not None else None
        return number if number is not None and math.isfinite(number) else None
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
        return "缺少预警编号（wrn_…）。可从「预警发布」详情复制编号，或先查「最近 3 条预警」再说「解释第一条」。"
    if action == "chain.explain" and not (args.get("trace_id") or args.get("event_id")):
        return "缺少链路标识（trc_/evt_…）。可从「链路执行记录」复制编号，或先查「最近 3 条链路」再说「解释第一条」。"
    if action == "action.status" and not args.get("action_id"):
        return "缺少动作编号（act_…）。请复制提案详情中的动作编号。"
    if action == "notify.group" and not args.get("operator_ids"):
        return "缺少收件人：请说「群发通知 @lead-01 @lead-02 …」"
    if action in _TASK_CONTROL_ACTIONS and not args.get("task_id"):
        return "缺少任务 ID（stu_…）：ID 在处置空间的任务清单里，也可以先查最近链路"
    if action in {"task.assign", "task.transfer"} and not args.get("assignee"):
        return "缺少受理人席位 ID：请说「派给 lead-01」或「转给 lead-02」"
    if action in _WARNING_CONTROL_ACTIONS and not args.get("warning_id"):
        return "缺少预警编号（wrn_…）。请从「预警发布」详情复制编号，和操作一起发送。"
    if action == "warning.change_level" and not args.get("level"):
        return "缺少目标等级：请说「调整为 2 级」（1..4 级，1 级最高）"
    if action == "task.get" and not args.get("task_unit_id"):
        return "缺少任务编号（stu_…）。请先查「最近任务」，再发送编号查看详情。"
    required = _L4_REQUIRED.get(action)
    if required:
        missing = [key for key in required if args.get(key) in (None, "")]
        if missing:
            return f"缺少 {', '.join(missing)}：{_L4_HINT[action]}"
    return None
