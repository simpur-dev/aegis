"""Read-only ERA5 evidence for the S0 baseline. Never fetch or republish data."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from aegis.services.case_rain import CASE_RAIN_DIR, CaseRainProduct

if __package__:
    from .derive_gyirong_case_rain import SOURCE_STEP_VERSION, era5_points, era5_url
else:  # Running python backend/scripts/assistant_s0.py from the repository root.
    from derive_gyirong_case_rain import SOURCE_STEP_VERSION, era5_points, era5_url


def _failure(reason: str) -> dict[str, Any]:
    return {"verified": False, "reason": reason}


def verify_era5(root: Path) -> dict[str, Any]:
    """Recompute hourly values from the archived response and check the published receipt."""
    try:
        root = root.resolve()
        base = root / "backend/data/precip" / CASE_RAIN_DIR
        path = base / "gyirong-era5.json"
        if path.resolve() != path or not path.is_file():
            return _failure("product_unavailable")
        product = CaseRainProduct.model_validate_json(path.read_bytes())
        receipt = product.receipt
        if product.dataset_id != "gyirong-era5" or product.source != "Open-Meteo ERA5" or len(receipt.originals) != 1:
            return _failure("invalid_provenance")

        # Derive the only allowed filename from the digest. Never follow an arbitrary receipt path.
        original = receipt.originals[0]
        digest = original.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return _failure("invalid_digest")
        relative = f"originals/era5-{digest}.json"
        if original.get("file") != relative or original.get("source") != era5_url():
            return _failure("invalid_provenance")
        raw_path = base / relative
        if raw_path.resolve() != raw_path or not raw_path.is_file():
            return _failure("original_unavailable")
        raw = raw_path.read_bytes()
        if len(raw) != original.get("bytes") or sha256(raw).hexdigest() != digest:
            return _failure("original_mismatch")

        key = [SOURCE_STEP_VERSION, product.dataset_id, receipt.originals]
        version = sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:20]
        if receipt.version != version:
            return _failure("version_mismatch")
        derived = era5_points(raw)
        points, frames = derived["points"], derived["frames"]
        if [point.model_dump() for point in product.points] != points or [frame.model_dump() for frame in product.frames] != frames:
            return _failure("recomputed_product_mismatch")
        values = [v for frame in frames for v in frame["values"]]
        missing = values.count(None)
        if missing == len(values) or missing != receipt.missing or derived["rejected"] != receipt.rejected:
            return _failure("quality_mismatch")
        if [step.get("output_sample") for step in receipt.steps] != [
            original,
            {"points": points, "frame": frames[0]},
            {"frames": len(frames), "missing": missing, "version": version},
        ]:
            return _failure("step_mismatch")
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
        # Never leak a path, validation input or response body into the portable report.
        return _failure("invalid_archive")
    return {
        "verified": True,
        "version": version,
        "frames": len(frames),
        "points": len(points),
        "readings": len(values),
        "zero": values.count(0),
        "missing": missing,
        "rejected": receipt.rejected,
        "interval_minutes": product.interval_minutes,
        "resolution_deg": product.resolution_deg,
        "unit": product.unit,
    }
