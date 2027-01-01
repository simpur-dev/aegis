"""Regional lookup for duty staff. Archived samples never enter the telemetry/alert pipeline."""

from __future__ import annotations

import calendar
import csv
import json
import math
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field

_ROOT = Path(__file__).resolve().parents[3] / "data" / "precip"
_FILES = ("county_points.json", "stations.csv", "stations.provenance.jsonl", "station_daily.csv")


class RainMonth(BaseModel):
    month: str
    days: int
    expected: int
    mm: float | None


class ArchivedRain(BaseModel):
    station_id: str
    latitude: float
    longitude: float
    months: list[RainMonth]
    source: str = "CHM_PRE V2.1.1"
    dataset: str = "precip-daily"


class County(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")
    name: str = Field(min_length=1, max_length=40)
    prefecture: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    archive: ArchivedRain | None = None
    code_conflict: bool = False


class RegionDirectory(BaseModel):
    counties: list[County]
    source: str
    as_of: date
    archive_available: bool


def _attach_history(root: Path, counties: dict[str, County]) -> None:
    # The PR codes predate this administrative directory. In particular PR-540221
    # is Dinggye, whereas administrative code 540221 is Namling. Never join on code.
    links = [json.loads(line) for line in (root / _FILES[2]).read_text(encoding="utf-8").splitlines() if line.strip()]
    names = {row["station_id"]: row["county"] for row in links}
    if len(names) != len(links):
        raise ValueError("duplicate archive reference")
    sites: dict[str, tuple[County, float, float]] = {}
    with (root / _FILES[1]).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["station_id"]
            name = names[key]
            candidates = [c for c in counties.values() if c.name == name]
            if len(candidates) != 1 or not row["name_zh"].startswith(name) or key in sites:
                raise ValueError("ambiguous archive reference")
            county = candidates[0]
            if row["region_code"] in counties and row["region_code"] != county.code:
                counties[row["region_code"]].code_conflict = True
            lat, lon = float(row["latitude"]), float(row["longitude"])
            if not (abs(county.latitude - lat) < 0.05 and abs(county.longitude - lon) < 0.05):
                raise ValueError("archive reference location mismatch")
            sites[key] = (county, lat, lon)

    series: dict[str, dict[date, float | None]] = {key: {} for key in sites}
    with (root / _FILES[3]).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["station_id"]
            _, lat, lon = sites[key]
            day = date.fromisoformat(row["date"])
            if day in series[key] or not (
                math.isclose(float(row["latitude"]), lat, abs_tol=1e-5) and math.isclose(float(row["longitude"]), lon, abs_tol=1e-5)
            ):
                raise ValueError("duplicate or displaced archive sample")
            raw = row["precip_mm"].strip()
            value = float(raw) if raw else None
            series[key][day] = value if value is not None and math.isfinite(value) and value >= 0 else None

    for key, readings in series.items():
        if not readings:
            raise ValueError("empty archive series")
        county, lat, lon = sites[key]
        if county.archive is not None:
            raise ValueError("multiple references for a single county")
        months = []
        # Keep the most recent three archived years bounded even if a date is malformed.
        end = max(readings).year
        for year in range(max(min(readings).year, end - 2), end + 1):
            for month in range(1, 13):
                expected = calendar.monthrange(year, month)[1]
                samples = [readings.get(date(year, month, d)) for d in range(1, expected + 1)]
                good = [value for value in samples if value is not None]
                months.append(
                    RainMonth(
                        month=f"{year:04d}-{month:02d}",
                        days=len(good),
                        expected=expected,
                        mm=round(math.fsum(good), 2) if len(good) == expected else None,
                    )
                )
        county.archive = ArchivedRain(station_id=key, latitude=lat, longitude=lon, months=months)


@lru_cache(maxsize=2)
def _read(root: Path, _versions: tuple[int | None, ...]) -> RegionDirectory:
    raw = json.loads((root / _FILES[0]).read_bytes())
    counties = {
        row["adcode"]: County(
            code=row["adcode"],
            name=row["name"],
            prefecture=row["prefecture"],
            latitude=row["latitude"],
            longitude=row["longitude"],
        )
        for row in raw["points"]
    }
    if len(counties) != len(raw["points"]) or raw["point_kind"] != "administrative_center":
        raise ValueError("invalid county directory")
    try:
        _attach_history(root, counties)
        available = True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error):
        available = False
        for county in counties.values():
            county.archive = None
    if not available:
        # Even without the optional files, these two labels are known legacy aliases.
        for county in counties.values():
            county.code_conflict = county.code in {"540221", "540321"} or county.code_conflict
    return RegionDirectory(
        counties=list(counties.values()), source=raw["source_name"], as_of=raw["fetched_at"], archive_available=available
    )


def region_directory(root: Path = _ROOT) -> RegionDirectory:
    versions = tuple(path.stat().st_mtime_ns if path.is_file() else None for path in (root / name for name in _FILES))
    return _read(root, versions)
