"""现场信息台账的内存存储：上报按时间倒序保留，补充按时间正序追加。

有界而不是无界：每条上报都带着链路产物（预警、任务计数），一旦按错误键重复写入，
有界能立刻暴露而不是把内存慢慢吃掉；淘汰从最旧的一条开始，连同它的补充一起清掉。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

from aegis.domain.field_report import MAX_FIELD_REPORT_SUPPLEMENTS, MAX_FIELD_REPORTS, FieldReport, FieldReportSupplement


class FieldReportStore:
    def __init__(self, *, max_reports: int = MAX_FIELD_REPORTS, max_supplements: int = MAX_FIELD_REPORT_SUPPLEMENTS) -> None:
        if max_reports <= 0 or max_supplements <= 0:
            raise ValueError("容量上限必须为正")
        self._max_reports = max_reports
        self._max_supplements = max_supplements
        self._rows: dict[str, FieldReport] = {}
        self._order: deque[str] = deque()
        self._supplements: dict[str, list[FieldReportSupplement]] = {}

    def upsert(self, report: FieldReport) -> None:
        if report.report_id not in self._rows:
            while len(self._rows) >= self._max_reports and self._order:
                oldest = self._order.popleft()
                self._rows.pop(oldest, None)
                self._supplements.pop(oldest, None)
            self._order.append(report.report_id)
        self._rows[report.report_id] = report

    def get(self, report_id: str) -> FieldReport | None:
        return self._rows.get(report_id)

    def list_reports(self, *, limit: int = 50, region_code: str | None = None) -> list[FieldReport]:
        if limit <= 0:
            raise ValueError("limit 必须为正")
        rows = [row for row in self._rows.values() if region_code is None or row.region_code == region_code]
        rows.sort(key=lambda row: (row.created_at, row.report_id), reverse=True)
        return rows[:limit]

    def add_supplement(self, supplement: FieldReportSupplement) -> None:
        if supplement.report_id not in self._rows:
            raise LookupError(supplement.report_id)
        current = self._supplements.setdefault(supplement.report_id, [])
        if any(item.supplement_id == supplement.supplement_id for item in current):
            return
        if len(current) >= self._max_supplements:
            raise ValueError(f"单条上报的补充上限为 {self._max_supplements} 条")
        current.append(supplement)

    def list_supplements(self, report_id: str) -> list[FieldReportSupplement]:
        rows = list(self._supplements.get(report_id, ()))
        rows.sort(key=lambda row: (row.created_at, row.supplement_id))
        return rows

    def supplement_map(self, report_ids: Sequence[str]) -> dict[str, list[FieldReportSupplement]]:
        result: dict[str, list[FieldReportSupplement]] = {}
        for report_id in dict.fromkeys(report_ids):
            rows = self.list_supplements(report_id)
            if rows:
                result[report_id] = rows
        return result

    @property
    def size(self) -> int:
        return len(self._rows)
