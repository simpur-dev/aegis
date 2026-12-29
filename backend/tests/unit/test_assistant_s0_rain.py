"""S0 ERA5 audit uses the published two-point archive and its checked-in original."""

import json
import shutil
from pathlib import Path

import pytest
from scripts.assistant_s0_rain import verify_era5

ROOT = Path(__file__).resolve().parents[3]
CASE = Path("backend/data/precip/map_rain/case")


def test_published_era5_archive_matches_original():
    assert verify_era5(ROOT) == {
        "verified": True,
        "version": "196b79d7060b203f3adf",
        "frames": 120,
        "points": 2,
        "readings": 240,
        "zero": 78,
        "missing": 0,
        "rejected": 0,
        "interval_minutes": 60,
        "resolution_deg": 0.25,
        "unit": "mm",
    }


@pytest.fixture
def copy_archive(tmp_path):
    target = tmp_path / CASE
    (target / "originals").mkdir(parents=True)
    product = target / "gyirong-era5.json"
    shutil.copyfile(ROOT / CASE / product.name, product)
    original = json.loads(product.read_bytes())["receipt"]["originals"][0]["file"]
    shutil.copyfile(ROOT / CASE / original, target / original)
    return product, target / original


def test_era5_requires_the_original(tmp_path):
    assert verify_era5(tmp_path) == {"verified": False, "reason": "product_unavailable"}
    (tmp_path / CASE).mkdir(parents=True)
    shutil.copyfile(ROOT / CASE / "gyirong-era5.json", tmp_path / CASE / "gyirong-era5.json")
    assert verify_era5(tmp_path) == {"verified": False, "reason": "original_unavailable"}


def test_era5_detects_same_size_raw_change(tmp_path, copy_archive):
    _, original = copy_archive
    data = original.read_bytes()
    original.write_bytes(data[:-1] + b"!")
    assert verify_era5(tmp_path) == {"verified": False, "reason": "original_mismatch"}


@pytest.mark.parametrize(
    ("keys", "value", "reason"),
    [
        (("receipt", "originals", 0, "file"), "../../private.json", "invalid_provenance"),
        (("receipt", "originals", 0, "source"), "wrong-model", "invalid_provenance"),
        (("receipt", "originals", 0, "sha256"), "private", "invalid_digest"),
        (("receipt", "version"), "wrong", "version_mismatch"),
        (("receipt", "missing"), 1, "quality_mismatch"),
        (("receipt", "rejected"), 1, "quality_mismatch"),
        (("receipt", "steps", 2, "output_sample", "version"), "wrong", "step_mismatch"),
        (("points", 0, "grid_lon"), 0, "recomputed_product_mismatch"),
        (("frames", 99, "values", 0), 9876, "recomputed_product_mismatch"),
        (("frames", 99, "start"), "invalid", "invalid_archive"),
        (("receipt", "actual_frames"), 119, "invalid_archive"),
        (("unit",), "in", "invalid_archive"),
    ],
)
def test_era5_rejects_tampered_evidence(tmp_path, copy_archive, keys, value, reason):
    product, _ = copy_archive
    data = json.loads(product.read_bytes())
    row = data
    for key in keys[:-1]:
        row = row[key]
    row[keys[-1]] = value
    product.write_text(json.dumps(data), encoding="utf-8")
    assert verify_era5(tmp_path) == {"verified": False, "reason": reason}
