"""Bounded, version-pinned precipitation reads shared by the assistant and workbench."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from aegis.integrations.dataset_catalog import digest


class RainWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    dataset: Literal["precip-hourly", "precip-daily", "precip-grid"]
    region: str = Field(pattern=r"^\d{6}$")
    end: AwareDatetime
    count: int = Field(ge=1, le=72, default=1)
    row: int | None = Field(default=None, ge=1, le=1000)
    column: int | None = Field(default=None, ge=1, le=1000)

    @property
    def hourly(self) -> bool:
        return self.dataset == "precip-hourly"

    @property
    def interval(self) -> timedelta:
        return timedelta(hours=1 if self.hourly else 24)

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.dataset == "precip-grid":
            if self.region != "540234" or not self.row or not self.column:
                raise ValueError("吉隆格网须指定行列")
        elif self.row is not None or self.column is not None:
            raise ValueError("县域代表点不能指定格网")
        utc = self.end.astimezone(UTC)
        if not 1900 <= utc.year <= 2100 or utc.minute or utc.second or utc.microsecond:
            raise ValueError("请用完整整点")
        if not self.hourly and (utc.hour != 12 or self.count > 31):
            raise ValueError("日累计按北京时间 20 时截止，最多 31 天")
        return self


class EvidenceMismatch(ValueError):
    """Do not fall back to another batch or dataset."""


def _value(raw: Any) -> float | None:
    if raw is None:
        return None
    if type(raw) not in (int, float) or not math.isfinite(raw) or raw < 0:
        raise EvidenceMismatch("降水读数非法")
    return float(raw)


def point(window: RainWindow, record: dict, end: datetime) -> dict:
    """Use the selected grid cell, never the frame's precomputed maximum."""
    stamp = end.astimezone(UTC)
    aggregation, zone = ("1h", "UTC") if window.hourly else ("24h", "Asia/Shanghai")
    if (record["aggregation"], record["timezone"], record["unit"], record["region_code"]) != (aggregation, zone, "mm", window.region):
        raise EvidenceMismatch("累计口径、单位、时区或区划不匹配")
    if datetime.fromisoformat(record["occurred_at"]) != stamp or record["original_id"] != record["record_id"]:
        raise EvidenceMismatch("记录的时间或编号不匹配")
    original = record["original"]
    sample = {"record_id": record["record_id"], "file": record["file"], "ordinal": record["row"]}
    day = stamp.date().isoformat()
    if window.dataset == "precip-grid":
        lats, lons, values = original["grid"]["lats"], original["grid"]["lons"], original["values"]
        row, col = window.row, window.column
        if not row or not col or row > len(lats) or col > len(lons) or len(values) != len(lats) * len(lons):
            raise EvidenceMismatch("格网行列超出原始覆盖范围")
        if original["end"] != day or record["record_id"] != "gyirong-grid:" + day:
            raise EvidenceMismatch("格网日期不匹配")
        value = _value(values[(row - 1) * len(lons) + col - 1])
        sample.update(latitude=lats[row - 1], longitude=lons[col - 1])
    else:
        raw = original["precip_mm_h" if window.hourly else "precip_mm"]
        value = _value(record["value"])
        source = None if raw in (None, "", "NA", "missing") else float(raw)
        label = original["datetime_utc" if window.hourly else "date"]
        if (
            original["region_code"] != window.region
            or record["record_id"] != f"{original['station_id']}:{label}"
            or (datetime.fromisoformat(label) != stamp if window.hourly else label != day)
            or value != source
            or record["quality"] != ("missing" if value is None else "ok")
        ):
            raise EvidenceMismatch("原始记录和规范化读数不匹配")
    return {**sample, "end": stamp.isoformat(), "value": value, "quality": "missing" if value is None else "ok"}


def assemble(window: RainWindow, job: dict, rows: list) -> dict:
    version = job["version"]
    if not re.fullmatch("[a-f0-9]{20,24}", version) or job["result_version"] != version:
        raise EvidenceMismatch("批次版本不一致")
    steps = [{k: s.get(k) for k in ("id", "tool", "kept", "rejected")} for s in job["steps"]]
    if not steps or not all(s["tool"] for s in steps):
        raise EvidenceMismatch("原始处理步骤缺失")
    end = window.end.astimezone(UTC)
    start = end - window.interval * window.count
    slots = {start + (i + 1) * window.interval for i in range(window.count)}
    samples = []
    for r in rows:
        when = r["occurred_at"]
        if when not in slots or r["record_id"] != r["record"]["record_id"]:
            raise EvidenceMismatch("时段内存在多条同刻记录或编号冲突")
        slots.remove(when)
        samples.append(point(window, r["record"], when))
    numbers = [s["value"] for s in samples if s["value"] is not None]
    missing = len(samples) - len(numbers)
    status = "empty" if not samples else "gap" if slots else "missing" if missing else "ok"
    # Only complete, identically aggregated periods support a cumulative value.
    result = {
        "window": window.model_dump(mode="json"),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "unit": "mm",
        "aggregation": "1h" if window.hourly else "24h",
        "timezone": "UTC" if window.hourly else "Asia/Shanghai",
        "dataset_id": window.dataset,
        "version": version,
        "batch_id": str(job["batch"]),
        "operation": job["operation"],
        "steps": steps,
        "samples": samples,
        "valid": len(numbers),
        "missing": missing,
        "absent": len(slots),
        "state": status,
        "value": round(math.fsum(numbers), 8) if status == "ok" else None,
    }
    return {**result, "fingerprint": digest(result)}


async def read_window(conn: Any, window: RainWindow, *, version: str | None = None, batch: UUID | None = None) -> dict:
    if (version is None) != (batch is None):
        raise EvidenceMismatch("版本与批次必须同时指定")
    # First read pins the version and the job which actually materialized its rows.
    # A later link may target an inactive version. Never silently pick today's active one.
    job = await conn.fetchrow(
        """SELECT v.version,v.created_by AS batch,j.operation,j.steps,j.result->>'version' AS result_version
           FROM dataset_versions v JOIN dataset_jobs j ON j.id=v.created_by AND j.dataset_id=v.dataset_id
           WHERE v.dataset_id=$1 AND NOT v.research_only AND j.status='succeeded' AND j.operation IN ('import','clean')
           AND v.version=COALESCE($2::text,(SELECT version FROM dataset_active WHERE dataset_id=$1))
           AND ($3::uuid IS NULL OR v.created_by=$3)""",
        window.dataset,
        version,
        batch,
    )
    if not job:
        if version:
            raise EvidenceMismatch("原版本或批次不可核实")
        return {"state": "not_imported", "dataset_id": window.dataset}
    rows = await conn.fetch(
        """SELECT occurred_at,record_id,record FROM dataset_records
           WHERE dataset_id=$1 AND version=$2 AND region_code=$3
           AND occurred_at>$4 AND occurred_at<=$5 ORDER BY occurred_at,record_id LIMIT $6""",
        window.dataset,
        job["version"],
        window.region,
        window.end - window.interval * window.count,
        window.end,
        window.count + 1,
    )
    try:
        return assemble(window, dict(job), rows)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, IndexError) as exc:
        raise EvidenceMismatch("降水记录、质量或原批次未通过核验") from exc
