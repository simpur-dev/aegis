"""Immutable, published reconstruction products for the Atami Izusan case."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CASE_ID = "atami-izusan"
DATASET_ID = "atami-izusan-scene"
CASE_PATH = Path("backend/data/cases") / CASE_ID
VERSION_PATTERN = r"^[a-z0-9][a-z0-9.-]{0,63}$"
SceneVersion = Annotated[str, Field(pattern=VERSION_PATTERN)]
HTTPS = Annotated[str, Field(pattern=r"^https://")]


class CasePoint(BaseModel):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    height_m: float


class CameraPreset(BaseModel):
    id: Literal["overview", "source", "channel", "coast"]
    label: str
    target: CasePoint
    heading: float
    pitch: float
    range_m: float = Field(gt=0)


class Epoch(BaseModel):
    label: str
    captured_at: str | None = None
    model: str
    context_model: str | None = None


class TerrainContext(BaseModel):
    label: str
    source_url: HTTPS
    resolution_m: float = Field(gt=0)
    attribution: str


class ProfilePoint(BaseModel):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    distance_m: float = Field(ge=0)
    height_m: float
    before_m: float | None
    after_m: float | None


class Profile(BaseModel):
    label: str
    points: list[ProfilePoint] = Field(min_length=2)


class RainSample(BaseModel):
    at: datetime
    start: datetime
    amount_mm: float | None = Field(ge=0)
    raw: str
    source_url: HTTPS


class RainSeries(BaseModel):
    station: str
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)
    source_url: HTTPS
    interval_minutes: int = Field(gt=0)
    samples: list[RainSample]


class GridReference(BaseModel):
    url: str


class ReceiptReference(BaseModel):
    dataset_id: Literal["atami-izusan-scene"]
    version: SceneVersion


class SceneOriginal(BaseModel):
    model_config = ConfigDict(extra="allow")

    file: str
    source: HTTPS
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SceneStep(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: str
    tools: list[str] = Field(min_length=1)
    duration_ms: float = Field(ge=0)
    input_sample: Any = None
    output_sample: Any = None


class SceneReceipt(BaseModel):
    model_config = ConfigDict(extra="allow")

    version: SceneVersion
    executed_at: datetime
    originals: list[SceneOriginal] = Field(min_length=1)
    steps: list[SceneStep] = Field(min_length=1)


class SceneManifest(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)

    id: Literal["atami-izusan"]
    version: SceneVersion
    event_at: datetime
    timezone: Literal["Asia/Tokyo"]
    bounds: tuple[float, float, float, float]
    anchor: CasePoint
    presets: list[CameraPreset] = Field(min_length=1)
    epochs: dict[Literal["before", "after", "difference"], Epoch]
    profile: Profile
    rain: RainSeries | None
    receipt: ReceiptReference
    preview: str
    sample_grid: GridReference
    context: TerrainContext | None = None

    @model_validator(mode="after")
    def check_links(self) -> "SceneManifest":
        if self.receipt.version != self.version or self.event_at.utcoffset() is None:
            raise ValueError("场景和回执版本必须相同，事件时间必须包含时区")
        if set(self.epochs) != {"before", "after", "difference"} or any(
            item.model != f"{key}/tileset.json" for key, item in self.epochs.items()
        ):
            raise ValueError("场景必须声明完整的三组本地瓦片")
        if self.preview != "preview.webp" or self.sample_grid.url != "samples/index.json":
            raise ValueError("场景引用超出了已发布产物范围")
        if any(
            epoch.context_model and (self.context is None or epoch.context_model != f"{key}/context/tileset.json")
            for key, epoch in self.epochs.items()
        ):
            raise ValueError("参考地形必须有来源且引用本期瓦片")
        west, south, east, north = self.bounds
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
            raise ValueError("场景范围无效")
        if any(a.distance_m >= b.distance_m for a, b in zip(self.profile.points, self.profile.points[1:], strict=False)):
            raise ValueError("剖面节点距离必须递增")
        return self

    def response(self) -> "SceneManifest":
        base = f"/case-assets/{self.id}/{self.version}/"
        return self.model_copy(
            update={
                "preview": base + self.preview,
                "sample_grid": self.sample_grid.model_copy(update={"url": base + self.sample_grid.url}),
                "epochs": {
                    key: epoch.model_copy(
                        update={
                            "model": base + epoch.model,
                            "context_model": base + epoch.context_model if epoch.context_model else None,
                        }
                    )
                    for key, epoch in self.epochs.items()
                },
            }
        )


class CurrentVersion(BaseModel):
    version: SceneVersion


def read_scene(root: Path, version: str | None = None) -> tuple[Path, SceneManifest, SceneReceipt]:
    """Check that the immutable manifest and its public references agree."""
    directory = (root / CASE_PATH).resolve()
    if version is None:
        version = CurrentVersion.model_validate_json((directory / "current.json").read_bytes()).version
    else:
        version = CurrentVersion(version=version).version
    revision = (directory / version).resolve()
    if revision.parent != directory:
        raise FileNotFoundError("场景版本不可用")
    manifest = SceneManifest.model_validate_json((revision / "manifest.json").read_bytes())
    receipt = SceneReceipt.model_validate_json((revision / "receipt.json").read_bytes())
    if manifest.version != version or receipt.version != version:
        raise ValueError("场景产物目录与回执的版本不一致")
    required = [manifest.preview, manifest.sample_grid.url, *(epoch.model for epoch in manifest.epochs.values())]
    required.extend(epoch.context_model for epoch in manifest.epochs.values() if epoch.context_model)
    for relative in required:
        asset = (revision / relative).resolve()
        if not asset.is_relative_to(revision) or not asset.is_file():
            raise ValueError("场景版本缺少已登记的产物")
    return revision, manifest, receipt
