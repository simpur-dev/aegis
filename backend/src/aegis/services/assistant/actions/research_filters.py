"""研究查询只从当前子句取条件。地名匹配只使用本地名录，禁止模糊或远程地理编码。"""

from __future__ import annotations

import re
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from aegis.agents.hazards.data_agent.tools.live_precipitation import PrecipError, load_points
from aegis.agents.hazards.hazard_inference import HAZARD_KEYWORDS, OUT_OF_SCOPE_TERMS
from aegis.agents.hazards.hazard_registry import HAZARD_ALIAS, HAZARD_CN_NAME
from aegis.services.assistant import query_scope
from aegis.services.interpret.text_guard import number_tokens

TOPIC = re.compile(r"(?:多智能体|智能体)?(?:科研|研究|研判)(?:任务|报告|进度|结果)|多智能体(?:研究|研判)|智能体研究|灾种闭环")
_RUN_ID = re.compile(r"(?<![a-zA-Z0-9_])run_[a-f0-9]{16}(?![a-zA-Z0-9_-])", re.I)
_NUMBER = r"(?:[+-]?\d+|[零一二两三四五六七八九十百千万亿]+)"
_LIMIT = re.compile(rf"(?:最近|近|前)?\s*({_NUMBER})\s*[个条项份次轮]")
_STATUS = {
    "部分完成": "partial",
    "部分成功": "partial",
    "运行完成": "completed",
    "已完成": "completed",
    "已成功": "completed",
    "执行中": "running",
    "运行中": "running",
    "正在运行": "running",
    "正在执行": "running",
    "执行失败": "failed",
    "运行失败": "failed",
    "失败": "failed",
    "待执行": "pending",
    "等待执行": "pending",
    "排队中": "pending",
}
_HAZARDS = {**HAZARD_ALIAS, **{term: name for name, terms in HAZARD_KEYWORDS.items() for term in terms}}
_HAZARD = re.compile("|".join(map(re.escape, sorted(_HAZARDS, key=len, reverse=True))), re.I)
_QUERY_WORDS = re.compile(
    r"帮我|替我|麻烦|请问|请|给我|我想|一下|只读|仅查询|查询|查看|找出|查找|列出|看看|显示|检索|获取|对比|比较|查|看"
    r"|最近|最新|近期|当前|目前|历史|所有|全部|后台|哪些|有多少|多少|有没有|有什么|有哪些|进展|进度|状态|怎么样|如何"
    r"|研究区域|区划码?|区域码?|地区|研究任务|多智能体|科研|研究|研判任务|风险评估|风险|任务|报告|结果|编号|记录|灾种|情况"
    r"|(?:已)?(?:创建|发起|提交|开展|运行|启动)(?:过|了)?的|从|关于|的|呢|吗|吧|[，,。；;：:？?、\s]"
)
_SCOPE_ERROR = "请一次指定一个地区和一个灾种，例如「查询波密最近两次泥石流研究任务」。"


STUDY_TERMS = {
    "history": ("历史灾害分析", "历史灾害", "历史分析", "历史事件分析", "历史分布"),
    "terrain": ("地形与孕灾环境", "地形环境", "地形分析", "地形", "坡度", "孕灾环境"),
    "susceptibility": ("易发性分析", "易发性", "正负样本"),
    "reconstruction": ("历史事件复原", "事件复原", "历史复盘", "事件复盘", "复盘", "复原"),
    "live": ("现场实时研判", "实时风险研判", "实时风险", "实时研判"),
}
STUDY_WORDS = re.compile("|".join(sorted((term for terms in STUDY_TERMS.values() for term in terms), key=len, reverse=True)))


def normalize_study_scope(text: str) -> str:
    """Expand the study name before stripping 研究任务, without changing the submitted question."""
    return re.sub(rf"历史\s*(?=(?:{_HAZARD.pattern})?\s*(?:科研|研究))", "历史灾害分析", text)


class ResearchQueryParams(BaseModel):
    compare: bool = False
    other_run_id: str | None = Field(default=None, pattern=r"^run_[a-f0-9]{16}$")
    study_kind: Literal["history", "terrain", "susceptibility", "reconstruction", "live"] | None = None
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = Field(default=None, pattern=r"^run_[a-f0-9]{16}$")
    region: str | None = Field(default=None, min_length=2, max_length=64)
    hazard_type: Literal["landslide", "rockfall", "debris_flow", "lake_outburst", "avalanche"] | None = None
    status: Literal["pending", "running", "completed", "partial", "failed"] | None = None
    limit: int = Field(default=5, ge=1, le=50)
    created_from: AwareDatetime | None = None
    created_before: AwareDatetime | None = None

    @model_validator(mode="after")
    def _valid_window(self) -> Self:
        if self.other_run_id and (not self.compare or not self.run_id or self.run_id == self.other_run_id):
            raise ValueError("仅在对比两个不同任务时指定第二个编号")
        if self.compare and (self.limit != 2 or bool(self.run_id) != bool(self.other_run_id)):
            raise ValueError("对比必须指定最近两项或两个不同的编号")
        if self.created_from and self.created_before and self.created_from >= self.created_before:
            raise ValueError("开始时间必须早于结束时间")
        return self


def _count(text: str) -> int:
    return int(text) if text.isascii() else int(next(iter(number_tokens(text))))


