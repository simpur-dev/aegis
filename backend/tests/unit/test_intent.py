"""意图判定器单测：规则多命中的取舍、问句写动作、置信度、多轮指代消解。"""

from __future__ import annotations

import pytest

from aegis.services.assistant.intent import IntentClassifier, out_of_scope_action, resolve_coreference, resolve_followup

_READ_ACTIONS = [
    "warning.list",
    "warning.explain",
    "chain.list",
    "chain.explain",
    "task.list",
    "task.get",
    "station.list",
    "agent.list",
    "metric.report",
    "plan.ask",
    "action.status",
    "history.query",
]
_WRITE_ACTIONS = [
    "drill.start",
    "report.submit",
    "warning.publish",
    "warning.revoke",
    "warning.change_level",
    "warning.silence",
    "warning.resend",
    "task.claim",
    "task.ack",
    "task.assign",
    "task.transfer",
    "task.close",
    "notify.lead",
    "notify.group",
    "workflow.start",
    "workflow.decide",
    "workflow.abort",
    "rule.confirm_suggestion",
    "rule.reject_suggestion",
    "rule.update",
    "device.control",
]
_ALL = sorted(_READ_ACTIONS + _WRITE_ACTIONS)


class _Spec:
    def __init__(self, writes: bool) -> None:
        self.writes = writes


class _Action:
    def __init__(self, writes: bool) -> None:
        self.spec = _Spec(writes)


class FakeRegistry:
    def get(self, name: str) -> _Action | None:
        if name not in _ALL:
            return None
        return _Action(name in _WRITE_ACTIONS)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(_ALL)


def _clf() -> IntentClassifier:
    return IntentClassifier(FakeRegistry())


class Test规则多命中取舍:
    def test_句末上报动词优先于演练(self) -> None:
        # 旧实现按固定顺序+子串，"演练"排在前会把"请把演练情况上报"误判成 drill.start。
        assert _clf().classify("请把演练情况上报").action == "report.submit"

    def test_正常演练不被影响(self) -> None:
        assert _clf().classify("演练一次").action == "drill.start"

    def test_问句里的写动作转预案咨询(self) -> None:
        intent = _clf().classify("上报流程是什么")
        assert intent.action == "plan.ask", "问流程不是要执行，不该制造写提案"

    def test_问句里的读动作保持(self) -> None:
        assert _clf().classify("sla达标了吗").action == "metric.report"
        assert _clf().classify("请问预警有哪些").action == "warning.list"


class Test历史画像意图:
    """「近十年」是宽松词：只有同句带灾害语义才算 history.query。

    没有这道闸，"近十年降雨有多少"会被当成历史灾害画像查询（答非所问）。
    """

    def test_带灾害语义命中且带区域码(self) -> None:
        intent = _clf().classify("540121 近十年哪种灾害最多")
        assert intent.action == "history.query"
        assert intent.args["region_code"] == "540121"

    def test_灾种语义也算上下文(self) -> None:
        assert _clf().classify("近十年泥石流发生了几次", region_code="540121").action == "history.query"

    def test_纯时间词不抢历史画像(self) -> None:
        assert _clf().classify("近十年降雨有多少").action != "history.query", "问降雨统计不是问历史灾害构成"

    def test_显式历史灾害词不受上下文闸影响(self) -> None:
        assert _clf().classify("历史灾害有哪些").action == "history.query"


class Test规则置信度:
    def test_规则命中不再恒为满分(self) -> None:
        confidence = _clf().classify("演练一次").confidence
        assert 0.0 < confidence < 1.0


class Test指代消解:
    def test_指代补上一轮编号(self) -> None:
        history = [{"role": "user", "text": "解释 wrn_0123456789abcdef0123"}]
        assert resolve_coreference("撤回它", history).endswith("wrn_0123456789abcdef0123")

    def test_无指代原样返回(self) -> None:
        assert resolve_coreference("发布预警", []) == "发布预警"

    def test_历史无编号原样返回(self) -> None:
        assert resolve_coreference("撤回它", [{"role": "user", "text": "你好"}]) == "撤回它"

    def test_多轮指代经分类识别为对应写动作(self) -> None:
        history = [{"role": "user", "text": "解释 wrn_0123456789abcdef0123"}]
        intent = _clf().classify(resolve_coreference("把它撤回", history))
        assert intent.action == "warning.revoke"
        assert intent.args["warning_id"] == "wrn_0123456789abcdef0123"


@pytest.mark.parametrize(
    ("text", "action", "args"),
    [
        ("请查询 540121 最近 3 条已发布预警", "warning.list", {"limit": 3, "released": True, "region_code": "540121"}),
        ("最近发布了哪些预警", "warning.list", {"limit": 10, "released": True}),
        ("帮我看下未发布的预警", "warning.list", {"limit": 10, "released": False}),
        ("请列出已撤销的预警", "warning.list", {"limit": 10, "status": "revoked"}),
        ("最近两条部分送达的告警", "warning.list", {"limit": 2, "status": "partial"}),
        ("我想看前五个任务", "task.list", {"limit": 5}),
        ("查看 540221 最近 3 条处置链", "chain.list", {"region_code": "540221", "limit": 3}),
        ("最近十二条链路", "chain.list", {"limit": 12}),
        ("哪些站点在线", "station.list", {"limit": 20}),
        ("act_abcdef123456 执行了吗", "action.status", {"action_id": "act_abcdef123456"}),
        ("帮我查看已发布 wrn_abcdef123456 的送达情况", "warning.explain", {"warning_id": "wrn_abcdef123456"}),
    ],
)
def test_常用值班查询会保留范围数量和状态(text: str, action: str, args: dict[str, object]) -> None:
    assert out_of_scope_action(text) is None
    intent = _clf().classify(text)
    assert intent.action == action
    assert intent.args == args


