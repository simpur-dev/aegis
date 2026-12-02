from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aegis.api.deps import get_container
from aegis.api.routers.cases import build_router
from aegis.services.case_scene import CASE_PATH, CurrentVersion, SceneManifest, SceneReceipt, read_scene

CASE_URL = "/api/v1/map/cases/atami-izusan"


def publish_fixture(root: Path, version: str, *, context: bool = False) -> Path:
    publication = root / CASE_PATH
    folder = publication / version
    epochs = ("before", "after", "difference")
    assets = ["preview.webp", "samples/index.json", *(f"{key}/tileset.json" for key in epochs)]
    if context:
        assets.extend(f"{key}/context/tileset.json" for key in epochs)
    for relative in assets:
        file = folder / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"{}")
    manifest = SceneManifest(
        id="atami-izusan",
        version=version,
        event_at="2021-07-03T10:30:00+09:00",
        timezone="Asia/Tokyo",
        bounds=(139.01, 35.01, 139.02, 35.02),
        anchor={"lon": 139.01, "lat": 35.01, "height_m": 100},
        presets=[
            {
                "id": "overview",
                "label": "全景",
                "target": {"lon": 139.01, "lat": 35.01, "height_m": 100},
                "heading": 300,
                "pitch": -50,
                "range_m": 500,
            }
        ],
        epochs={
            key: {
                "label": key,
                "model": f"{key}/tileset.json",
                "context_model": f"{key}/context/tileset.json" if context else None,
            }
            for key in epochs
        },
        profile={
            "label": "沟道",
            "points": [
                {"lon": 139.01, "lat": 35.01, "height_m": 100, "distance_m": 0, "before_m": 70, "after_m": 70},
                {"lon": 139.02, "lat": 35.01, "height_m": 102, "distance_m": 200, "before_m": None, "after_m": 72},
            ],
        },
        rain=None,
        receipt={"dataset_id": "atami-izusan-scene", "version": version},
        preview="preview.webp",
        sample_grid={"url": "samples/index.json"},
        context={
            "label": "GSI DEM",
            "source_url": "https://maps.gsi.go.jp/development/ichiran.html#dem",
            "resolution_m": 5,
            "attribution": "国土地理院",
        }
        if context
        else None,
    )
    receipt = SceneReceipt(
        version=version,
        executed_at="2026-12-01T02:00:00Z",
        originals=[{"file": "survey.zip", "source": "https://source.example/fixture.zip", "sha256": "a" * 64}],
        steps=[{"label": "读取", "tools": ["laspy.open"], "duration_ms": 10}],
    )
    (folder / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    (folder / "receipt.json").write_text(receipt.model_dump_json(), encoding="utf-8")
    (publication / "current.json").write_text(CurrentVersion(version=version).model_dump_json(), encoding="utf-8")
    return folder


def test_case_api_delivers_immutable_derived_assets_only(tmp_path):
    from types import SimpleNamespace

    app = FastAPI()
    app.include_router(build_router())
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(datasets=SimpleNamespace(root=tmp_path))
    with TestClient(app) as client:
        assert client.get(CASE_URL).json()["status"] == "awaiting-publication"
        publish_fixture(tmp_path, "version-a")
        publish_fixture(tmp_path, "version-b", context=True)

        active = client.get(CASE_URL).json()
        assert (active["status"], active["version"]) == ("ready", "version-b")
        assert active["context"]["attribution"] == "国土地理院"
        assert client.head(active["epochs"]["after"]["context_model"]).status_code == 200
        pinned = client.get(CASE_URL, params={"version": "version-a"}).json()
        assert pinned["receipt_ref"]["version"] == "version-a"
        assert pinned["profile"]["points"][1]["before_m"] is None
        assert pinned["epochs"]["after"]["context_model"] is None
        asset = client.head(pinned["epochs"]["after"]["model"])
        assert asset.status_code == 200
        assert "immutable" in asset.headers["cache-control"]
        assert client.get("/case-assets/atami-izusan/version-a/receipt.json").status_code == 404
        assert client.get(CASE_URL, params={"version": "unknown"}).json()["status"] == "missing-version"


def test_case_rejects_incomplete_or_mismatched_version(tmp_path):
    folder = publish_fixture(tmp_path, "version-a")
    (folder / "after" / "tileset.json").unlink()
    with pytest.raises(ValueError, match="缺少已登记的产物"):
        read_scene(tmp_path)
