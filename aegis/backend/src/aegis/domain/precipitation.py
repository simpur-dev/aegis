"""Shared Open-Meteo hourly precipitation conventions."""

from datetime import UTC, datetime

MAX_HOURLY_MM = 300.0


def parse_openmeteo_hour(raw: str) -> datetime | None:
    """Naive hourly timestamps in the UTC export use UTC."""
    try:
        moment = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
