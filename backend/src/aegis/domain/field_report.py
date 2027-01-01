"""现场信息台账：一条人工上报从受理到核实的记录。

上报原文、初判与链路去向在受理时一次写定；核签结论以工作流实例为准，不在这里另存一份
"已核实"标志——两个地方各记一次，迟早会出现"工单签了、台账没改"的口径分裂。
补充信息按时间追加、不改写原记录："谁在什么时候补了什么"本身就是现场事实。
"""

from __future__ import annotations

import secrets

from pydantic import BaseModel, ConfigDict, Field

#: 内存读视图与持久层共用的上限：单条上报最多追加的补充条数。
MAX_FIELD_REPORT_SUPPLEMENTS = 200
#: 内存读视图保留的上报条数（持久层不设总量上限，只在读取时按窗口截取）。
MAX_FIELD_REPORTS = 5_000


def new_report_id() -> str:
    return f"rpt_{secrets.token_hex(8)}"


def new_supplement_id() -> str:
    return f"sup_{secrets.token_hex(6)}"


class FieldReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str = Field(pattern=r"^rpt_[0-9a-f]{16}$")
    reporter: str = Field(min_length=1, max_length=64)
    region_code: str = Field(pattern=r"^[0-9A-Z]{6,24}$")
    note: str = Field(min_length=1, max_length=2_000)
    hazard_hint: str | None = Field(default=None, max_length=64)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    created_at: str
    trace_id: str = Field(default="", max_length=64)
    event_id: str = Field(default="", max_length=64)
    warning_id: str | None = Field(default=None, max_length=64)
    hazard_type: str = Field(min_length=1, max_length=32)
    risk_level: int | None = Field(default=None, ge=1, le=5)
    confidence: float = Field(ge=0.0, le=1.0)
    decided_by: str = Field(min_length=1, max_length=32)
    needs_review: bool
    review_why: list[str] = Field(default_factory=list, max_length=32)
    chain_hazard_type: str | None = Field(default=None, max_length=32)
    chain_risk_level: int | None = Field(default=None, ge=1, le=5)
    chain_ok: bool = True
    task_count: int = Field(default=0, ge=0, le=10_000)
    review_instance_id: str | None = Field(default=None, max_length=64)
    review_node_id: str | None = Field(default=None, max_length=64)


class FieldReportSupplement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplement_id: str = Field(pattern=r"^sup_[0-9a-f]{12}$")
    report_id: str = Field(pattern=r"^rpt_[0-9a-f]{16}$")
    author: str = Field(min_length=1, max_length=64)
    note: str = Field(min_length=1, max_length=500)
    created_at: str


__all__ = [
    "MAX_FIELD_REPORTS",
    "MAX_FIELD_REPORT_SUPPLEMENTS",
    "FieldReport",
    "FieldReportSupplement",
    "new_report_id",
    "new_supplement_id",
]