@pytest.mark.parametrize(
    "message",
    [
        "不要通知值班长",
        "先不通知值班长",
        "我想上报",
        "请帮我上报一下",
        "提交人工上报：区划码540121",
        "上报记录",
        "演练结果",
        "刚才发起的演练",
        "上报 540121 和 540221 出现滑坡",
        "发起 540121 和 540221 的演练",
        "我已经通知值班长",
        "请不要认领 stu_0123456789abcdef",
        "请勿发布 wrn_abcdef123456",
        "请发布 wrn_abcdef123456_bad",
        "请撤销 wrn_abcdef123456 和 wrn_aaaaaaaaaaaa",
        "请撤销预警",
        "请把 wrn_abcdef123456 调整为 12 级",
        "静默 wrn_abcdef123456 241 分钟",
        "静默 wrn_abcdef123456 -5 分钟",
        "静默 wrn_abcdef123456 1.5 分钟",
        "静默 wrn_abcdef123456 5 小时",
        "演练 1.5 轮",
        "演练 0 轮",
        "演练 12 轮",
        "通知值班长",
        "群发通知 @lead-01 @lead-02",
        "改阈值 rule_id=rain-01 metric=rainfall_1h threshold=NaN version=2",
    ],
)
def test_否定过去完成缺参数及范围非法不生成提案(message: str) -> None:
    intent = _clf().classify(message)
    assert intent.action is None and intent.note


def test_通知正文包含预警不被当成查询且去掉指令前缀() -> None:
    intent = _clf().classify("通知值班长：请复核最近的预警")
    assert intent.action == "notify.lead" and intent.args["message"] == "请复核最近的预警"
    group = _clf().classify("群发通知 @lead-01 @lead-02 @lead-02 立即会商")
    assert group.args == {"message": "立即会商", "operator_ids": ["lead-01", "lead-02"]}
    assert _clf().classify("发起正常背景演练三轮").args == {"ticks": 3, "scenario": "normal"}


def test_正文中的业务编号不参与上报区划提取() -> None:
    message = "帮我上报：wrn_ef123456ea 附近沟道水位上涨"
    assert _clf().classify(message).args["region_code"] == ""
    assert _clf().classify(message, region_code="540121").args["region_code"] == "540121"
    assert _clf().classify("如何处理这条预警").action == "plan.ask"


def test_静默时长和变更后的等级按明确指令解析() -> None:
    assert _clf().classify("静默 wrn_abcdef123456 一百二十分钟").args["minutes"] == 120
    assert _clf().classify("静默 wrn_abcdef123456 两小时").args["minutes"] == 120
    assert _clf().classify("把 wrn_abcdef123456 从 1 级调整为 2 级").args["level"] == 2
    assert _clf().classify("把 wrn_abcdef123456 改成橙色").args["level"] == 2
    assert _clf().classify("把 wrn_abcdef123456 改成红色或橙色").action is None


def test_待确认告警不被错误当成普通预警清单() -> None:
    intent = _clf().classify("帮我看看待确认的告警")
    assert intent.action is None and "在案告警" in intent.note


@pytest.mark.parametrize(
    "command",
    ["取消这个发布提案", "请撤销这条提案", "取消这次演练", "取消刚才的通知值班长提案", "撤销上报提案", "取消发布 wrn_abcdef123456"],
)
def test_取消提案不作为新一条写入命令(command: str) -> None:
    assert out_of_scope_action(command) is None
    msg, note = resolve_followup(command, refs=("wrn_abcdef123456",), proposal_id="", previous_action="warning.explain")
    assert not note and msg == command
    intent = _clf().classify(msg)
    assert intent.action is None and "卡片" in intent.note


def test_指代不覆盖明确编号且多条时要求指定序号() -> None:
    first, second = "wrn_aaaaaa", "wrn_bbbbbb"
    history = [{"role": "user", "text": f"解释 {first}"}]
    body = f"把这条 {second} 撤回"
    assert resolve_coreference(body, history) == body
    assert resolve_coreference("撤回它", [*history, {"role": "user", "text": "智能体在线吗"}]) == "撤回它"
    refs = (first, second)
    for ambiguous in ("把它撤销", "解释这条", "解释第 0 条", "解释第三条", "第一条和第二条"):
        _, hint = resolve_followup(ambiguous, refs=refs, previous_action="warning.list", proposal_id="")
        assert hint
    resolved, hint = resolve_followup("解释第二条", refs=refs, previous_action="warning.list", proposal_id="")
    assert not hint and _clf().classify(resolved).args == {"warning_id": second}
    for unrelated in ("这个县最近的预警", "这个怎么办", "这个站点呢", body):
        assert resolve_followup(unrelated, refs=refs, previous_action="warning.list", proposal_id="") == (unrelated, "")
