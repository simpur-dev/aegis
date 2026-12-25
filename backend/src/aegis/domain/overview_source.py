"""可核实的数据来源，用于总览中的待办和地图要素。"""

from collections.abc import Mapping
from typing import Any, Literal

OverviewSource = Literal["field", "drill", "replay", "unverified"]
OVERVIEW_SOURCES: tuple[OverviewSource, ...] = ("field", "drill", "replay", "unverified")


def overview_source(
    risk: Mapping[str, Any] | None,
    *,
    drill: bool = False,
    replay: bool = False,
) -> OverviewSource:
    risk = risk or {}
    provenance = risk.get("data_provenance") or {}
    sources = provenance.get("sources") or []
    if replay or any(isinstance(source, str) and source.startswith("replay:") for source in sources):
        return "replay"
    kind = provenance.get("data_kind")
    if drill or provenance.get("is_mock") is True or kind in ("mock", "demo"):
        return "drill"
    if str(risk.get("assessed_by") or "").startswith("assess.mock"):
        return "drill"
    return "field" if kind in ("observed", "derived", "reported") else "unverified"