def query_args(text: str, region_code: str | None = None) -> tuple[dict, str]:
    args: dict[str, str | int] = {}
    compare = bool(re.search("比较|对比", text))
    if compare:
        args.update(compare=True, limit=2)
        text = re.sub(
            r"(?:[，,。？?\s]*(?:哪(?:项|些)输入(?:变了|不同|发生了变化)|哪些环节的结果不同|有什(?:么|麽)区别|差异|有何不同))+[。？?]*$",
            "",
            text,
        )
    if "run_" in text.lower():
        ids = _RUN_ID.findall(text)
        if compare:
            if len(ids) != 2 or text.lower().count("run_") != 2 or ids[0].lower() == ids[1].lower():
                return {}, "请提供两个不同的完整研究任务编号。"
            args["other_run_id"] = ids[1].lower()
            text = re.sub(r"(?<=[a-fA-F0-9])\s*(?:和|与|及|、|vs)\s*(?=run_)", " ", text, flags=re.I)
        elif len(ids) != 1 or text.lower().count("run_") != 1:
            return {}, "请提供一个完整的研究任务编号（run_ 后接 16 位字符）。"
        args["run_id"] = ids[0].lower()
        text = _RUN_ID.sub("", text)
    text = re.sub("当前项目|本项目", "", text)
    if "项目" in text:
        return {}, "当前会话无法核实项目访问范围，请在对应科研项目内查看。"
    if re.search(r"排除|不含|不要|不包括|未完成|除了|去掉|非已|不考虑|不涉及|不需要", text):
        return {}, "请明确要保留的灾种和任务状态，当前无法安全应用排除条件。"
    try:
        window = query_scope.query_window(text)
    except ValueError as exc:
        return {}, str(exc)
    if window:
        args.update(created_from=window["since"], created_before=window["until"])
        text = query_scope.strip_window(text)
    if limits := _LIMIT.findall(text):
        n = _count(limits[0])
        if len(limits) != 1 or not 1 <= n <= 50 or re.search(r"第\s*[\d零一二两三四五六七八九十]", text):
            return {}, "请指定最近 1 至 50 项研究任务，或直接提供研究任务编号。"
        args["limit"] = n
        text = _LIMIT.sub("", text)
    if compare and args["limit"] != 2:
        return {}, "每次可对比两次研究，请指定两个编号或最近两次。"
    text = normalize_study_scope(text)
    kinds = {kind for term in STUDY_WORDS.findall(text) for kind, terms in STUDY_TERMS.items() if term in terms}
    if len(kinds) > 1:
        return {}, "请一次查询一个研究目标。"
    if kinds:
        args["study_kind"] = kinds.pop()
        text = STUDY_WORDS.sub("", text)
    hazards = {_HAZARDS[term.lower()] for term in _HAZARD.findall(text)}
    text = _HAZARD.sub("", text)
    if any(t in text for t in OUT_OF_SCOPE_TERMS):
        return {}, "该灾种不在平台当前支持的五类灾种内，请核对查询条件。"
    if len(hazards) > 1:
        return {}, _SCOPE_ERROR
    if hazards:
        args["hazard_type"] = hazards.pop()
    states = {key for term, key in _STATUS.items() if term in text}
    if len(states) > 1:
        return {}, "请一次查询一个任务状态。"
    if states:
        args["status"] = states.pop()
        text = re.sub("|".join(_STATUS), "", text)
    region = _QUERY_WORDS.sub("", TOPIC.sub("", text))
    if region:
        if not re.fullmatch(r"[\u4e00-\u9fff]{2,64}|[A-Za-zêÊ]{2,64}|\d{6}", region) or re.search(
            r"或者|以及|同时|(?<=..)和(?=..)|还是", region
        ):
            return {}, _SCOPE_ERROR
        args["region"] = region
    elif region_code and "run_id" not in args:
        args["region"] = region_code
    return args, ""


def project_query_draft(args: dict) -> str | None:
    """Rebuild a standalone read from public filters only. No IDs, free text, or time drift."""
    allowed = {"compare", "limit", "region", "hazard_type", "study_kind", "status"}
    if args.keys() - allowed:
        return None
    query = ResearchQueryParams.model_validate(args)
    region = query.region or ""
    if region and len(region_names(region)) == 1:
        return None
    status = next((term + "的" for term, state in _STATUS.items() if state == query.status), "")
    study = STUDY_TERMS[query.study_kind][0] if query.study_kind else ""
    hazard = HAZARD_CN_NAME[query.hazard_type] if query.hazard_type else ""
    verb = "对比" if query.compare else "查询"
    question = f"{verb}{region}最近 {query.limit} 项{status}{hazard}{study}研究任务"
    parsed, error = query_args(question)
    if error or ResearchQueryParams.model_validate(parsed) != query:
        return None
    return question


def region_names(name: str) -> tuple[str, ...]:
    """用县点表建立全称、简称及合法上级前缀。拒绝子串命中，例如江达与工布江达。"""
    key = "".join(name.split())
    try:
        points = load_points()
    except PrecipError:
        points = []
    for point in points:
        county, city = point.get("name"), point.get("prefecture")
        if not county or not city:
            continue
        base = county.removesuffix("县").removesuffix("区")
        # 驻地县区的别名中可能包含整个地市，例如巴宜区的别名“林芝”，两者不可等同。
        aliases = {county, base, *(a for a in point.get("aliases", []) if not re.search(r"[\u4e00-\u9fff]", a))}
        variants = {
            province + prefecture + alias
            for province in ("", "西藏", "西藏自治区")
            for prefecture in ("", city, city.removesuffix("市"))
            for alias in aliases
            if len(alias) >= 2
        }
        if key.casefold() in {a.casefold() for a in variants}:
            return tuple(sorted(variants))
    return (key,)
