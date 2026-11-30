"""Versioned precipitation snapshots for the Gyirong case map."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from math import isfinite
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from aegis.config import Settings
from aegis.services.map_weather import RainFrame, RainGrid, RainPoint, _data_root

CASE_EVENT = datetime(2026, 8, 26, 2, 30, tzinfo=UTC)
CASE_START = datetime(2026, 8, 23, 16, tzinfo=UTC)
CASE_END = datetime(2026, 8, 28, 16, tzinfo=UTC)
CASE_RAIN_DIR = Path("map_rain/case")
CaseProductId = Literal["gyirong-imerg", "gyirong-era5"]


class CaseRainPoint(RainPoint):
    grid_lon: float
    grid_lat: float


class CaseRainFrame(RainFrame):
    start: str
    source_record: str


class CaseRainReceipt(BaseModel):
    version: str
    executed_at: datetime
    expected_frames: int
    actual_frames: int
    missing: int
    rejected: int
    originals: list[dict[str, Any]]
    steps: list[dict[str, Any]]


class CaseRainProduct(BaseModel):
    dataset_id: CaseProductId
    source: str
    source_url: str
    resolution_deg: float
    interval_minutes: Literal[30, 60]
    unit: Literal["mm"] = "mm"
    grid: RainGrid | None = None
    points: list[CaseRainPoint] = Field(default_factory=list)
    frames: list[CaseRainFrame]
    receipt: CaseRainReceipt

    @model_validator(mode="after")
    def validate_snapshot(self) -> CaseRainProduct:
        width = len(self.grid.lats) * len(self.grid.lons) if self.grid else len(self.points)
        period = timedelta(minutes=self.interval_minutes)
        expected = (CASE_END - CASE_START) // period
        if not width or len(self.frames) != expected or self.receipt.actual_frames != expected or self.receipt.expected_frames != expected:
            raise ValueError("同期降水的预期帧数与产物不一致")
        if (self.dataset_id == "gyirong-imerg") != (self.grid is not None):
            raise ValueError("同期降水产物与数据类型不一致")
        if (self.interval_minutes, self.resolution_deg) != ((30, 0.1) if self.grid else (60, 0.25)):
            raise ValueError("同期降水分辨率或时间口径无效")
        for index, frame in enumerate(self.frames):
            if (
                datetime.fromisoformat(frame.start) != CASE_START + index * period
                or datetime.fromisoformat(frame.end) != CASE_START + (index + 1) * period
                or len(frame.values) != width
            ):
                raise ValueError("同期降水时间轴或矩阵维度无效")
            if any(value is not None and (not isfinite(value) or value < 0) for value in frame.values):
                raise ValueError("同期降水含未清洗的读数")
        return self


class CaseRainStatus(BaseModel):
    status: Literal["available", "unavailable"]
    reason: str | None = None
    product: CaseRainProduct | None = None


class CaseRainArchive(BaseModel):
    event_at: datetime = CASE_EVENT
    start: datetime = CASE_START
    end: datetime = CASE_END
    imerg: CaseRainStatus
    era5: CaseRainStatus


@lru_cache(maxsize=4)
def read_case_product(path: Path, _mtime_ns: int) -> CaseRainProduct:
    return CaseRainProduct.model_validate_json(path.read_bytes())


def _status(root: Path, dataset_id: CaseProductId) -> CaseRainStatus:
    path = root / CASE_RAIN_DIR / f"{dataset_id}.json"
    try:
        product = read_case_product(path, path.stat().st_mtime_ns)
        if product.dataset_id != dataset_id:
            raise ValueError("数据集标识不符")
    except FileNotFoundError:
        reason = "同期 IMERG 格网尚未导入，获取原件需要 Earthdata 授权。" if dataset_id == "gyirong-imerg" else "同期 ERA5 点位尚未导入。"
        return CaseRainStatus(status="unavailable", reason=reason)
    except (ValueError, OSError):
        return CaseRainStatus(status="unavailable", reason="同期降水产物读取或校验失败。")
    return CaseRainStatus(status="available", product=product)


def case_rain(settings: Settings) -> CaseRainArchive:
    root = _data_root(settings)
    return CaseRainArchive(imerg=_status(root, "gyirong-imerg"), era5=_status(root, "gyirong-era5"))
