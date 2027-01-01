"""Verify that the real, versioned archive cannot be mistaken for live county readings."""

import csv
import shutil
from decimal import Decimal
from pathlib import Path

from aegis.services.overview_regions import region_directory

ROOT = Path(__file__).resolve().parents[2] / "data" / "precip"


def test_real_archive_matches_every_daily_record_and_uses_provenance() -> None:
    result = region_directory(ROOT)
    assert len(result.counties) == 36
    assert result.archive_available
    counties = {c.name: c for c in result.counties}
    assert counties["波密县"].archive is None
    assert counties["南木林县"].code_conflict and counties["南木林县"].archive is None
    assert counties["江达县"].code_conflict and counties["江达县"].archive is None
    with (ROOT / "station_daily.csv").open(encoding="utf8") as stream:
        daily = list(csv.DictReader(stream))
    days = 0
    for name, key in [("定结县", "PR-540221-01"), ("八宿县", "PR-540321-01"), ("巴宜区", "PR-540121-01")]:
        site = counties[name].archive
        assert site is not None and site.station_id == key
        for month in site.months:
            rows = [row for row in daily if row["station_id"] == key and row["date"][:7] == month.month]
            assert month.days == month.expected == len(rows)
            assert Decimal(str(month.mm)) == sum(Decimal(row["precip_mm"]) for row in rows)
            days += len(rows)
    assert days == len(daily) == 3288


def test_missing_days_never_count_as_zero_duplicate_sample_hides_archive_only(tmp_path: Path) -> None:
    for name in ("county_points.json", "stations.csv", "stations.provenance.jsonl", "station_daily.csv"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    path = tmp_path / "station_daily.csv"
    rows = path.read_text(encoding="utf8").splitlines()
    rows[1] = rows[1].rsplit(",", 1)[0] + ","
    path.write_text("\n".join(rows), encoding="utf8")
    bay = next(c for c in region_directory(tmp_path).counties if c.name == "巴宜区")
    assert bay.archive and bay.archive.months[0].mm is None and bay.archive.months[0].days == 30
    path.write_text("\n".join([*rows, rows[2]]), encoding="utf8")
    broken = region_directory(tmp_path)
    assert len(broken.counties) == 36 and not broken.archive_available
    assert not any(c.archive for c in broken.counties)
