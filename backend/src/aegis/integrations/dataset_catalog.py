"""Registered inputs and reproducible transformations for the data workbench."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from statistics import fmean
from time import perf_counter
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[4]
PRECIP = "backend/data/precip"
EXTERNAL = {
    "nasa-glc": ("NASA 全球滑坡目录", "中国及西藏子集 · 2016 年前"),
    "glof-db": ("全球冰湖溃决事件", "全球 · 含青藏高原事件"),
    "pangaea-debris-flow-magnitude": ("全球泥石流规模资料", "全球 · 历史事件"),
    "sciencedb-tibet-road-geohazard-2022": ("西藏道路地质灾害普查", "西藏道路沿线 · 2022"),
    "tpdc-himalaya-geohazard-2006-2009": ("喜马拉雅山地灾害调查", "喜马拉雅沿线 · 2006–2009"),
    "zenodo-himalaya-landslide-inventories": ("喜马拉雅大型滑坡清单", "东喜马拉雅及全球对照"),
    "zenodo-parlung-zangbo-glacial-lakes": ("帕隆藏布冰湖清单", "帕隆藏布流域 · 2020 与 2025"),
}
RESEARCH_ONLY = {"sciencedb-tibet-road-geohazard-2022", "tpdc-himalaya-geohazard-2006-2009"}

Step = dict[str, Any]
Record = dict[str, Any]
Emit = Callable[[Step], None]


class DatasetError(ValueError):
    pass


ToolName = Literal["event-filter", "rain-filter", "rain-summary", "station-check", "schema-check"]
TOOLS: dict[str, tuple[ToolName, ...]] = {
    "event": ("event-filter",),
    "daily": ("rain-filter", "rain-summary"),
    "hourly": ("rain-filter", "rain-summary"),
    "grid": ("rain-filter",),
    "station": ("station-check",),
    "knowledge": ("schema-check",),
}
QUALITY_FUNCTIONS = {
    "event": "EnvelopeRecord.model_validate",
    "daily": "csv.DictReader · date.fromisoformat · math.isfinite",
    "hourly": "csv.DictReader · datetime.fromisoformat · math.isfinite",
    "grid": "json.loads · 格网维度校验",
    "station": "csv.DictReader · WGS84 坐标校验",
    "knowledge": "HazardCase.model_validate · doc_from_case",
}


class ToolRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[0-9a-f]{20}$")
    tool: ToolName
    source: str | None = Field(default=None, max_length=500)
    region_code: str | None = Field(default=None, pattern=r"^[0-9A-Z]{6,24}$")
    date_from: date | None = None
    date_to: date | None = None
    missing: Literal["keep", "drop"] = "keep"
    deduplicate: bool = True

    @model_validator(mode="after")
    def check_parameters(self) -> ToolRun:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("开始日期必须早于或等于结束日期")
        if self.tool in {"station-check", "schema-check"} and (self.date_from or self.date_to):
            raise ValueError("此工具不支持日期筛选")
        if self.region_code and self.tool in {"event-filter", "schema-check"}:
            raise ValueError("此工具不支持区划筛选")
        if self.tool == "rain-summary" and not self.deduplicate:
            raise ValueError("降水统计必须先去重")
        return self


class CleanSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    years: list[int] = Field(default_factory=list, max_length=6)
    region_code: str | None = Field(default=None, pattern=r"^[0-9A-Z]{6,24}$")


def selected_originals(asset: Asset, selection: CleanSelection) -> tuple[str, ...]:
    if not selection.years and not selection.region_code:
        return asset.raw_paths
    if asset.kind not in {"daily", "grid"} or (selection.region_code and asset.kind != "daily"):
        raise DatasetError("此清洗工具不支持所选参数")
    by_year = {int(Path(path).stem[-4:]): path for path in asset.raw_paths}
    if any(year not in by_year for year in selection.years):
        raise DatasetError("所选年份未登记降水原件")
    return tuple(by_year[year] for year in sorted(set(selection.years))) if selection.years else asset.raw_paths


def tool_recipe(kind: str, tool: ToolName, run: ToolRun | None = None) -> list[Record]:
    """Display the same tool phases before execution and in the measured receipt."""
    csv_input = kind in {"daily", "hourly", "station"}
    checks: list[tuple[str, str]] = [("AEGIS · dataset_catalog", "normalize")]
    if kind == "event":
        checks.append(("Pydantic", "EnvelopeRecord.model_validate"))
    elif kind == "knowledge":
        checks.extend([("Pydantic", "HazardCase.model_validate"), ("AEGIS · retrieval.corpus", "doc_from_case")])
    elif kind in {"daily", "hourly", "grid"}:
        checks.extend([("datetime", "datetime.fromisoformat"), ("math", "math.isfinite")])
        if kind != "hourly":
            checks.extend([("datetime", "date.fromisoformat"), ("zoneinfo", "ZoneInfo")])
    filters = [("AEGIS · dataset_catalog", "_outcome")]
    if kind in {"event", "daily", "hourly", "grid"} and (run is None or run.date_from or run.date_to):
        filters.append(("datetime", "date.fromisoformat"))
    if run is None or run.deduplicate:
        filters.append(("Python 内置", "set"))
    summary = (
        [("AEGIS · dataset_catalog", "_rain_summary"), ("math", "fsum"), ("statistics", "fmean"), ("Python 内置", "max")]
        if tool == "rain-summary"
        else [("AEGIS · dataset_catalog", "_export_row")]
    )
    phases = (
        ("verify", "校验输入文件", [("pathlib", "Path.read_bytes"), ("hashlib", "sha256")], "校验文件字节数和 SHA-256。"),
        (
            "read",
            "解析文件内容",
            [("csv", "DictReader")] if csv_input else [("json", "loads")],
            "逐条读取登记产物。" if csv_input or kind == "event" else "读取已登记的 JSON 产物。",
        ),
        ("quality", "校验并统一字段", checks, "检查格式、坐标或物理值，保留质量标记。"),
        ("filter", "应用筛选参数", filters, "按所选条件保留记录。日期解析和去重在选中对应参数时运行。"),
        (
            "summary",
            "按站点统计" if tool == "rain-summary" else "生成处理结果",
            summary,
            "计算有效记录的合计、最大值与平均值。" if tool == "rain-summary" else "整理输出列，并带回原文件名与行号。",
        ),
    )
    conditions = {"date.fromisoformat": "date", "set": "deduplicate"}
    return [
        {
            "id": key,
            "label": title,
            "functions": [{"library": lib, "name": fn, "condition": conditions.get(fn) if key == "filter" else None} for lib, fn in calls],
            "purpose": purpose,
        }
        for key, title, calls, purpose in phases
    ]


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Asset:
    id: str
    title: str
    group: str
    coverage: str
    kind: str
    source: dict[str, Any]
    license: dict[str, Any]
    files: tuple[dict[str, Any], ...] = ()
    recipe: str = ""
    raw_paths: tuple[str, ...] = ()
    research_only: bool = False
    notes: tuple[str, ...] = ()

    @property
    def version(self) -> str:
        identity = [(item["path"], item.get("sha256"), item["role"]) for item in self.files]
        return digest({"files": identity, "license": self.license, "source": self.source})[:20] if self.files else "runtime"

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "group": self.group,
            "coverage": self.coverage,
            "kind": self.kind,
            "source": self.source,
            "license": self.license,
            "files": list(self.files),
            "version": self.version,
            "recipe": self.recipe,
            "research_only": self.research_only,
            "notes": list(self.notes),
            "raw_paths": list(self.raw_paths),
            "tools": list(TOOLS.get(self.kind, ())) if self.files else [],
            "tool_recipes": {tool: tool_recipe(self.kind, tool) for tool in TOOLS.get(self.kind, ())} if self.files else {},
        }

    def operations(self, research: bool) -> list[str]:
        if not self.files or self.kind in {"case-rain", "case-scene"} or (self.research_only and not research):
            return []
        return (
            ["validate", "import"]
            + (["clean"] if self.raw_paths else [])
            + (["index"] if self.kind in {"event", "knowledge"} and not self.research_only else [])
            + (["replay"] if self.kind in {"daily", "hourly"} or self.id == "nasa-glc" else [])
        )


def _file(root: Path, path: str, role: str = "normalized") -> dict[str, Any]:
    location = root / path
    try:
        return {"path": path, "role": role, "present": True, "bytes": location.stat().st_size, "sha256": sha(location)}
    except OSError:
        return {"path": path, "role": role, "present": False}


def _external_manifest(root: Path, base: str, dataset_id: str) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    entry = json.loads((root / base / "manifest.json").read_text(encoding="utf-8"))["datasets"][0]
    if entry["id"] != dataset_id or not isinstance(entry["license"], dict) or not isinstance(entry["source"], dict):
        raise DatasetError("数据集标识、许可或来源不符合清单契约")
    files = []
    for rel, meta in entry["files"].items():
        path = PurePosixPath(rel)
        if len(path.parts) < 2 or path.parts[0] not in {"raw", "normalized"} or ".." in path.parts or "\\" in rel or ":" in rel:
            raise DatasetError("产物清单包含无效的本地路径")
        files.append({**meta, "path": f"{base}/{rel}", "role": path.parts[0], "present": (root / base / rel).is_file()})
    return entry, tuple(files)


def catalog(root: Path = ROOT) -> dict[str, Asset]:
    assets = {}
    for dataset_id, (title, coverage) in EXTERNAL.items():
        base = f"data/external/{dataset_id}"
        try:
            entry, files = _external_manifest(root, base, dataset_id)
        except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError):
            assets[dataset_id] = Asset(
                dataset_id,
                title,
                "灾情档案",
                coverage,
                "event",
                {"name": "仓库清单"},
                {},
                research_only=dataset_id in RESEARCH_ONLY,
                notes=("当前部署缺少可读取的 manifest.json。",),
            )
            continue
        assets[dataset_id] = Asset(
            dataset_id,
            title,
            "灾情档案",
            coverage,
            "event",
            {
                "name": entry["publisher"],
                **entry["source"],
                "citation": entry.get("citation"),
                "retrieved_at": entry.get("retrieved_at"),
                "original": entry.get("source_file"),
            },
            entry["license"],
            files,
            "scripts.external_data",
            tuple(f["path"] for f in files if f["role"] == "raw"),
            dataset_id in RESEARCH_ONLY or entry["license"].get("commercial_use") is not True,
            tuple(entry.get("known_limitations", [])),
        )
    chm = {"name": "CHM_PRE V2.1.1", "landing_url": "https://doi.org/10.5281/zenodo.20378336"}
    openmeteo = {"name": "Open-Meteo Historical Weather API", "landing_url": "https://open-meteo.com/en/docs/historical-weather-api"}
    ccby = {"id": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/"}
    stations = f"{PRECIP}/stations.csv"
    raw = f"{PRECIP}/chm_pre_v2/daily/CHM_PRE_V2_daily_"

    for asset in (
        Asset(
            "precip-daily",
            "县域逐日降水",
            "降水与空间",
            "巴宜、定结、八宿代表点 · 2020–2022",
            "daily",
            chm,
            ccby,
            (_file(root, f"{PRECIP}/station_daily.csv"), _file(root, stations, "reference")),
            "scripts.derive_precip_station_daily.derive_from_file",
            tuple(f"{raw}{year}.nc" for year in range(2020, 2023)),
            notes=("北京时间 20:00 截止的 24 小时累计。最近格点采样，保留缺测。",),
        ),
        Asset(
            "precip-hourly",
            "县域逐小时降水",
            "降水与空间",
            "三个县域代表点 · 2026-11-19 至 20 UTC",
            "hourly",
            openmeteo,
            ccby,
            (_file(root, f"{PRECIP}/openmeteo/openmeteo_hourly.csv"), _file(root, stations, "reference")),
            "csv.DictReader · 小时累计与 UTC 时间校验",
            notes=("逐小时累计 mm。仅用于历史回放和科研查询。",),
        ),
        Asset(
            "precip-grid",
            "吉隆格网降水回放",
            "降水与空间",
            "吉隆及周边 · 2020–2024 · 0.1°",
            "grid",
            chm,
            ccby,
            tuple(_file(root, f"{PRECIP}/map_rain/{year}.json") for year in range(2020, 2025)),
            "scripts.derive_map_rain.extract",
            tuple(f"{raw}{year}.nc" for year in range(2020, 2025)),
        ),
        Asset(
            "gyirong-imerg",
            "吉隆案例同期 · IMERG 格网",
            "降水与空间",
            "2026-08-24 至 28（UTC+8） · 0.1° · 半小时",
            "case-rain",
            {"name": "NASA IMERG Late Run", "landing_url": "https://gpm.nasa.gov/node/3322"},
            {"id": "NASA GPM 公开数据", "url": "https://gpm.nasa.gov/data/faq"},
            (_file(root, f"{PRECIP}/map_rain/case/gyirong-imerg.json"),),
            "scripts.derive_gyirong_case_rain.imerg_grid",
            notes=("同期气象背景。原件由 Earthdata 采集流程提供，地图读取已核验的本地产物。",),
        ),
        Asset(
            "gyirong-era5",
            "吉隆案例同期 · ERA5 参考点",
            "降水与空间",
            "2026-08-24 至 28（UTC+8） · 两处参考位置",
            "case-rain",
            openmeteo,
            ccby,
            (_file(root, f"{PRECIP}/map_rain/case/gyirong-era5.json"),),
            "scripts.derive_gyirong_case_rain.era5_points",
            notes=("ERA5 0.25° 再分析。格点位置和请求的参考点坐标同时保留，读数为过去一小时累计。",),
        ),
        Asset(
            "atami-izusan-scene",
            "热海伊豆山三维地形重建",
            "降水与空间",
            "日本静冈县热海市 · 2019 与 2021 年 7 月测量",
            "case-scene",
            {
                "name": "静冈县与日本 G 空间信息中心",
                "landing_url": "https://www.geospatial.jp/ckan/dataset/atami-3d",
                "citation": "静冈县 Virtual Shizuoka 航空激光与株式会社东日航空测量，静冈县发布。",
            },
            ccby,
            (_file(root, "backend/data/cases/atami-izusan/current.json", "reference"),),
            "scripts.derive_atami_scene",
            notes=("两期测绘与高程差。每个场景版本独立记录输入、基准、处理步骤和校验和。",),
        ),
        Asset(
            "stations",
            "县域代表点与出处",
            "降水与空间",
            "巴宜、定结、八宿",
            "station",
            {"name": "Wikidata", "landing_url": "https://www.wikidata.org/wiki/Wikidata:Licensing"},
            {"id": "CC0 1.0"},
            (_file(root, stations), _file(root, f"{PRECIP}/stations.provenance.jsonl", "reference")),
            "scripts.derive_precip_station_daily.load_stations",
        ),
        Asset(
            "site-profiles",
            "区域画像",
            "降水与空间",
            "已配置的监测区域",
            "runtime",
            {"name": "区域画像台账"},
            {"id": "平台内部"},
            notes=("现行画像由研判证据包读取，演示文件单独保存。",),
        ),
        Asset(
            "knowledge-cases",
            "预案与历史案例",
            "知识与记忆",
            "仓库案例库",
            "knowledge",
            {"name": "AEGIS 灾种案例与处置参考"},
            {"id": "按各案例出处"},
            (_file(root, "backend/src/aegis/knowledge/data/hazard_cases.json"),),
            "aegis.knowledge.cases · aegis.retrieval.corpus",
        ),
        Asset("agent-memory", "智能体记忆", "知识与记忆", "平台运行期间", "runtime", {"name": "Agent Memory"}, {"id": "平台内部"}),
        Asset("telemetry", "实时遥测", "业务数据", "配置的设备与区域", "runtime", {"name": "遥测接入 · MQTT / API"}, {"id": "平台内部"}),
        Asset("reports", "人工上报", "业务数据", "平台受理范围", "runtime", {"name": "人工上报与核签"}, {"id": "平台内部"}),
        Asset("drills", "处置演练", "业务数据", "演练配置覆盖的监测区域", "runtime", {"name": "模拟器"}, {"id": "平台内部"}),
    ):
        assets[asset.id] = asset
    return assets


def receipt(
    step: str,
    tool: str,
    started: float,
    *,
    inputs: Any = None,
    outputs: Any = None,
    kept: int | None = None,
    rejected: int | None = None,
    errors: list[Any] | None = None,
) -> Step:
    return {
        "id": step,
        "tool": tool,
        "duration_ms": round((perf_counter() - started) * 1000, 1),
        "input": inputs,
        "output": outputs,
        "kept": kept,
        "rejected": rejected,
        "errors": errors or [],
    }


def _checked_bytes(root: Path, item: dict[str, Any]) -> bytes:
    path = root / item["path"]
    if not path.is_file():
        raise DatasetError(f"缺文件：{item['path']}")
    if path.stat().st_size != item.get("bytes"):
        raise DatasetError(f"文件与登记的字节数不一致：{item['path']}")
    value = path.read_bytes()
    if len(value) != item.get("bytes") or hashlib.sha256(value).hexdigest() != item.get("sha256"):
        raise DatasetError(f"文件与登记的校验和不一致：{item['path']}")
    return value


def _manifest_count(path: str, data: bytes) -> int:
    if not path.endswith(".csv"):
        return sum(bool(line.strip()) for line in data.splitlines())
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    return sum(1 for _ in csv.DictReader(io.StringIO(text)))


def prepare(
    root: Path, asset: Asset, operation: str, emit: Emit, *, clean: CleanSelection | None = None
) -> tuple[list[Record], dict[str, Any]]:
    started = perf_counter()
    inputs = [
        f
        for f in asset.files
        if (f["role"] == "reference" or operation == "validate" or (operation == "import" and f["role"] == "normalized"))
    ]
    checked = {}
    checked_files: list[dict[str, Any]] = []
    for item in inputs:
        try:
            data = _checked_bytes(root, item)
            if "rows" in item:
                count = _manifest_count(item["path"], data)
                if count != item["rows"]:
                    raise DatasetError(f"记录数与登记值不一致：{item['path']}（{count} / {item['rows']}）")
        except (ValueError, OSError) as exc:
            emit(
                receipt(
                    "verify",
                    "hashlib.sha256 · 字节数与清单记录数",
                    started,
                    inputs=inputs,
                    outputs=checked_files,
                    kept=len(checked_files),
                    rejected=1,
                    errors=[str(exc)],
                )
            )
            raise
        checked_files.append(item)
        if item["role"] != "raw":
            checked[item["path"]] = data
    emit(
        receipt(
            "verify",
            "hashlib.sha256 · 字节数与清单记录数",
            started,
            inputs=inputs,
            outputs=checked_files,
            kept=len(checked_files),
            rejected=0,
        )
    )
    originals: list[dict[str, Any]] = []
    parsed: Iterable[tuple[str, Record]]
    if operation == "clean":
        parsed, originals = _clean(root, asset, checked, emit, clean or CleanSelection())
    else:
        parsed = (
            (item["path"], row)
            for item in inputs
            if item["role"] == "normalized"
            for row in _read(asset.kind, item["path"], checked[item["path"]])
        )

    started = perf_counter()
    records = []
    seen: set[str] = set()
    errors: list[dict[str, Any]] = []
    rejected = 0
    duplicates = 0
    duplicate_examples: list[Record] = []
    missing = 0
    input_sample: list[Record] = []
    positions: Counter[str] = Counter()
    for filename, row in parsed:
        positions[filename] += 1
        position = positions[filename]
        if len(input_sample) < 2:
            input_sample.append({"file": filename, "record": row})
        try:
            record = normalize(asset, row, filename, position)
        except (ValueError, TypeError, KeyError) as exc:
            rejected += 1
            if len(errors) < 12:
                errors.append({"file": filename, "record": position, "reason": str(exc)[:350]})
            continue
        key = record["record_id"]
        if key in seen:
            duplicates += 1
            if len(duplicate_examples) < 5:
                duplicate_examples.append({"record_id": key, "file": filename, "reason": "相同原始记录已登记"})
            continue
        seen.add(key)
        records.append(record)
        missing += record["quality"] == "missing"
    emit(
        receipt(
            "quality",
            QUALITY_FUNCTIONS[asset.kind],
            started,
            inputs=input_sample,
            outputs={"sample": records[:2], "missing_kept": missing, "duplicates": duplicates, "duplicate_examples": duplicate_examples},
            kept=len(records),
            rejected=rejected + duplicates,
            errors=errors,
        )
    )
    if rejected or not records:
        raise DatasetError(f"质量校验未过：保留 {len(records)} 条，异常 {rejected} 条。详情见质量校验步骤。")
    stamps = sorted(str(row["occurred_at"] or row.get("event_date"))[:10] for row in records if row["occurred_at"] or row.get("event_date"))
    coords = [row["coordinate"] for row in records if row["coordinate"] and row.get("coordinate_crs", "EPSG:4326") == "EPSG:4326"]
    footprint = (
        [
            min(point[0] for point in coords),
            min(point[1] for point in coords),
            max(point[0] for point in coords),
            max(point[1] for point in coords),
        ]
        if coords
        else None
    )
    coverage = {"from": stamps[0] if stamps else None, "to": stamps[-1] if stamps else None, "bbox": footprint}
    return records, {
        "files": checked_files,
        "originals": originals,
        "missing": missing,
        "duplicates": duplicates,
        "coverage": coverage,
        "sample": records[:2],
        "source": asset.source,
        "license": asset.license,
    }


def _read(kind: str, filename: str, data: bytes) -> Iterable[dict[str, Any]]:
    if filename.endswith(".csv"):
        yield from csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    elif filename.endswith(".jsonl"):
        for line in data.splitlines():
            if line.strip():
                try:
                    yield json.loads(line)
                except ValueError:
                    yield {"_invalid": "JSONL 记录无法解析"}
    else:
        value = json.loads(data)
        if kind == "grid":
            yield from ({"grid": value["grid"], **frame} for frame in value["frames"])
        else:
            yield from (value["cases"] if isinstance(value, dict) else value)


def _point(latitude: Any, longitude: Any) -> list[float] | None:
    if latitude in (None, "") or longitude in (None, ""):
        return None
    lat, lon = float(latitude), float(longitude)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise DatasetError("经纬度超出 WGS84 范围")
    return [lon, lat]


def normalize(asset: Asset, row: dict[str, Any], filename: str, position: int) -> Record:
    if not isinstance(row, dict) or "_invalid" in row:
        raise DatasetError("数据行不是可解析的记录")
    record: Record = {
        "original": row,
        "file": filename,
        "row": position,
        "region_code": row.get("region_code"),
        "occurred_at": None,
        "coordinate": None,
        "quality": "ok",
    }
    if asset.kind == "event":
        from scripts.external_data.core import EnvelopeRecord

        event = EnvelopeRecord.model_validate(row)
        point = _point(event.geo.latitude, event.geo.longitude)
        crs = "EPSG:4490" if asset.id == "sciencedb-tibet-road-geohazard-2022" else "EPSG:4326"
        source_id = (event.source.model_extra or {}).get("event_id") or event.record_id
        record.update(
            record_id=event.record_id,
            original_id=str(source_id),
            coordinate_crs=crs,
            coordinate=point,
            quality="ok" if point else "missing",
            event_date=event.event.date or event.event.date_start,
            source_url=getattr(event.source, "source_url", None) or asset.source.get("landing_url"),
            text=" · ".join(
                str(item) for item in (event.event.title, event.event.description, event.event.location, event.hazard.type) if item
            ),
        )
    elif asset.kind in {"daily", "hourly", "grid"}:
        daily = asset.kind != "hourly"
        if asset.kind == "grid":
            grid = row["grid"]
            if len(row["values"]) != len(grid["lats"]) * len(grid["lons"]):
                raise DatasetError("帧记录与经纬度网格大小不一致")
            raw_rain = row["peak"]
            stamp = row["end"]
            station = "gyirong-grid"
            record["region_code"] = "540234"
        else:
            raw_rain = row["precip_mm" if daily else "precip_mm_h"]
            stamp = row["date" if daily else "datetime_utc"]
            station = row["station_id"]
            record["coordinate"] = _point(row.get("latitude"), row.get("longitude"))
        if daily:
            occurred = datetime.fromisoformat(f"{date.fromisoformat(stamp)}T20:00:00").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        else:
            occurred = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if (offset := occurred.utcoffset()) is None or offset.total_seconds() != 0:
                raise DatasetError("小时降水必须包含 UTC 时区")
        amount = None if raw_rain in (None, "", "NA", "missing") else float(raw_rain)
        if amount is not None and (not math.isfinite(amount) or amount < 0):
            raise DatasetError("累计降水必须为非负有限值")
        record.update(
            record_id=f"{station}:{stamp}",
            original_id=f"{station}:{stamp}",
            occurred_at=occurred.isoformat(),
            value=amount,
            unit="mm",
            aggregation="24h" if daily else "1h",
            timezone="Asia/Shanghai" if daily else "UTC",
            quality="missing" if amount is None else "ok",
        )
    elif asset.kind == "station":
        point = _point(row["latitude"], row["longitude"])
        record.update(record_id=row["station_id"], original_id=row["station_id"], coordinate=point, quality="ok" if point else "missing")
    elif asset.kind == "knowledge":
        from aegis.knowledge.cases import HazardCase
        from aegis.retrieval.corpus import doc_from_case

        case = HazardCase.model_validate(row)
        doc = doc_from_case(case)
        record.update(record_id=doc.doc_id, original_id=case.case_id, text=doc.text, source_url=asset.source.get("landing_url"))
    return record


def _outcome(record: Record, run: ToolRun, seen: set[str]) -> str:
    if run.region_code and record["region_code"] != run.region_code:
        return "region"
    if run.date_from or run.date_to:
        stamp = record["occurred_at"] or record.get("event_date")
        try:
            day = date.fromisoformat(str(stamp)[:10])
        except ValueError:
            return "undated"
        if (run.date_from and day < run.date_from) or (run.date_to and day > run.date_to):
            return "date"
    if run.missing == "drop" and record["quality"] == "missing":
        return "missing"
    if run.deduplicate and record["record_id"] in seen:
        return "duplicate"
    return "kept"


def _export_row(record: Record) -> Record:
    original = record["original"]
    result = {
        "record_id": record["record_id"],
        "source_file": record["file"],
        "source_row": record["row"],
        "region_code": record["region_code"],
        "time": record["occurred_at"] or record.get("event_date"),
        "quality": record["quality"],
    }
    result.update({key: record[key] for key in ("value", "unit", "timezone", "aggregation") if key in record})
    if record["coordinate"]:
        result["longitude"], result["latitude"] = record["coordinate"]
    if record.get("text"):
        result["text"] = record["text"]
    if record.get("source_url"):
        result["source_url"] = record["source_url"]
    if "values" in original:
        result["valid_cells"] = sum(value is not None for value in original["values"])
        result["missing_cells"] = len(original["values"]) - result["valid_cells"]
    return result


def _rain_summary(rows: list[Record]) -> list[Record]:
    groups: dict[str, list[Record]] = {}
    for row in rows:
        groups.setdefault(row["original"]["station_id"], []).append(row)
    result = []
    for station, group in sorted(groups.items()):
        values = [row["value"] for row in group if row["value"] is not None]
        result.append(
            {
                "station_id": station,
                "region_code": group[0]["region_code"],
                "unit": "mm",
                "aggregation": group[0]["aggregation"],
                "records": len(group),
                "valid": len(values),
                "missing": len(group) - len(values),
                "sum_mm": round(math.fsum(values), 3) if values else None,
                "max_mm": max(values, default=None),
                "mean_mm": round(fmean(values), 3) if values else None,
            }
        )
    return result


def run_tool(root: Path, asset: Asset, selection: ToolRun, *, export: bool = False) -> dict[str, Any] | str:
    """Run a registered tool on checked-in inputs. The export repeats the same run against the same version."""
    if selection.version != asset.version:
        raise DatasetError("登记版本已变更，请刷新后重试")
    if selection.tool not in TOOLS.get(asset.kind, ()):
        raise DatasetError("该数据集未提供这一处理工具")
    files = [
        item for item in asset.files if item["role"] == "normalized" and (selection.source is None or item["path"] == selection.source)
    ]
    if not files:
        raise DatasetError("请选择此数据集已登记的规范化产物")
    if sum(item.get("bytes", 0) for item in files) > 24 * 1024 * 1024:
        raise DatasetError("所选文件超过交互处理上限，请选择单个文件")
    started = perf_counter()
    counts: Counter[str] = Counter()
    examples: dict[str, list[Record]] = {}
    seen: set[str] = set()
    kept = []
    missing = 0
    timings: defaultdict[str, float] = defaultdict(float)
    for item in files:
        path = item["path"]
        before = perf_counter()
        data = _checked_bytes(root, item)
        timings["verify"] += perf_counter() - before
        read_started = perf_counter()
        for position, original in enumerate(_read(asset.kind, path, data), start=1):
            timings["read"] += perf_counter() - read_started
            quality_started = perf_counter()
            processed = None
            reason = None
            try:
                processed = normalize(asset, original, path, position)
            except (TypeError, ValueError, KeyError) as exc:
                reason = str(exc)[:280]
            timings["quality"] += perf_counter() - quality_started
            filter_started = perf_counter()
            status = _outcome(processed, selection, seen) if processed is not None else "invalid"
            counts[status] += 1
            if status == "kept" and processed is not None:
                kept.append(processed)
                if selection.deduplicate:
                    seen.add(processed["record_id"])
                missing += processed["quality"] == "missing"
            sample = examples.setdefault(status, [])
            if not export and len(sample) < (5 if status == "kept" else 2):
                try:
                    json.dumps(original, allow_nan=False)
                except ValueError:
                    original = {"error": "原值包含非有限数值"}
                sample.append(
                    {
                        "file": path,
                        "row": position,
                        "status": status,
                        "reason": reason,
                        "input": original,
                        "output": _export_row(processed) if status == "kept" and processed else None,
                    }
                )
            timings["filter"] += perf_counter() - filter_started
            read_started = perf_counter()
    before = perf_counter()
    output_rows = _rain_summary(kept) if selection.tool == "rain-summary" else [_export_row(row) for row in kept]
    timings["summary"] = perf_counter() - before
    if export:
        return "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in output_rows)
    return {
        "parameters": selection.model_dump(mode="json"),
        "files": files,
        "counts": dict(counts),
        "missing_kept": missing,
        "produced": len(output_rows),
        "duration_ms": round((perf_counter() - started) * 1000, 1),
        "steps": [
            {**step, "duration_ms": round(timings[step["id"]] * 1000, 2)} for step in tool_recipe(asset.kind, selection.tool, selection)
        ],
        "samples": [*examples.get("kept", []), *(row for key, group in examples.items() if key != "kept" for row in group)],
        "output_preview": output_rows[:5],
    }


def _clean(
    root: Path, asset: Asset, checked: dict[str, bytes], emit: Emit, selection: CleanSelection
) -> tuple[list[tuple[str, Record]], list[dict[str, Any]]]:
    started = perf_counter()
    paths = selected_originals(asset, selection)
    settings = {"files": list(paths), "region_code": selection.region_code}
    if missing := [path for path in paths if not (root / path).is_file()]:
        emit(receipt("source", "Path.is_file", started, inputs=settings, errors=missing, rejected=len(missing)))
        raise DatasetError("缺少清洗原件：" + "、".join(missing))
    expected = {item["path"]: item for item in asset.files if item["role"] == "raw"}
    raw = {path: _checked_bytes(root, expected[path]) for path in paths if path in expected}
    originals = [expected[path] if path in raw else _file(root, path, "raw") for path in paths]
    emit(
        receipt("source", "hashlib.sha256 · 登记原件快照", started, inputs=settings, outputs=originals[:6], kept=len(originals), rejected=0)
    )
    started = perf_counter()
    output: list[tuple[str, Record]] = []
    selected_out = 0
    if asset.kind == "daily":
        from tempfile import TemporaryDirectory

        from scripts.derive_precip_station_daily import derive_from_file, load_stations, write_csv

        with TemporaryDirectory(prefix="aegis-data-") as temporary:
            target = Path(temporary)
            stations = target / "stations.csv"
            stations.write_bytes(checked[f"{PRECIP}/stations.csv"])
            points = load_stations(stations)
            if selection.region_code:
                points = [point for point in points if point.region_code == selection.region_code]
                if not points:
                    raise DatasetError("所选区划没有登记降水代表点")
            rows: list[list[str]] = []
            for path in paths:
                year_started = perf_counter()
                before = len(rows)
                audit: dict[str, Any] = {}
                steps = derive_from_file(root / path, points, rows, audit=audit)
                kept = len(rows) - before
                emit(
                    receipt(
                        f"grid-{Path(path).stem[-4:]}",
                        "xarray.open_dataset · _nearest_index · _date_decoder",
                        year_started,
                        inputs={
                            "file": path,
                            "station_count": len(points),
                            "variable": audit.pop("variable"),
                            "units": audit.pop("units"),
                            "shape": audit.pop("shape"),
                        },
                        outputs={
                            **audit,
                            "time_axis": steps,
                            "sample": rows[before : before + 2],
                            "missing_kept": sum(not record[-1] for record in rows[before:]),
                        },
                        kept=kept,
                        rejected=steps * len(points) - kept,
                    )
                )
            write_csv(rows, target / "daily.csv")
            output = [(f"{PRECIP}/station_daily.csv", row) for row in _read("daily", "daily.csv", (target / "daily.csv").read_bytes())]
    elif asset.kind == "grid":
        from scripts.derive_map_rain import extract

        for path in paths:
            year_started = perf_counter()
            grid = extract(root / path)
            output.extend((path, {"grid": grid["grid"], **frame}) for frame in grid["frames"])
            emit(
                receipt(
                    f"grid-{Path(path).stem[-4:]}",
                    "xarray.open_dataset · DataArray.sel · _date_decoder",
                    year_started,
                    inputs={"file": path, "lat": [27.9, 28.7], "lon": [84.9, 85.9]},
                    outputs={"grid": grid["grid"], "sample": grid["frames"][:1]},
                    kept=len(grid["frames"]),
                )
            )
    elif asset.id == "nasa-glc":
        from scripts.external_data.core import read_csv_rows
        from scripts.external_data.nasa_glc import TIBET_EXCLUSIONS, _normalize_rows

        for path, data in sorted(raw.items(), reverse=True):
            events = read_csv_rows(data)
            selected = (
                [row for row in events if row["event_id"] not in TIBET_EXCLUSIONS] if path.endswith("tibet_admin_labeled.csv") else events
            )
            selected_out += len(events) - len(selected)
            output.extend((path, row) for row in _normalize_rows(selected))
    elif asset.id == "glof-db":
        from scripts.external_data.glof_db import _records
        from scripts.external_data.table import read_all_sheets

        path, data = next(iter(raw.items()))
        output = [(path, row) for row in _records(read_all_sheets(data))]
    elif asset.id == "pangaea-debris-flow-magnitude":
        from scripts.external_data.pangaea_debris_flow import _records as debris_records
        from scripts.external_data.pangaea_debris_flow import read_catalog

        path, data = next(iter(raw.items()))
        output = [(path, row) for row in debris_records(read_catalog(data))]
    elif asset.id == "zenodo-parlung-zangbo-glacial-lakes":
        from scripts.external_data.table import read_first_sheet
        from scripts.external_data.zenodo_lakes import _records_from_sheet

        output = [
            (path, row)
            for path, data in raw.items()
            if path.endswith(".xlsx")
            for row in _records_from_sheet(read_first_sheet(data), int(Path(path).stem[-4:]))
        ]
    elif asset.id == "sciencedb-tibet-road-geohazard-2022":
        from scripts.external_data.core import read_csv_rows
        from scripts.external_data.scidb_census import normalize_rows

        output = [
            (path, row) for path, data in raw.items() for row in normalize_rows(Path(path).name, read_csv_rows(data, encoding="gb18030"))
        ]
    elif asset.id == "tpdc-himalaya-geohazard-2006-2009":
        from scripts.external_data.tpdc_himalaya import LAYER_TYPES, _records_from_layer

        path = next(path for path in raw if path.endswith(".zip"))
        prefix = "喜马拉雅山地区重大地质灾害统计数据集/喜马拉雅山重大地质灾害数据集/"
        with zipfile.ZipFile(io.BytesIO(raw[path])) as archive:
            output = [(path, row) for layer in LAYER_TYPES for row in _records_from_layer(layer, archive, prefix)]
    elif asset.id == "zenodo-himalaya-landslide-inventories":
        from scripts.external_data.zenodo_himalaya import normalize_collections

        kml = next(path for path in raw if path.endswith(".kml"))
        csv_path = next(path for path in raw if path.endswith(".csv"))
        eastern, megas = normalize_collections(raw[kml], raw[csv_path])
        output = [(kml, row) for row in eastern] + [(csv_path, row) for row in megas]
    else:
        raise DatasetError("该数据集尚未登记可离线重跑的清洗函数")
    # Detect concurrent changes to the large originals before making the output importable.
    for item in originals:
        if item["path"] not in raw and sha(root / item["path"]) != item["sha256"]:
            raise DatasetError(f"清洗期间原件发生变化：{item['path']}")
    tool = {
        "nasa-glc": "read_csv_rows · TIBET_EXCLUSIONS · nasa_glc._normalize_rows",
        "glof-db": "read_all_sheets · glof_db._records",
        "pangaea-debris-flow-magnitude": "read_catalog · pangaea_debris_flow._records",
        "zenodo-parlung-zangbo-glacial-lakes": "read_first_sheet · zenodo_lakes._records_from_sheet",
        "sciencedb-tibet-road-geohazard-2022": "read_csv_rows(gb18030) · scidb_census.normalize_rows",
        "tpdc-himalaya-geohazard-2006-2009": "ZipFile · tpdc_himalaya._records_from_layer",
        "zenodo-himalaya-landslide-inventories": "ElementTree / csv · zenodo_himalaya.normalize_collections",
    }.get(asset.id, asset.recipe)
    emit(
        receipt(
            "transform",
            tool,
            started,
            inputs=originals[:2],
            outputs=[row for _, row in output[:2]],
            kept=len(output),
            rejected=selected_out,
        )
    )
    return output, originals
