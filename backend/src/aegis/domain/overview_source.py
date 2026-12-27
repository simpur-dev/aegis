"""可核实的数据来源，用于总览中的待办和地图要素。"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple, cast

OverviewSource = Literal["field", "drill", "replay", "unverified"]
OVERVIEW_SOURCES: tuple[OverviewSource, ...] = ("field", "drill", "replay", "unverified")


SOURCE_VERSION = 1


class WaitingRef(NamedTuple):
    trace_id: str
    event_id: str
    drill: bool
    replay: bool

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "WaitingRef":
        payload = row["payload"]
        return cls(
            row["trace_id"],
            str(payload.get("event_id") or ""),
            payload.get("is_drill") is True,
            payload.get("historical_replay") is True,
        )

    def source(self, chains: Mapping[tuple[str, str], dict[str, Any]]) -> OverviewSource:
        return chain_source(chains.get((self.trace_id, self.event_id)), drill=self.drill, replay=self.replay)


@dataclass(slots=True)
class UrgentInbox:
    counts: dict[OverviewSource, int] = field(default_factory=lambda: dict.fromkeys(OVERVIEW_SOURCES, 0))
    field_level: int | None = None
    items: list[dict[str, Any]] = field(default_factory=list)


def overview_source(
    risk: Mapping[str, Any] | None,
    *,
    drill: bool = False,
    replay: bool = False,
) -> OverviewSource:
    risk = risk or {}
    provenance = risk.get("data_provenance") or {}
    if not isinstance(provenance, Mapping):
        provenance = {}
    sources = provenance.get("sources") or []
    if not isinstance(sources, (list, tuple)):
        sources = []
    if replay or any(isinstance(source, str) and source.startswith("replay:") for source in sources):
        return "replay"
    kind = provenance.get("data_kind")
    if drill or provenance.get("is_mock") is True or kind in ("mock", "demo"):
        return "drill"
    if str(risk.get("assessed_by") or "").startswith("assess.mock"):
        return "drill"
    return "field" if kind in ("observed", "derived", "reported") else "unverified"


def chain_source(chain: dict[str, Any] | None, *, drill: bool = False, replay: bool = False) -> OverviewSource:
    chain = chain or {}
    notes = chain.get("stage_notes") or {}
    scope = chain.get("source_scope")
    if scope not in OVERVIEW_SOURCES:
        scope = overview_source(chain.get("risk"))
    if replay or chain.get("replay") or notes.get("data.replay") or scope == "replay":
        return "replay"
    if drill or chain.get("drill") or notes.get("data.drill"):
        return "drill"
    return cast(OverviewSource, scope)
